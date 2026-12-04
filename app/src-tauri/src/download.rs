//! Shared multi-connection downloader for Runtime / voice packs / gui updates.
//!
//! Core engine: **[ripget](https://github.com/sam0x17/ripget)** — open-source
//! multi-part HTTP range downloader (aria2c-style), with retries, idle reconnect,
//! and configurable parallelism. We only add product glue:
//! adaptive thread count, mirror URL fallback, sha256 verify, cancel,
//! reconnect on HTTP 500 (ripget treats it as fatal), and a blocking API
//! for Tauri commands.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, OnceLock};
use std::time::Duration;

use ripget::{DownloadOptions, ProgressReporter};
use sha2::{Digest, Sha256};

/// UA 里的版本号跟包版本走。写死过的 1.3 在 1.5.4 上原样发了一年，服务端
/// 按版本统计的数据全是错的；env! 在编译期取 Cargo.toml 的值，零运行时开销。
const UA: &str = concat!(
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) RVCFabric/",
    env!("CARGO_PKG_VERSION")
);

/// 全下载共用的多线程 runtime。
///
/// 以前每个 `download_request` 都 build 一个再丢掉：音色广场连下几个包，
/// 就是几次「起线程池 → 用几秒 → 拆线程池」。并发下载共用一个池才是正
/// 常形态。约束不变：调用方仍然不许在 tokio 的异步上下文里进
/// `block_on`（那会 panic），这条限制对旧写法同样成立，没有变严。
fn shared_runtime() -> &'static tokio::runtime::Runtime {
    static RT: OnceLock<tokio::runtime::Runtime> = OnceLock::new();
    RT.get_or_init(|| {
        tokio::runtime::Builder::new_multi_thread()
            .worker_threads(8)
            .thread_name("rvc-dl")
            .enable_all()
            .build()
            .expect("download runtime")
    })
}
const MIN_MULTIPART_BYTES: u64 = 16 * 1024 * 1024; // 16 MiB — same as launcher/online/multipart.py
const MAX_CONNECTIONS: usize = 32;
/// CNB Release CDN returns HTTP 500 under load. ripget treats 500 as fatal
/// (only 404/500 are non-retryable inside the crate), so a 6 GB Runtime
/// fetch used to die on the first blip. Wait ~3s and try again.
const RETRY_WAIT: Duration = Duration::from_secs(3);
const MAX_TRANSIENT_ATTEMPTS: u32 = 5;
/// ripget's `fetch_metadata` retries non-404/500 forever and the client has
/// no request timeout. A hanging mirror / CNB 502 then never returns, so the
/// store card stays at 0% and we never fail over to the next URL. Cap how
/// long we wait for the first real byte, then treat it as a transient error.
///
/// 40s 而不是 20s：拥塞线路上 TLS 握手加排队首字节超过 20 秒很常见
/// （diag 26.8.22/1 一晚上几十次恰好卡在 20s 整），每次掐断都把慢启动攒的
/// 窗口打回原点。选源阶段有 8 秒的探测兜底，这里放宽不影响死链切换。
///
/// 75s 而不是 40s（diag 26.8.26/1）：cnb.cool 的 Release 端点冷启动时
/// 首字节稳定地卡在 40 秒出头 —— 日志里一连串「恰好 40s 整」的超时，而
/// 同一条 URL 只要熬到第一字节，剩下的 100MB 一口气下完。掐得太早等于
/// 永远在重付握手成本。
const FIRST_BYTE_TIMEOUT: Duration = Duration::from_secs(75);
const FIRST_BYTE_TIMEOUT_ERR: &str = "timed out waiting for first byte";
/// 选源阶段给每个候选的时间。这里只发一个 `Range: bytes=0-0`，回不回得来
/// 是秒级的事；等满 8 秒还没动静的源，让它排到后面去。
const PROBE_TIMEOUT: Duration = Duration::from_secs(8);
/// 续传流多久没有新字节算卡死。比 FIRST_BYTE_TIMEOUT 短：这时候连接已经建
/// 起来过了，再哑 15 秒就是真断了。
const RESUME_STALL: Duration = Duration::from_secs(15);

/// What is being downloaded — same pipeline for all product artifacts.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[allow(dead_code)] // VoicePack / GuiPatch used when store & update land
pub enum DownloadKind {
    Runtime,
    Dependency,
    VoicePack,
    GuiPatch,
    Generic,
}

impl DownloadKind {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Runtime => "runtime",
            Self::VoicePack => "voice_pack",
            Self::GuiPatch => "gui_patch",
            Self::Dependency | Self::Generic => "file",
        }
    }
}

pub type ProgressFn = Arc<dyn Fn(u64, u64, &str) + Send + Sync>;

/// Progress phase token: `retry:N` (N = how many times we already failed).
pub fn retry_phase(attempt: u32) -> String {
    format!("retry:{attempt}")
}

/// Parse `retry:N`. Anything else is not a reconnect phase.
pub fn parse_retry_attempt(phase: &str) -> Option<u32> {
    phase.strip_prefix("retry:")?.parse().ok()
}

/// Percent for UI. Keep it a float so a 100 KB / 80 MB voice pack does not
/// sit on integer `0%` until a full percent has landed.
pub fn progress_percent(done: u64, total: u64) -> f64 {
    if total == 0 {
        0.0
    } else {
        (done as f64 / total as f64) * 100.0
    }
}

/// Network / origin blips we should reconnect on. Permanent catalog/auth/hash
/// errors must not spin.
pub fn is_transient_download_error(err: &str) -> bool {
    let e = err.to_ascii_lowercase();
    if e.contains("已取消") || e.contains("cancel") {
        return false;
    }
    if e.contains("status 404")
        || e.contains("status 403")
        || e.contains("status 401")
        || e.contains("status 410")
    {
        return false;
    }
    // Hash mismatch is the file we got, not the pipe. Next URL maybe; not a reconnect.
    if e.contains("sha256") {
        return false;
    }
    if e.contains("status 500")
        || e.contains("internal server error")
        || e.contains("status 502")
        || e.contains("status 503")
        || e.contains("status 504")
        || e.contains("status 429")
        || e.contains("bad gateway")
        || e.contains("service unavailable")
        || e.contains("gateway timeout")
        || e.contains("too many requests")
    {
        return true;
    }
    e.contains("timed out")
        || e.contains("timeout")
        || e.contains("connection")
        || e.contains("reset")
        || e.contains("broken pipe")
        || e.contains("unexpected end of stream")
        || e.contains("error sending request")
        || e.contains("dns")
        || e.contains("tls")
        || e.contains("handshake")
        || e.contains("unreachable")
        || e.contains("os error 10054")
        || e.contains("os error 10060")
        || e.contains("os error 10053")
        || e.contains("os error 10061")
        || e.contains("os error 11001")
        || (e.starts_with("ripget:") && !e.contains("status 40"))
}

fn wait_retry(cancel: &AtomicBool) -> Result<(), String> {
    let deadline = std::time::Instant::now() + RETRY_WAIT;
    while std::time::Instant::now() < deadline {
        if cancel.load(Ordering::SeqCst) {
            return Err(crate::i18n::t("s.a5ffdc95ee"));
        }
        let left = deadline.saturating_duration_since(std::time::Instant::now());
        std::thread::sleep(left.min(Duration::from_millis(200)));
    }
    if cancel.load(Ordering::SeqCst) {
        return Err(crate::i18n::t("s.a5ffdc95ee"));
    }
    Ok(())
}

/// 底层那句话 → 用户看得懂的一句话。
///
/// `ripget: status 403`、`resume: error sending request for url (...)`、
/// `os error 10060` 这些是给日志看的，不是给人看的。用户看到的应该是
/// 「服务器拒绝了这次下载」而不是一串英文加数字 —— 前者他知道该换个源
/// 或者挂代理，后者他只能截图来问。
///
/// 返回 None = 归不了类，原样往外报。宁可露出原文，也不要编一句听起来
/// 很确定却指错方向的话。
pub fn explain_error(raw: &str) -> Option<&'static str> {
    let e = raw.to_ascii_lowercase();
    if e.contains("sha256") || e.contains("signature") {
        // 校验不过：下完了但内容不对。跟网断了是两码事，不能都说「网络问题」。
        return Some("s.dlWhyHash");
    }
    if e.contains("os error 112") || e.contains("no space left") || e.contains("not enough space") {
        return Some("s.dlWhyDisk");
    }
    if e.contains("os error 5") || e.contains("access is denied") || e.contains("permission denied")
    {
        return Some("s.dlWhyPerm");
    }
    if e.contains("11001") || e.contains("dns") || e.contains("failed to lookup") {
        return Some("s.dlWhyDns");
    }
    if e.contains("tls") || e.contains("handshake") || e.contains("certificate") {
        return Some("s.dlWhyTls");
    }
    if e.contains("status 429") || e.contains("too many requests") {
        return Some("s.dlWhyBusy");
    }
    // 各处报状态码的写法不一：ripget 是「status 404」，reqwest 是「HTTP 404」，
    // 程序更新器是「status: 404」。
    if e.contains("status 40")
        || e.contains("status 41")
        || e.contains("forbidden")
        || e.contains("http 40")
        || e.contains("http 41")
        || e.contains("status: 4")
    {
        return Some("s.dlWhyRefused");
    }
    if e.contains("status 5")
        || e.contains("bad gateway")
        || e.contains("service unavailable")
        || e.contains("http 5")
        || e.contains("status: 5")
    {
        return Some("s.dlWhyServer");
    }
    if e.contains("timed out") || e.contains("timeout") || e.contains("10060") {
        return Some("s.dlWhyTimeout");
    }
    if e.contains("reset") || e.contains("10054") || e.contains("broken pipe") {
        return Some("s.dlWhyReset");
    }
    if e.contains("10061") || e.contains("unreachable") || e.contains("error sending request") {
        return Some("s.dlWhyUnreachable");
    }
    None
}

/// 联网请求失败时给用户看的话：原因，加上该怎么做。原始报错只写进日志，
/// 反馈时从日志里取，不在界面上铺一串地址。
pub(crate) fn plain_error(raw: &str) -> String {
    let compatibility = (|| -> String {
        crate::logging::shell_log!(format!("network request failed: {raw}"));
        let Some(key) = explain_error(raw) else {
            return crate::i18n::t("s.netUnknown");
        };
        let action = match key {
            "s.dlWhyTimeout" | "s.dlWhyDns" | "s.dlWhyTls" | "s.dlWhyReset" => "s.netCheckNetwork",
            "s.dlWhyHash" | "s.dlWhyPerm" => "s.netRetryOrManual",
            _ => return crate::i18n::t(key),
        };
        crate::i18n::t2(
            "s.netWithAction",
            &crate::i18n::t(key),
            &crate::i18n::t(action),
        )
    })();
    let mut evidence = fabric_diagnostics::Evidence::new(
        fabric_diagnostics::Feature::Download,
        crate::diagnostics::error_id(),
    );
    evidence.text = raw.to_owned();
    evidence.context.operation = Some(fabric_diagnostics::Operation::Download);
    evidence.context.retry_safe = Some(true);
    crate::diagnostics::failure(evidence, compatibility).encoded()
}

fn record_source_error(source_errors: &mut Vec<(String, String)>, url: &str, error: &str) {
    if let Some((_, last_error)) = source_errors.iter_mut().find(|(source, _)| source == url) {
        error.clone_into(last_error);
    } else {
        source_errors.push((url.to_owned(), error.to_owned()));
    }
}

/// Prefer the earliest usable source's failure, not an unavailable fallback.
fn primary_source_error<'a>(
    urls: &[String],
    source_errors: &'a [(String, String)],
) -> Option<&'a str> {
    static UNAVAILABLE: OnceLock<regex::Regex> = OnceLock::new();
    let unavailable = UNAVAILABLE.get_or_init(|| {
        regex::Regex::new(r"(?i)\b(?:http|status)\b\s*:?\s*(?:401|403|404|410)\b")
            .expect("unavailable HTTP status pattern")
    });
    let mut first_error = None;
    for url in urls {
        if let Some((_, error)) = source_errors.iter().find(|(source, _)| source == url) {
            first_error.get_or_insert(error.as_str());
            if !unavailable.is_match(error) {
                return Some(error);
            }
        }
    }
    first_error
}

fn source_error_details(attempts: u32, source_errors: &[(String, String)]) -> String {
    let mut details = format!("\nattempts: {attempts}");
    for (url, error) in source_errors {
        let raw = crate::diagnostics::decode(error)
            .map(|diagnostic| diagnostic.diagnostic.detail.text)
            .unwrap_or_else(|| error.clone());
        let single_line: String = raw
            .chars()
            .map(|ch| if ch.is_whitespace() { ' ' } else { ch })
            .take(300)
            .collect();
        details.push_str(&format!(
            "\nsource: {} -> {single_line}",
            crate::mirrors::host_of(url),
        ));
    }
    details
}

/// 报错的完整形状：一句人话 → 试过哪些源 → 能自己做点什么 → 技术细节。
///
/// 技术细节保留每个源的最后一次错误，用户反馈时可以直接复制。
/// 主错误只用于分类，备用源的错误不参与主原因判断。
fn download_error_text(raw: &str, attempts: u32, source_errors: &[(String, String)]) -> String {
    let details = source_error_details(attempts, source_errors);
    let compatibility = (|| -> String {
        let mut out = String::new();
        match explain_error(raw) {
            Some(key) => out.push_str(&crate::i18n::t(key)),
            None => out.push_str(raw),
        }
        if attempts > 1 {
            out.push_str("\n\n");
            out.push_str(&crate::i18n::te("s.dlGaveUp", &attempts));
        }
        out.push_str("\n\n");
        out.push_str(&crate::i18n::t("s.dlFailedHelp"));
        if explain_error(raw).is_some() {
            out.push_str("\n\n");
            out.push_str(&crate::i18n::te("s.dlDetail", &raw));
        }
        out.push_str(&details);
        out
    })();
    let mut evidence = fabric_diagnostics::Evidence::new(
        fabric_diagnostics::Feature::Download,
        crate::diagnostics::error_id(),
    );
    evidence.text = raw.to_owned();
    evidence.attempt = Some(attempts);
    evidence.context.operation = Some(fabric_diagnostics::Operation::Download);
    evidence.context.retry_safe = Some(true);
    let mut error = crate::diagnostics::failure(evidence, compatibility);
    error.diagnostic.detail.text.push_str(&details);
    error.encoded()
}

fn suffixed(base: &Path, suffix: &str) -> PathBuf {
    let mut p = base.as_os_str().to_os_string();
    p.push(suffix);
    PathBuf::from(p)
}

/// 手上这半截还能不能接着下：返回它属于哪个源，None = 作废重来。
///
/// 判据只有标记文件，因为 `.part` 本身分不出「续传攒下的前缀」和「ripget 预
/// 分配出来的完整长度空壳」—— 后者的大小就是完整大小。
fn resumable_from(recorded: &str, urls: &[String], part_len: u64) -> Option<String> {
    let r = recorded.trim();
    if r.is_empty() || part_len == 0 || !urls.iter().any(|u| u == r) {
        return None;
    }
    Some(r.to_string())
}

/// 把已经攒了半截的源钉到候选列表最前。
///
/// 「轮流换源」对两个都不稳的网络是灾难：不同源的字节接不到一起，换一次源
/// 就得把旧半截整个丢掉，两边互相归零，谁也攒不齐（diag 26.8.22/1：754MB
/// 的引擎资源在 lfs 和 release 两条地址间来回横跳，一晚上续传点在 10MB 和
/// 69MB 之间打转，一次都没落地）。所以只要手上有合法半截，就一路续它到底；
/// `stalls` 记连续几轮没长进 —— 连着两轮颗粒无收说明这个源真不行，放开钉，
/// 让备用源顶上（那一次丢字节是值得的）。
fn pin_resume_first(mut urls: Vec<String>, resume_url: &str, stalls: u32) -> Vec<String> {
    if resume_url.is_empty() || stalls >= 2 {
        return urls;
    }
    if let Some(pos) = urls.iter().position(|u| u == resume_url) {
        let picked = urls.remove(pos);
        urls.insert(0, picked);
    }
    urls
}

/// 第 n 次重试用多少连接。
///
/// 有些镜像不是「挂了」，是被 32 路并发打到限流才回 429/503。同样的并发重试
/// 五轮，五轮都会被同样地拒掉 —— 退一步反而下得来。
pub fn connections_for_attempt(base: usize, attempt: u32) -> usize {
    match attempt {
        0 | 1 => base,
        2 => (base / 4).max(4).min(base),
        _ => 1,
    }
}

/// 把候选源按「谁先回应」重排，第一个能用的排最前。
///
/// 以前是串行的：第一个源卡住就等满 20 秒，三个源全卡要等一分钟才轮到第一次
/// 重试。这里同时给每个源发一个 `Range: bytes=0-0`，谁先回 200/206 就用谁 ——
/// 一个字节的往返，是秒级的事。
///
/// 只重排、不淘汰：探测失败的源仍然留在后面。探测用的连接和真正下载的连接
/// 走的可能不是同一条路（CDN 节点、连接池），凭一次探测就把源判死太武断。
fn probe_order(urls: &[String], cancel: &Arc<AtomicBool>) -> Vec<String> {
    if urls.len() < 2 {
        return urls.to_vec();
    }
    let (tx, rx) = std::sync::mpsc::channel::<usize>();
    for (i, u) in urls.iter().enumerate().take(6) {
        let url = u.clone();
        let tx = tx.clone();
        // detach：探测线程最多活 PROBE_TIMEOUT，不 join，免得一个卡死的源
        // 把选源阶段拖成它自己的超时。
        std::thread::spawn(move || {
            let ok = reqwest::blocking::Client::builder()
                .timeout(PROBE_TIMEOUT)
                .user_agent(UA)
                .build()
                .ok()
                .and_then(|c| c.get(&url).header("Range", "bytes=0-0").send().ok())
                .map(|r| {
                    let s = r.status();
                    s.is_success() || s == reqwest::StatusCode::PARTIAL_CONTENT
                })
                .unwrap_or(false);
            if ok {
                let _ = tx.send(i);
            }
        });
    }
    drop(tx);

    let deadline = std::time::Instant::now() + PROBE_TIMEOUT;
    let winner = loop {
        if cancel.load(Ordering::SeqCst) {
            return urls.to_vec();
        }
        let left = deadline.saturating_duration_since(std::time::Instant::now());
        if left.is_zero() {
            break None;
        }
        match rx.recv_timeout(left.min(Duration::from_millis(250))) {
            Ok(i) => break Some(i),
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => continue,
            // 所有探测线程都结束了还没人成功
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break None,
        }
    };

    let Some(w) = winner else {
        return urls.to_vec();
    };
    let mut out = Vec::with_capacity(urls.len());
    out.push(urls[w].clone());
    for (i, u) in urls.iter().enumerate() {
        if i != w {
            out.push(u.clone());
        }
    }
    out
}

/// 单流续传：把 `part` 已有的字节数当起点，`Range: bytes=N-` 接着下。
///
/// **为什么不是全程都用它**：ripget 那条是多连接并行的，健康网络上快得多，
/// 但它会 `prepare_file` 把目标预分配成完整长度，再往各个 offset 写 —— 一个
/// 半截的 `.part` 大小就是完整大小，中间哪些块是真的没法知道，续不了。
///
/// 所以分工是：第一次走 ripget（快），重试走这条（能攒）。网络烂的时候重试
/// 才是常态，而那正是续传值钱的地方 —— 一个 500MB 的包不会每次都从零开始。
async fn resume_one_url(
    url: &str,
    part: &Path,
    kind: DownloadKind,
    size_hint: u64,
    cancel: Arc<AtomicBool>,
    progress: Option<ProgressFn>,
) -> Result<(), String> {
    use std::io::Write;

    let have = std::fs::metadata(part).map(|m| m.len()).unwrap_or(0);
    // Packs need raw bytes: progress and resume rely on the real Content-Length and byte offsets.
    let client = reqwest::Client::builder()
        .no_gzip()
        .user_agent(UA)
        .connect_timeout(Duration::from_secs(15))
        .read_timeout(FIRST_BYTE_TIMEOUT)
        .redirect(reqwest::redirect::Policy::limited(10))
        .build()
        .map_err(|e| format!("client: {e}"))?;

    let mut req = client
        .get(url)
        .header(reqwest::header::ACCEPT_ENCODING, "identity");
    if have > 0 {
        req = req.header(reqwest::header::RANGE, format!("bytes={have}-"));
    }
    let resp = req.send().await.map_err(|e| format!("resume: {e}"))?;
    let (start, response_end, complete_size) = match resp.status() {
        reqwest::StatusCode::OK => (0, resp.content_length(), resp.content_length()),
        reqwest::StatusCode::PARTIAL_CONTENT => {
            let (end, size) = resp
                .headers()
                .get(reqwest::header::CONTENT_RANGE)
                .and_then(|value| value.to_str().ok())
                .and_then(|value| resume_range(value, have))
                .ok_or("resume: invalid Content-Range")?;
            (have, Some(end), Some(size))
        }
        status => return Err(format!("resume: status {}", status.as_u16())),
    };
    let total = complete_size.unwrap_or(size_hint).max(1);

    // Keep the existing bytes until a server that ignores Range actually
    // starts sending the replacement.
    let mut resp = resp;
    let first = resp
        .chunk()
        .await
        .map_err(|e| format!("resume: connection: {e}"))?;
    let Some(first) = first else {
        return Err("resume: unexpected end of stream".into());
    };
    if cancel.load(Ordering::SeqCst) {
        return Err(crate::i18n::t("s.a5ffdc95ee"));
    }
    let mut done = start + first.len() as u64;
    if response_end.is_some_and(|end| done > end) {
        return Err("resume: invalid response length".into());
    }
    let mut file = if start > 0 {
        std::fs::OpenOptions::new().append(true).open(part)
    } else {
        std::fs::File::create(part)
    }
    .map_err(|e| e.to_string())?;
    file.write_all(&first).map_err(|e| e.to_string())?;

    let mut last_emit = std::time::Instant::now();
    if let Some(ref cb) = progress {
        cb(done, total, kind.as_str());
    }
    loop {
        if cancel.load(Ordering::SeqCst) {
            return Err(crate::i18n::t("s.a5ffdc95ee"));
        }
        let chunk = tokio::time::timeout(RESUME_STALL, resp.chunk())
            .await
            .map_err(|_| "resume: timed out waiting for data")?
            .map_err(|e| format!("resume: connection: {e}"))?;
        let Some(bytes) = chunk else { break };
        let next = done + bytes.len() as u64;
        if response_end.is_some_and(|end| next > end) {
            return Err("resume: invalid response length".into());
        }
        file.write_all(&bytes).map_err(|e| e.to_string())?;
        done = next;
        if let Some(ref cb) = progress {
            if last_emit.elapsed() >= Duration::from_millis(150) {
                last_emit = std::time::Instant::now();
                cb(done, total.max(done), kind.as_str());
            }
        }
    }
    file.flush().map_err(|e| e.to_string())?;
    if complete_size.is_some_and(|size| done != size) {
        return Err("resume: unexpected end of stream".into());
    }
    if let Some(ref cb) = progress {
        cb(done, total.max(done), kind.as_str());
    }
    Ok(())
}

fn resume_range(value: &str, offset: u64) -> Option<(u64, u64)> {
    let (range, size) = value.strip_prefix("bytes ")?.split_once('/')?;
    let (start, end) = range.split_once('-')?;
    let start: u64 = start.parse().ok()?;
    let end: u64 = end.parse().ok()?;
    let size = size.parse().ok()?;
    (start == offset && end >= start && end < size).then(|| (end + 1, size))
}

/// Adaptive connection count (mirrors `launcher/online/multipart.auto_connections`).
pub fn auto_connections(size: u64) -> usize {
    if size == 0 {
        return 1;
    }
    if size < MIN_MULTIPART_BYTES {
        return 1;
    }
    if size < 64 * 1024 * 1024 {
        return 8;
    }
    // Multi-GB Runtime: 16 connections; never exceed 32
    let preferred = if size >= 1024 * 1024 * 1024 { 16 } else { 12 };
    // Also keep ~1 MiB minimum per thread for very large sizes
    let by_mb = (size / (1024 * 1024)).clamp(1, MAX_CONNECTIONS as u64) as usize;
    preferred.min(by_mb).clamp(1, MAX_CONNECTIONS)
}

pub fn verify_sha256(path: &Path, expected: &str) -> Result<(), String> {
    let exp = expected
        .chars()
        .filter(|c| c.is_ascii_hexdigit())
        .collect::<String>()
        .to_ascii_lowercase();
    if exp.len() != 64 {
        return Err(crate::i18n::t("s.5ca337dd03").into());
    }
    let got = file_sha256(path)?;
    if got != exp {
        return Err(crate::i18n::t2("s.73a397a7fd", &exp, &got));
    }
    Ok(())
}

pub(crate) fn file_sha256(path: &Path) -> Result<String, String> {
    let mut f = std::fs::File::open(path).map_err(|e| crate::i18n::te("s.21ce93c732", &(e)))?;
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 1024 * 1024];
    use std::io::Read;
    loop {
        let n = f.read(&mut buf).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(hex::encode(hasher.finalize()))
}

fn verify_download(path: &Path, sha256: &str, expected_size: u64) -> Result<(), String> {
    if expected_size > 0 {
        let size = path.metadata().map_err(|e| e.to_string())?.len();
        if size != expected_size {
            return Err(format!(
                "download: size mismatch (expected {expected_size}, got {size})"
            ));
        }
    }
    verify_sha256(path, sha256)
}

/// Options for a single product download (Runtime / voice / patch).
#[derive(Clone)]
pub struct DownloadRequest {
    pub urls: Vec<String>,
    /// 产品根。有它才能记「上次成功的源」和攒下载成败计数；给 None 就是
    /// 纯下载，不碰配置（安装器早期、单元测试）。
    pub root: Option<PathBuf>,
    pub dest: PathBuf,
    pub expected_sha256: String,
    /// Known size from catalog (feeds auto_connections when HEAD is slow).
    pub size_hint: u64,
    /// None = auto_connections(size)
    pub connections: Option<usize>,
    pub kind: DownloadKind,
}

/// Bridge product progress callbacks into ripget's ProgressReporter.
///
/// Emits are throttled (~150 ms) so the UI keeps up, but the first non-zero
/// byte and completion always fire immediately — otherwise multi-GB Runtime
/// downloads can show 0% for a long time even while the network is busy
/// (percent rounds down until done/total ≥ 0.5%).
struct ProgressBridge {
    cb: ProgressFn,
    total: AtomicU64,
    done: AtomicU64,
    threads: AtomicU64,
    kind: DownloadKind,
    cancel: Arc<AtomicBool>,
    /// size_hint from catalog when Content-Length is late / missing
    size_hint: u64,
    last_emit_ms: AtomicU64,
    started_ms: AtomicU64,
}

impl ProgressBridge {
    fn now_ms() -> u64 {
        use std::time::{SystemTime, UNIX_EPOCH};
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0)
    }

    fn effective_total(&self) -> u64 {
        self.total.load(Ordering::SeqCst).max(self.size_hint).max(1)
    }

    fn emit(&self, done: u64, phase: &str, force: bool) {
        let now = Self::now_ms();
        let last = self.last_emit_ms.load(Ordering::SeqCst);
        if !force && last != 0 && now.saturating_sub(last) < 150 {
            return;
        }
        self.last_emit_ms.store(now, Ordering::SeqCst);
        if self.started_ms.load(Ordering::SeqCst) == 0 {
            self.started_ms.store(now, Ordering::SeqCst);
        }
        let total = self.effective_total();
        (self.cb)(done, total, phase);
    }
}

impl ProgressReporter for ProgressBridge {
    fn init(&self, total: u64) {
        // Prefer the larger of HEAD length and catalog hint so the bar has a
        // real denominator from the first paint.
        let t = total.max(self.size_hint).max(1);
        self.total.store(t, Ordering::SeqCst);
        self.done.store(0, Ordering::SeqCst);
        let threads = self.threads.load(Ordering::SeqCst).max(1);
        self.emit(
            0,
            &crate::i18n::t2("s.364fa9e6bf", &self.kind.as_str(), &threads),
            true,
        );
    }

    fn set_threads(&self, threads: usize) {
        self.threads.store(threads as u64, Ordering::SeqCst);
    }

    fn add(&self, delta: u64) {
        if self.cancel.load(Ordering::SeqCst) {
            return;
        }
        let prev = self.done.fetch_add(delta, Ordering::SeqCst);
        let d = prev + delta;
        // First bytes always notify; then throttle.
        let force = prev == 0 || d >= self.effective_total();
        self.emit(d, "download", force);
    }
}

/// Blocking entry used by provision / future voice & update modules.
#[allow(dead_code)]
pub fn download_file(
    urls: &[String],
    dest: &Path,
    expected_sha256: &str,
    cancel: Arc<AtomicBool>,
    progress: Option<ProgressFn>,
) -> Result<(), String> {
    download_request(
        DownloadRequest {
            urls: urls.to_vec(),
            root: None,
            dest: dest.to_path_buf(),
            expected_sha256: expected_sha256.to_string(),
            size_hint: 0,
            connections: None,
            kind: DownloadKind::Generic,
        },
        cancel,
        progress,
    )
}

pub fn download_request(
    req: DownloadRequest,
    cancel: Arc<AtomicBool>,
    progress: Option<ProgressFn>,
) -> Result<(), String> {
    if req.urls.is_empty() {
        return Err(crate::i18n::t("s.d08e45e275").into());
    }
    let expected_size = if matches!(req.kind, DownloadKind::Runtime) {
        req.size_hint
    } else {
        0
    };
    if let Some(parent) = req.dest.parent() {
        std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }

    // Already complete + verified
    if req.dest.is_file() && !req.expected_sha256.is_empty() {
        if verify_download(&req.dest, &req.expected_sha256, expected_size).is_ok() {
            if let Some(ref cb) = progress {
                let len = req.dest.metadata().map(|m| m.len()).unwrap_or(0);
                cb(len, len, "download");
            }
            return Ok(());
        }
        let _ = std::fs::remove_file(&req.dest);
    }

    if cancel.load(Ordering::SeqCst) {
        return Err(crate::i18n::t("s.a5ffdc95ee").into());
    }

    // Setup packages preserve their bytes from the first connection.
    let threads = if matches!(req.kind, DownloadKind::Runtime | DownloadKind::Dependency) {
        1
    } else {
        req.connections
            .unwrap_or_else(|| auto_connections(req.size_hint))
            .clamp(1, MAX_CONNECTIONS)
    };

    // Download to .part then rename after verify
    let part_path = suffixed(&req.dest, ".part");
    // 「这个 .part 是从哪个源续下来的合法前缀」。
    //
    // 光看文件本身分不出来：ripget 会把目标**预分配**成完整长度再往各个
    // offset 写，一个半截的 .part 大小就是完整大小。只有续传那条路会写这个
    // 标记，所以它在 = 可以接着下，它不在 = 无条件重来。
    //
    // 顺带解决跨调用续传：用户取消一个 700MB 的包，回头再点，接着下。
    let tag_path = suffixed(&req.dest, ".part.src");
    let recorded = std::fs::read_to_string(&tag_path).unwrap_or_default();
    let part_len = part_path.metadata().map(|m| m.len()).unwrap_or(0);
    let mut resume_url = resumable_from(&recorded, &req.urls, part_len).unwrap_or_default();
    if resume_url.is_empty() {
        // 没标记、标记指向一个这次不用的源、或者半截是空的 —— 全部作废。
        let _ = std::fs::remove_file(&part_path);
        let _ = std::fs::remove_file(&tag_path);
    } else {
        crate::logging::shell_log!(format!(
            "download resume {} bytes from {resume_url}",
            part_len
        ));
    }

    let rt = shared_runtime();

    // Runtime and dependency mirrors follow catalog priority, including resumed downloads.
    let ordered = matches!(req.kind, DownloadKind::Runtime | DownloadKind::Dependency);
    let urls = if ordered {
        req.urls.clone()
    } else {
        probe_order(&req.urls, &cancel)
    };

    let mut last_err = String::new();
    let mut source_errors: Vec<(String, String)> = Vec::new();
    let mut unavailable = Vec::new();
    let mut attempt = 0u32;
    // 有合法半截时把那个源钉在最前；连着两轮没长进就放开（见 pin_resume_first）。
    let mut pinned_stalls: u32 = 0;
    loop {
        attempt += 1;
        let mut saw_transient = false;
        // 本轮开跑时的半截长度：判断钉住的源这轮有没有长进用。
        let len_at_round_start = std::fs::metadata(&part_path).map(|m| m.len()).unwrap_or(0);
        // 钉住的源得在这里快照下来 —— resume_url 会随尝试被改写，循环里比不了。
        let pinned_this_round = resume_url.clone();
        let round_urls = if ordered {
            urls.clone()
        } else {
            pin_resume_first(urls.clone(), &pinned_this_round, pinned_stalls)
        };
        for url in &round_urls {
            if unavailable.contains(url) {
                continue;
            }
            if cancel.load(Ordering::SeqCst) {
                return Err(crate::i18n::t("s.a5ffdc95ee").into());
            }
            let use_resume = threads == 1 || attempt > 1 || !resume_url.is_empty();
            let conns = if use_resume {
                1
            } else {
                connections_for_attempt(threads, attempt)
            };
            crate::logging::shell_log!(format!(
                "download {} try {} (attempt {attempt}, conns {conns})",
                req.kind.as_str(),
                url
            ));
            // Verified mirrors can complete the same partial archive. Unverified
            // downloads must restart when the source changes.
            if !use_resume || (resume_url != *url && req.expected_sha256.is_empty()) {
                let _ = std::fs::remove_file(&part_path);
                let _ = std::fs::remove_file(&tag_path);
            }
            let offset = part_path.metadata().map(|m| m.len()).unwrap_or(0);
            if let Some(ref cb) = progress {
                cb(offset, req.size_hint.max(offset).max(1), "connecting:");
            }
            let outcome = if use_resume {
                resume_url = url.clone();
                std::fs::write(&tag_path, url).map_err(|e| e.to_string())?;
                let resume = || {
                    rt.block_on(async {
                        tokio::select! {
                            biased;
                            _ = wait_for_cancel(&cancel) => Err(crate::i18n::t("s.a5ffdc95ee")),
                            result = resume_one_url(
                                url,
                                &part_path,
                                req.kind,
                                req.size_hint,
                                cancel.clone(),
                                progress.clone(),
                            ) => result,
                        }
                    })
                };
                let first = resume();
                if offset > 0 && first.as_ref().is_err_and(|e| e == "resume: status 416") {
                    if !req.expected_sha256.is_empty()
                        && verify_download(&part_path, &req.expected_sha256, expected_size).is_ok()
                    {
                        Ok(())
                    } else {
                        std::fs::remove_file(&part_path).map_err(|e| e.to_string())?;
                        resume()
                    }
                } else {
                    first
                }
            } else {
                rt.block_on(download_one_url(
                    url,
                    &part_path,
                    conns,
                    req.kind,
                    req.size_hint,
                    cancel.clone(),
                    progress.clone(),
                ))
            };
            match outcome {
                Ok(()) => {
                    crate::logging::shell_log!(format!(
                        "download {} ok {}",
                        req.kind.as_str(),
                        url
                    ));
                    if let Some(ref root) = req.root {
                        crate::mirrors::note_success(root, url);
                        crate::telemetry::note_download(root, url, None);
                    }
                    if !req.expected_sha256.is_empty() {
                        if let Some(ref cb) = progress {
                            let len = part_path.metadata().map(|m| m.len()).unwrap_or(0);
                            cb(len, len.max(1), "verify");
                        }
                        if let Err(e) =
                            verify_download(&part_path, &req.expected_sha256, expected_size)
                        {
                            // 拿到的东西不对，续传更没意义 —— 整个丢掉换下一个源。
                            let _ = std::fs::remove_file(&part_path);
                            let _ = std::fs::remove_file(&tag_path);
                            resume_url.clear();
                            if let Some(ref root) = req.root {
                                crate::telemetry::note_download(root, url, Some(&e));
                            }
                            record_source_error(&mut source_errors, url, &e);
                            last_err = e;
                            continue;
                        }
                    }
                    if req.dest.is_file() {
                        let _ = std::fs::remove_file(&req.dest);
                    }
                    std::fs::rename(&part_path, &req.dest)
                        .map_err(|e| crate::i18n::te("s.fe9e98a65c", &(e)))?;
                    let _ = std::fs::remove_file(&tag_path);
                    if let Some(ref cb) = progress {
                        let len = req.dest.metadata().map(|m| m.len()).unwrap_or(0);
                        cb(len, len.max(1), "download");
                    }
                    return Ok(());
                }
                Err(e) => {
                    crate::logging::shell_log!(format!(
                        "download {} fail {}: {e}",
                        req.kind.as_str(),
                        url
                    ));
                    if e == crate::i18n::t("s.a5ffdc95ee")
                        || e.to_ascii_lowercase().contains("cancel")
                    {
                        // 取消：把半截留着，下次点安装能接着下。
                        return Err(e);
                    }
                    if let Some(ref root) = req.root {
                        crate::telemetry::note_download(root, url, Some(&e));
                    }
                    // 续传路径下失败**不删** `.part` —— 那正是它存在的意义。
                    // ripget 那条留下的是预分配的稀疏文件，必须删。
                    if !use_resume {
                        let _ = std::fs::remove_file(&part_path);
                        let _ = std::fs::remove_file(&tag_path);
                    }
                    let transient = is_transient_download_error(&e);
                    saw_transient |= transient;
                    if ["status 401", "status 403", "status 404", "status 410"]
                        .iter()
                        .any(|status| e.contains(status))
                    {
                        unavailable.push(url.clone());
                    }
                    let now_len = part_path.metadata().map(|m| m.len()).unwrap_or(0);
                    let made_progress = use_resume && now_len > len_at_round_start;
                    if made_progress {
                        pinned_stalls = 0;
                    } else if pinned_this_round == *url {
                        pinned_stalls += 1;
                    }
                    // Give a working stream the next retry before trying a slower mirror.
                    record_source_error(&mut source_errors, url, &e);
                    last_err = e;
                    if !ordered
                        && transient
                        && (made_progress
                            || (offset > 0 && pinned_this_round == *url && pinned_stalls < 2))
                    {
                        break;
                    }
                }
            }
        }
        if last_err.is_empty() {
            break;
        }
        if !saw_transient || attempt >= MAX_TRANSIENT_ATTEMPTS {
            break;
        }
        crate::logging::shell_log!(format!(
            "download retry {attempt}/{MAX_TRANSIENT_ATTEMPTS} after: {last_err}"
        ));
        if let Some(ref cb) = progress {
            let have = if resume_url.is_empty() {
                0
            } else {
                part_path.metadata().map(|m| m.len()).unwrap_or(0)
            };
            cb(have, req.size_hint.max(have).max(1), &retry_phase(attempt));
        }
        wait_retry(&cancel)?;
    }
    if last_err.is_empty() {
        return Err(crate::i18n::t("s.e0dab22b1a"));
    }
    let primary_error = primary_source_error(&urls, &source_errors).unwrap_or(&last_err);
    Err(download_error_text(primary_error, attempt, &source_errors))
}

async fn download_one_url(
    url: &str,
    dest: &Path,
    threads: usize,
    kind: DownloadKind,
    size_hint: u64,
    cancel: Arc<AtomicBool>,
    progress: Option<ProgressFn>,
) -> Result<(), String> {
    let got_bytes = Arc::new(AtomicBool::new(false));
    // Always attach a reporter so first-byte timeout can see real traffic,
    // even when the caller did not pass a UI callback (index files, etc.).
    let track: ProgressFn = {
        let flag = got_bytes.clone();
        Arc::new(move |done, total, phase| {
            if done > 0 {
                flag.store(true, Ordering::SeqCst);
            }
            if let Some(ref cb) = progress {
                cb(done, total, phase);
            }
        })
    };
    let progress_handle: ripget::Progress = Arc::new(ProgressBridge {
        cb: track,
        total: AtomicU64::new(size_hint),
        done: AtomicU64::new(0),
        threads: AtomicU64::new(threads as u64),
        kind,
        cancel: cancel.clone(),
        size_hint,
        last_emit_ms: AtomicU64::new(0),
        started_ms: AtomicU64::new(0),
    });

    let options = DownloadOptions::new()
        .threads(threads)
        .user_agent(UA.to_string())
        .progress(progress_handle);

    // Cancel / first-byte timeout: poll and abort by dropping the future.
    let download = ripget::download_url_with_options(url, dest, options);
    tokio::pin!(download);

    let first_byte_wait = wait_first_byte_or_timeout(got_bytes, cancel.clone());
    tokio::pin!(first_byte_wait);

    tokio::select! {
        biased;
        _ = wait_for_cancel(&cancel) => {
            Err(crate::i18n::t("s.a5ffdc95ee").into())
        }
        timed_out = &mut first_byte_wait => {
            timed_out
        }
        res = &mut download => {
            res.map(|_| ()).map_err(|e| format!("ripget: {e}"))
        }
    }
}

async fn wait_for_cancel(cancel: &AtomicBool) {
    while !cancel.load(Ordering::SeqCst) {
        tokio::time::sleep(Duration::from_millis(200)).await;
    }
}

/// Completes only when the first byte never arrives in time. After bytes
/// start flowing this future parks so the download branch can finish.
async fn wait_first_byte_or_timeout(
    got_bytes: Arc<AtomicBool>,
    cancel: Arc<AtomicBool>,
) -> Result<(), String> {
    let deadline = tokio::time::Instant::now() + FIRST_BYTE_TIMEOUT;
    loop {
        if cancel.load(Ordering::SeqCst) {
            return Err(crate::i18n::t("s.a5ffdc95ee"));
        }
        if got_bytes.load(Ordering::SeqCst) {
            std::future::pending::<()>().await;
        }
        if tokio::time::Instant::now() >= deadline {
            return Err(FIRST_BYTE_TIMEOUT_ERR.to_string());
        }
        let left = deadline.saturating_duration_since(tokio::time::Instant::now());
        tokio::time::sleep(left.min(Duration::from_millis(200))).await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn primary_source_selection_uses_url_order_and_latest_error() {
        let urls: Vec<String> = [
            "https://primary.test/file",
            "https://fallback.test/file",
            "https://last.test/file",
        ]
        .into_iter()
        .map(str::to_owned)
        .collect();
        let mut errors = Vec::new();
        // Retry/pinning order may differ from the source priority.
        record_source_error(&mut errors, &urls[2], "resume: status 500");
        record_source_error(&mut errors, &urls[0], "resume: status 404");
        record_source_error(&mut errors, &urls[1], "connection reset");
        record_source_error(&mut errors, &urls[1], "timed out");
        assert_eq!(errors.len(), 3);
        assert_eq!(primary_source_error(&urls, &errors), Some("timed out"));

        record_source_error(&mut errors, &urls[0], "sha256 mismatch");
        assert_eq!(
            primary_source_error(&urls, &errors),
            Some("sha256 mismatch")
        );
        record_source_error(&mut errors, &urls[1], "resume: status 403");
        record_source_error(&mut errors, &urls[2], "resume: status 410");
        for first in [
            "resume: status 401",
            "HTTP 403 Forbidden",
            "status: 404",
            "HTTP status 410",
        ] {
            record_source_error(&mut errors, &urls[0], first);
            assert_eq!(primary_source_error(&urls, &errors), Some(first));
        }
        record_source_error(&mut errors, &urls[0], "resume: status 4040");
        record_source_error(&mut errors, &urls[1], "timed out");
        assert_eq!(
            primary_source_error(&urls, &errors),
            Some("resume: status 4040")
        );
    }

    #[test]
    fn primary_source_failure_is_kept_when_fallback_is_not_found() {
        let server_error =
            "HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
        let mut responses = vec![
            ("/primary", server_error.into(), Duration::ZERO),
            (
                "/fallback",
                "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into(),
                Duration::ZERO,
            ),
        ];
        for _ in 1..MAX_TRANSIENT_ATTEMPTS {
            responses.push(("/primary", server_error.into(), Duration::ZERO));
        }
        let (base, server) = mirror_fixture(responses);
        let mut req = mirror_request(&base, &["/primary", "/fallback"], "mirror-errors");
        req.urls[1] = req.urls[1].replace("127.0.0.1", "localhost");
        let hosts: Vec<_> = req
            .urls
            .iter()
            .map(|url| crate::mirrors::host_of(url))
            .collect();
        let dest = req.dest.clone();
        let result = download_request(req, Arc::new(AtomicBool::new(false)), None);
        server.join().unwrap();
        let error = result.unwrap_err();
        let diagnostic = crate::diagnostics::decode(&error).unwrap().diagnostic;
        assert_eq!(diagnostic.code, "diag.http_server");
        assert_eq!(
            diagnostic.scope.feature,
            fabric_diagnostics::Feature::Download
        );
        assert_eq!(diagnostic.scope.attempt, Some(MAX_TRANSIENT_ATTEMPTS));
        assert!(diagnostic.detail.text.starts_with("resume: status 500"));
        assert!(error.contains("resume: status 500"));
        let sources: Vec<_> = diagnostic
            .detail
            .text
            .lines()
            .filter(|line| line.starts_with("source: "))
            .collect();
        assert_eq!(
            sources,
            [
                format!("source: {} -> resume: status 500", hosts[0]),
                format!("source: {} -> resume: status 404", hosts[1]),
            ]
        );
        println!("{}", diagnostic.detail.text);
        std::fs::remove_dir_all(dest.parent().unwrap()).unwrap();
    }

    #[test]
    fn verification_failure_is_kept_when_fallback_is_not_found() {
        let (base, server) = mirror_fixture(vec![
            (
                "/bad-hash",
                "HTTP/1.1 200 OK\r\nContent-Length: 12\r\nConnection: close\r\n\r\nwrong fabric"
                    .into(),
                Duration::ZERO,
            ),
            (
                "/fallback",
                "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into(),
                Duration::ZERO,
            ),
        ]);
        let req = mirror_request(
            &base,
            &["/bad-hash", "/fallback"],
            "mirror-verification-error",
        );
        let dest = req.dest.clone();
        let expected_hash = req.expected_sha256.clone();
        let actual_hash = format!("{:x}", Sha256::digest(b"wrong fabric"));
        let result = download_request(req, Arc::new(AtomicBool::new(false)), None);
        server.join().unwrap();
        let error = result.unwrap_err();
        let diagnostic = crate::diagnostics::decode(&error).unwrap().diagnostic;
        let primary_error = crate::i18n::t2("s.73a397a7fd", &expected_hash, &actual_hash);
        assert!(diagnostic.detail.text.starts_with(&primary_error));
        assert_eq!(diagnostic.scope.attempt, Some(1));
        assert_ne!(diagnostic.code, "diag.http_not_found");
        let sources: Vec<_> = diagnostic
            .detail
            .text
            .lines()
            .filter(|line| line.starts_with("source: "))
            .collect();
        assert_eq!(sources.len(), 2);
        assert!(sources[0].contains(&expected_hash));
        assert!(sources[0].contains(&actual_hash));
        assert!(sources[1].ends_with(" -> resume: status 404"));
        std::fs::remove_dir_all(dest.parent().unwrap()).unwrap();
    }

    #[test]
    fn all_unavailable_sources_report_the_first_url() {
        let (base, server) = mirror_fixture(vec![
            (
                "/primary",
                "HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into(),
                Duration::ZERO,
            ),
            (
                "/fallback",
                "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into(),
                Duration::ZERO,
            ),
        ]);
        let req = mirror_request(&base, &["/primary", "/fallback"], "mirror-unavailable");
        let dest = req.dest.clone();
        let result = download_request(req, Arc::new(AtomicBool::new(false)), None);
        server.join().unwrap();
        let error = result.unwrap_err();
        let diagnostic = crate::diagnostics::decode(&error).unwrap().diagnostic;
        assert_eq!(diagnostic.code, "diag.http_auth");
        assert_eq!(diagnostic.scope.attempt, Some(1));
        assert!(diagnostic.detail.text.starts_with("resume: status 403"));
        // Different URLs on the same host must still retain separate failures.
        assert_eq!(
            diagnostic
                .detail
                .text
                .lines()
                .filter(|line| line.starts_with("source: "))
                .count(),
            2
        );
        std::fs::remove_dir_all(dest.parent().unwrap()).unwrap();
    }

    #[test]
    fn source_details_are_single_line_and_limited_to_300_characters() {
        let raw = format!("first\r\nsecond\t{}tail", "\u{9519}".repeat(350));
        let details = source_error_details(2, &[("https://primary.test/file".into(), raw)]);
        let line = details
            .lines()
            .find(|line| line.starts_with("source: "))
            .unwrap();
        let error = line.strip_prefix("source: primary.test -> ").unwrap();
        assert!(error.starts_with("first  second "));
        assert_eq!(error.chars().count(), 300);
        assert!(!error.contains('\t'));
        assert!(!error.contains("tail"));
        assert_eq!(details.lines().count(), 3);
        assert!(details.contains("attempts: 2"));
    }

    #[test]
    fn cancellation_keeps_the_existing_direct_error() {
        let req = mirror_request(
            "http://127.0.0.1:1",
            &["/primary", "/fallback"],
            "mirror-cancelled",
        );
        let dest = req.dest.clone();
        let error = download_request(req, Arc::new(AtomicBool::new(true)), None).unwrap_err();
        assert_eq!(error, crate::i18n::t("s.a5ffdc95ee"));
        assert!(!error.contains("source: "));
        std::fs::remove_dir_all(dest.parent().unwrap()).unwrap();
    }

    #[test]
    fn plain_error_hides_the_raw_request() {
        let raw = "https://cnb.cool/a/index.json?_=1: error sending request for url (https://cnb.cool/a/index.json?_=1)";
        let envelope = crate::diagnostics::decode(&plain_error(raw)).unwrap();
        assert!(envelope.diagnostic.detail.text.contains(raw));
        let msg = envelope.message;
        assert!(!msg.contains("cnb.cool"));
        assert!(!msg.is_empty());
        assert_eq!(
            explain_error("x: HTTP 404 Not Found"),
            Some("s.dlWhyRefused")
        );
        assert_eq!(
            explain_error("Download request failed with status: 503"),
            Some("s.dlWhyServer")
        );
        assert_eq!(
            explain_error("signature verification failed"),
            Some("s.dlWhyHash")
        );
        let unknown = crate::diagnostics::decode(&plain_error("something odd"))
            .unwrap()
            .message;
        assert!(!unknown.contains("something odd"));
    }

    fn mirror_fixture(
        responses: Vec<(&'static str, String, Duration)>,
    ) -> (String, std::thread::JoinHandle<()>) {
        use std::io::{BufRead, BufReader, Write};
        use std::net::{Ipv4Addr, TcpListener};

        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        listener.set_nonblocking(true).unwrap();
        let address = listener.local_addr().unwrap();
        let base = format!("http://{address}");
        let thread = std::thread::spawn(move || {
            for (path, response, delay) in responses {
                let start = std::time::Instant::now();
                let mut stream = loop {
                    match listener.accept() {
                        Ok((stream, _)) => break stream,
                        Err(error)
                            if error.kind() == std::io::ErrorKind::WouldBlock
                                && start.elapsed() < Duration::from_secs(5) =>
                        {
                            std::thread::sleep(Duration::from_millis(10));
                        }
                        Err(error) => panic!("missing request {path}: {error}"),
                    }
                };
                stream.set_nonblocking(false).unwrap();
                stream
                    .set_read_timeout(Some(Duration::from_secs(5)))
                    .unwrap();
                let mut reader = BufReader::new(&stream);
                let mut first = String::new();
                reader.read_line(&mut first).unwrap();
                assert_eq!(first.split_whitespace().nth(1), Some(path));
                loop {
                    let mut line = String::new();
                    reader.read_line(&mut line).unwrap();
                    if line == "\r\n" || line.is_empty() {
                        break;
                    }
                    let lower = line.to_ascii_lowercase();
                    assert!(!["authorization:", "cookie:", "proxy-authorization:"]
                        .iter()
                        .any(|header| lower.starts_with(header)));
                }
                std::thread::sleep(delay);
                let response =
                    response.replace("{cdn}", &format!("http://localhost:{}/cdn", address.port()));
                // A deliberately timed-out request may already have closed its socket.
                let _ = stream.write_all(response.as_bytes());
            }
        });
        (base, thread)
    }

    fn mirror_request(base: &str, paths: &[&str], tag: &str) -> DownloadRequest {
        DownloadRequest {
            urls: paths.iter().map(|path| format!("{base}{path}")).collect(),
            root: None,
            dest: crate::testutil::scratch(tag).join("runtime.tar"),
            expected_sha256: format!("{:x}", Sha256::digest(b"hello fabric")),
            size_hint: 12,
            connections: Some(1),
            kind: DownloadKind::Runtime,
        }
    }

    #[test]
    fn mirrors_follow_catalog_order_through_http_errors_hash_errors_and_redirects() {
        let empty = Duration::ZERO;
        let (base, server) = mirror_fixture(vec![
            ("/403", "HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into(), empty),
            ("/404", "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into(), empty),
            ("/503", "HTTP/1.1 503 Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into(), empty),
            ("/bad-hash", "HTTP/1.1 200 OK\r\nContent-Length: 12\r\nConnection: close\r\n\r\nwrong fabric".into(), empty),
            ("/bad-size", "HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\nshort".into(), empty),
            ("/redirect", "HTTP/1.1 302 Found\r\nLocation: {cdn}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into(), empty),
            ("/cdn", "HTTP/1.1 200 OK\r\nContent-Length: 12\r\nConnection: close\r\n\r\nhello fabric".into(), empty),
        ]);
        let req = mirror_request(
            &base,
            &[
                "/403",
                "/404",
                "/503",
                "/bad-hash",
                "/bad-size",
                "/redirect",
                "/unused",
            ],
            "mirror-order",
        );
        let dest = req.dest.clone();
        let result = download_request(req, Arc::new(AtomicBool::new(false)), None);
        server.join().unwrap();
        result.unwrap();
        assert_eq!(std::fs::read(&dest).unwrap(), b"hello fabric");
        std::fs::remove_dir_all(dest.parent().unwrap()).unwrap();
    }

    #[test]
    fn first_byte_timeout_tries_the_next_catalog_url() {
        let (base, server) = mirror_fixture(vec![
            (
                "/timeout",
                String::new(),
                FIRST_BYTE_TIMEOUT + Duration::from_millis(100),
            ),
            (
                "/next",
                "HTTP/1.1 200 OK\r\nContent-Length: 12\r\nConnection: close\r\n\r\nhello fabric"
                    .into(),
                Duration::ZERO,
            ),
        ]);
        let req = mirror_request(&base, &["/timeout", "/next"], "mirror-timeout");
        let dest = req.dest.clone();
        let result = download_request(req, Arc::new(AtomicBool::new(false)), None);
        server.join().unwrap();
        result.unwrap();
        assert_eq!(std::fs::read(&dest).unwrap(), b"hello fabric");
        std::fs::remove_dir_all(dest.parent().unwrap()).unwrap();
    }

    #[test]
    fn dependencies_keep_catalog_order_and_verify_hashes_with_a_resumed_fallback() {
        let (base, server) = mirror_fixture(vec![
            (
                "/first",
                "HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into(),
                Duration::ZERO,
            ),
            (
                "/bad-hash",
                "HTTP/1.1 200 OK\r\nContent-Length: 12\r\nConnection: close\r\n\r\nwrong fabric"
                    .into(),
                Duration::ZERO,
            ),
            (
                "/fallback",
                "HTTP/1.1 200 OK\r\nContent-Length: 12\r\nConnection: close\r\n\r\nhello fabric"
                    .into(),
                Duration::ZERO,
            ),
        ]);
        let mut req = mirror_request(
            &base,
            &["/first", "/bad-hash", "/fallback"],
            "dependency-priority",
        );
        req.kind = DownloadKind::Dependency;
        let dest = req.dest.clone();
        std::fs::create_dir_all(dest.parent().unwrap()).unwrap();
        std::fs::write(suffixed(&dest, ".part"), b"hello").unwrap();
        std::fs::write(suffixed(&dest, ".part.src"), &req.urls[2]).unwrap();
        let result = download_request(req, Arc::new(AtomicBool::new(false)), None);
        server.join().unwrap();
        result.unwrap();
        assert_eq!(std::fs::read(&dest).unwrap(), b"hello fabric");
        std::fs::remove_dir_all(dest.parent().unwrap()).unwrap();
    }

    #[test]
    fn resumed_fallback_does_not_override_catalog_priority() {
        let (base, server) = mirror_fixture(vec![
            ("/first", "HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into(), Duration::ZERO),
            ("/resume", "HTTP/1.1 206 Partial Content\r\nContent-Length: 7\r\nContent-Range: bytes 5-11/12\r\nConnection: close\r\n\r\n fabric".into(), Duration::ZERO),
        ]);
        let req = mirror_request(&base, &["/first", "/resume"], "mirror-priority");
        let dest = req.dest.clone();
        std::fs::create_dir_all(dest.parent().unwrap()).unwrap();
        std::fs::write(suffixed(&dest, ".part"), b"hello").unwrap();
        std::fs::write(suffixed(&dest, ".part.src"), &req.urls[1]).unwrap();
        let result = download_request(req, Arc::new(AtomicBool::new(false)), None);
        server.join().unwrap();
        result.unwrap();
        assert_eq!(std::fs::read(&dest).unwrap(), b"hello fabric");
        std::fs::remove_dir_all(dest.parent().unwrap()).unwrap();
    }

    #[test]
    fn interrupted_stream_switches_mirror_and_keeps_verified_prefix() {
        let (base, server) = mirror_fixture(vec![
            ("/drop", "HTTP/1.1 200 OK\r\nContent-Length: 12\r\nConnection: close\r\n\r\nhello".into(), Duration::ZERO),
            ("/next", "HTTP/1.1 206 Partial Content\r\nContent-Length: 7\r\nContent-Range: bytes 5-11/12\r\nConnection: close\r\n\r\n fabric".into(), Duration::ZERO),
        ]);
        let req = mirror_request(&base, &["/drop", "/next"], "mirror-partial");
        let dest = req.dest.clone();
        let result = download_request(req, Arc::new(AtomicBool::new(false)), None);
        server.join().unwrap();
        result.unwrap();
        assert_eq!(std::fs::read(&dest).unwrap(), b"hello fabric");
        std::fs::remove_dir_all(dest.parent().unwrap()).unwrap();
    }

    #[test]
    fn catalog_size_is_checked_even_with_a_valid_checksum() {
        let path = crate::testutil::scratch("download-size");
        std::fs::write(&path, b"hello fabric").unwrap();
        let sha = format!("{:x}", Sha256::digest(b"hello fabric"));
        assert!(verify_download(&path, &sha, 13)
            .unwrap_err()
            .contains("size mismatch"));
        assert!(verify_download(&path, &sha, 12).is_ok());
        assert!(verify_download(&path, &"0".repeat(64), 12).is_err());
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn setup_download_resumes_after_the_first_connection_drops() {
        use std::io::{BufRead, BufReader, Write};
        use std::net::{Ipv4Addr, TcpListener};

        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let address = listener.local_addr().unwrap();
        let server = std::thread::spawn(move || {
            for (expected_range, response) in [
                (
                    None,
                    "HTTP/1.1 200 OK\r\nContent-Length: 12\r\nConnection: close\r\n\r\nhello",
                ),
                (
                    Some("range: bytes=5-"),
                    "HTTP/1.1 206 Partial Content\r\nContent-Length: 7\r\nContent-Range: bytes 5-11/12\r\nConnection: close\r\n\r\n fabric",
                ),
            ] {
                let (mut stream, _) = listener.accept().unwrap();
                stream.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
                let mut reader = BufReader::new(&stream);
                let mut range = None;
                loop {
                    let mut line = String::new();
                    reader.read_line(&mut line).unwrap();
                    if line == "\r\n" || line.is_empty() {
                        break;
                    }
                    let line = line.trim().to_ascii_lowercase();
                    if line.starts_with("range:") {
                        range = Some(line);
                    }
                }
                assert_eq!(range.as_deref(), expected_range);
                stream.write_all(response.as_bytes()).unwrap();
            }
        });
        let dir = crate::testutil::scratch("setup-download-resume");
        std::fs::create_dir_all(&dir).unwrap();
        let dest = dir.join("runtime.tar");
        download_request(
            DownloadRequest {
                urls: vec![format!("http://{address}/runtime.tar")],
                root: None,
                dest: dest.clone(),
                expected_sha256: format!("{:x}", Sha256::digest(b"hello fabric")),
                size_hint: 12,
                connections: Some(16),
                kind: DownloadKind::Runtime,
            },
            Arc::new(AtomicBool::new(false)),
            None,
        )
        .unwrap();
        server.join().unwrap();
        assert_eq!(std::fs::read(&dest).unwrap(), b"hello fabric");
        assert!(!suffixed(&dest, ".part.src").exists());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn resume_requires_the_requested_start_offset() {
        assert_eq!(resume_range("bytes 10-19/20", 10), Some((20, 20)));
        assert_eq!(resume_range("bytes 0-19/20", 10), None);
        assert_eq!(resume_range("bytes 10-20/20", 10), None);
    }

    #[test]
    fn a_resumable_source_is_pinned_to_the_front() {
        let urls = vec![
            "https://a.cn/p.zip".to_string(),
            "https://b.cn/p.zip".to_string(),
        ];
        // 有半截的源排最前，探测选出来的顺序让位。
        assert_eq!(
            pin_resume_first(urls.clone(), "https://b.cn/p.zip", 0),
            vec![
                "https://b.cn/p.zip".to_string(),
                "https://a.cn/p.zip".to_string()
            ]
        );
        // 没有半截就维持原序。
        assert_eq!(pin_resume_first(urls.clone(), "", 0), urls);
        // 半截指向不在候选里的源：不动。
        assert_eq!(
            pin_resume_first(urls.clone(), "https://c.cn/p.zip", 0),
            urls
        );
        // 连续两轮颗粒无收：放开钉，让备用源有机会顶上。
        assert_eq!(
            pin_resume_first(urls.clone(), "https://b.cn/p.zip", 2),
            urls
        );
    }

    #[test]
    fn connections_back_off_across_retries() {
        // 有些镜像不是挂了，是被 32 路并发打到限流。同并发重试五轮全是白费。
        assert_eq!(connections_for_attempt(32, 1), 32);
        assert_eq!(connections_for_attempt(32, 2), 8);
        assert_eq!(connections_for_attempt(32, 3), 1);
        assert_eq!(connections_for_attempt(32, 5), 1);
        // 本来就只有一条连接的小文件，不该被「退让」抬上去
        assert_eq!(connections_for_attempt(1, 2), 1);
        assert_eq!(connections_for_attempt(4, 2), 4);
    }

    #[test]
    fn probe_leaves_a_single_url_alone() {
        // 只有一个源就没什么可探的 —— 别为它多付一个往返。
        let urls = vec!["https://example.invalid/a".to_string()];
        let cancel = Arc::new(AtomicBool::new(false));
        assert_eq!(probe_order(&urls, &cancel), urls);
    }

    #[test]
    fn probe_keeps_every_url_when_none_answers() {
        // 全都探不通时必须原样返回：探测只重排，不淘汰。真正的下载连接和探测
        // 连接走的可能不是同一条路，凭一次探测判死太武断。
        let urls = vec![
            "https://a.invalid/x".to_string(),
            "https://b.invalid/x".to_string(),
        ];
        let cancel = Arc::new(AtomicBool::new(true)); // 立刻取消，不真发请求
        assert_eq!(probe_order(&urls, &cancel), urls);
    }

    #[test]
    fn a_stale_partial_is_only_kept_with_a_matching_tag() {
        // `.part` 单看是分不出「续传攒下的前缀」和「ripget 预分配的空壳」的，
        // 所以只认标记文件。
        let urls = vec![
            "https://a.cn/p.zip".to_string(),
            "https://b.cn/p.zip".to_string(),
        ];
        assert_eq!(
            resumable_from("https://a.cn/p.zip", &urls, 1024),
            Some("https://a.cn/p.zip".to_string())
        );
        // 标记指向这次不用的源：接在别人的字节后面，最后 sha256 才发现，白下一遍
        assert_eq!(resumable_from("https://c.cn/p.zip", &urls, 1024), None);
        // 没标记 = ripget 留下的空壳，或者根本没下过
        assert_eq!(resumable_from("", &urls, 1024), None);
        // 空文件没什么可续的，还多一个 Range 往返
        assert_eq!(resumable_from("https://a.cn/p.zip", &urls, 0), None);
    }

    #[test]
    fn part_and_tag_sit_next_to_the_destination() {
        let dest = std::path::Path::new("/tmp/x/pack.zip");
        assert_eq!(
            suffixed(dest, ".part").file_name().unwrap(),
            "pack.zip.part"
        );
        assert_eq!(
            suffixed(dest, ".part.src").file_name().unwrap(),
            "pack.zip.part.src"
        );
    }

    #[test]
    fn auto_connections_scales() {
        assert_eq!(auto_connections(1024), 1);
        assert_eq!(auto_connections(20 * 1024 * 1024), 8);
        assert!(auto_connections(2 * 1024 * 1024 * 1024) >= 12);
        assert!(auto_connections(8 * 1024 * 1024 * 1024) <= MAX_CONNECTIONS);
    }

    #[test]
    fn cnb_500_is_transient() {
        let e = "ripget: unexpected HTTP status 500 Internal Server Error for \
                 https://cnb.cool/Turing-Mirror/RVC-Fabric-Releases/-/releases/download/\
                 RVC-runtime/runtime-nvidia-2026.07.21.tar";
        assert!(is_transient_download_error(e));
        assert!(is_transient_download_error(
            "ripget: unexpected HTTP status 502 Bad Gateway for https://cnb.cool/x"
        ));
        assert!(is_transient_download_error("error sending request for url"));
        assert!(is_transient_download_error("os error 10054"));
        assert!(is_transient_download_error(FIRST_BYTE_TIMEOUT_ERR));
    }

    #[test]
    fn progress_percent_keeps_fractions() {
        // 100 KiB of an 80 MiB pack used to cast to integer 0%.
        let p = progress_percent(100 * 1024, 80 * 1024 * 1024);
        assert!(p > 0.1 && p < 0.2, "{p}");
        assert_eq!(progress_percent(0, 1), 0.0);
        assert_eq!(progress_percent(50, 0), 0.0);
        assert!((progress_percent(1, 1) - 100.0).abs() < f64::EPSILON);
    }

    #[test]
    fn permanent_errors_are_not_retried() {
        assert!(!is_transient_download_error(
            "ripget: unexpected HTTP status 404 Not Found for https://cnb.cool/x"
        ));
        assert!(!is_transient_download_error(
            "ripget: unexpected HTTP status 403 Forbidden for https://cnb.cool/x"
        ));
        assert!(!is_transient_download_error("已取消"));
        assert!(!is_transient_download_error("cancelled by user"));
        assert!(!is_transient_download_error(
            "sha256 mismatch: expected abc got def"
        ));
    }

    #[test]
    fn retry_phase_roundtrip() {
        assert_eq!(retry_phase(3), "retry:3");
        assert_eq!(parse_retry_attempt("retry:3"), Some(3));
        assert_eq!(parse_retry_attempt("retry"), None);
        assert_eq!(parse_retry_attempt("download"), None);
    }

    /// 下面这些是真实报错原文（日志里抄来的）。归类错一条，用户就会被指去
    /// 修一件跟他的问题无关的事 —— 磁盘满了却让他换代理，比不解释更糟。
    #[test]
    fn real_world_errors_land_in_the_right_bucket() {
        assert_eq!(explain_error("sha256 不匹配"), Some("s.dlWhyHash"));
        assert_eq!(explain_error("ripget: status 403"), Some("s.dlWhyRefused"));
        assert_eq!(explain_error("resume: status 404"), Some("s.dlWhyRefused"));
        assert_eq!(explain_error("ripget: status 503"), Some("s.dlWhyServer"));
        assert_eq!(explain_error("resume: status 429"), Some("s.dlWhyBusy"));
        assert_eq!(explain_error("os error 10060"), Some("s.dlWhyTimeout"));
        assert_eq!(explain_error("os error 11001"), Some("s.dlWhyDns"));
        assert_eq!(explain_error("os error 10054"), Some("s.dlWhyReset"));
        assert_eq!(explain_error("os error 112"), Some("s.dlWhyDisk"));
        assert_eq!(
            explain_error("解压失败 Lib/foo.dll: Access is denied. (os error 5)"),
            Some("s.dlWhyPerm"),
        );
        assert_eq!(
            explain_error("client: invalid TLS handshake"),
            Some("s.dlWhyTls"),
        );
        // 归不了类就别硬归 —— 编一句听着很确定的错话，比露出原文更难查。
        assert_eq!(explain_error("tokio runtime: whatever"), None);
    }

    /// 429 必须在 4xx 之前判掉：限流是「等一会儿」，403/404 是「换个源」，
    /// 两句话给的建议正好相反。
    #[test]
    fn rate_limiting_is_not_reported_as_a_dead_link() {
        assert_ne!(explain_error("status 429"), explain_error("status 403"));
    }

    /// 归不了类的时候，原文必须原样留在正文里 —— 否则用户手上只剩「下载失败」
    /// 四个字，我们也查不出他卡在哪。
    #[test]
    fn an_unclassified_error_keeps_its_original_text() {
        let text = download_error_text("tokio runtime: boom", 1, &[]);
        assert!(text.contains("tokio runtime: boom"));
    }

    /// 试过哪些源要写出来。只报一句「下载失败」的话，看起来就像我们压根
    /// 只有一个源、一次没成就放弃了。
    #[test]
    fn the_message_names_the_hosts_it_tried() {
        let source_errors = vec![
            (
                "https://modelscope.cn/runtime.tar".to_owned(),
                "os error 10060".to_owned(),
            ),
            (
                "https://cnb.cool/runtime.tar".to_owned(),
                "resume: status 404".to_owned(),
            ),
        ];
        let text = download_error_text("os error 10060", 3, &source_errors);
        let diagnostic = crate::diagnostics::decode(&text).unwrap().diagnostic;
        assert_eq!(diagnostic.code, "diag.network_timeout");
        assert_eq!(diagnostic.scope.attempt, Some(3));
        assert!(diagnostic.detail.text.contains("attempts: 3"));
        assert!(diagnostic
            .detail
            .text
            .contains("source: modelscope.cn -> os error 10060"));
        assert!(diagnostic
            .detail
            .text
            .contains("source: cnb.cool -> resume: status 404"));
        assert!(!diagnostic.detail.text.contains("hosts: "));
        assert!(diagnostic.detail.text.starts_with("os error 10060"));
    }
}
