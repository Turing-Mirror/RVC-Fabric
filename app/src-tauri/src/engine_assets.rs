//! engine-core and VB-Cable provisioning.
//!
//! Shared voice resources and virtual-cable provisioning.
//!
//! * **engine-core** — hubert + rmvpe + ffmpeg/ffprobe, shared by every GPU
//!   variant.
//! * **audio-tools** — ffmpeg/ffprobe alone, for users who skip the Runtime and
//!   engine-core but still use the audio library. Same root paths as engine-core,
//!   so the two packs never leave a second copy.
//! * **VB-Cable** — the virtual cable. Without it nothing the user says reaches
//!   the game, which is the whole point of the product.
//!
//! File URLs come from the catalog by SHA-256. Built-in CNB addresses remain
//! fallbacks; every archive is verified against its expected content hash.

use std::path::{Path, PathBuf};
use std::sync::atomic::AtomicBool;
use std::sync::{Arc, Mutex};

use serde_json::{json, Value};

use crate::extra_assets::{check_cancel, DownloadGuard};
use crate::{download, extract, paths};

pub(crate) const CNB_REPO: &str = "https://cnb.cool/Turing-Mirror/RVC-Fabric-Releases";

/// 同一时刻只允许一个引擎资源包在下载。
///
/// 触发入口有好几个：首跑补全、点「开启变声」、工具窗、更多页。以前每个
/// 入口各起一条下载线程，全往同一个 `.part` 里写：一个在续传追加，另一个
/// 走 ripget 把文件预分配成完整长度盖上去，最后 sha256 对不上，整包作废
/// 从零再来 —— 用户看到的就是「下完一遍又重新下一遍」（diag 26.8.22/1：
/// 两条重试循环交错了一上午，754MB 一次都没落地）。串行化之后后来的等先来
/// 的做完，轮到它时一看就绪了，直接返回。
static PACK_LOCK: Mutex<()> = Mutex::new(());

fn pack_lock() -> std::sync::MutexGuard<'static, ()> {
    PACK_LOCK.lock().unwrap_or_else(|e| e.into_inner())
}

fn cancellable_pack_lock(
    cancel: &AtomicBool,
) -> Result<std::sync::MutexGuard<'static, ()>, String> {
    loop {
        check_cancel(cancel)?;
        match PACK_LOCK.try_lock() {
            Ok(guard) => return Ok(guard),
            Err(std::sync::TryLockError::Poisoned(e)) => return Ok(e.into_inner()),
            Err(std::sync::TryLockError::WouldBlock) => {
                std::thread::sleep(std::time::Duration::from_millis(50));
            }
        }
    }
}

/// 内置清单里登记的包大小（字节）。拿不到就 0 —— 下载器按无提示处理，
/// 行为和从前一样。
///
/// 这个数喂给 `auto_connections` 和进度条分母：以前恒传 0，754MB 的
/// engine-core 只开一条连接慢慢爬（Runtime 有 6GB 大小可查所以有 16 条），
/// 慢网络下雪上加霜。
fn catalog_size_for(root: &Path, cache_name: &str) -> u64 {
    let data: Value = std::fs::read_to_string(root.join("configs").join("online_catalog.json"))
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_else(|| json!({}));
    for section in ["engine_core", "audio_tools", "vbcable", "extras"] {
        let Some(v) = data.get(section) else { continue };
        // 段本身就是条目（engine_core / vbcable 在清单里是单对象）。
        if v.get("name").and_then(|x| x.as_str()) == Some(cache_name) {
            return v.get("size_bytes").and_then(|x| x.as_u64()).unwrap_or(0);
        }
        // 或者是「名字 → 条目」的映射（extras 预留这种形状）。
        if let Value::Object(m) = v {
            for e in m.values() {
                if e.get("name").and_then(|x| x.as_str()) == Some(cache_name) {
                    return e.get("size_bytes").and_then(|x| x.as_u64()).unwrap_or(0);
                }
            }
        }
    }
    0
}

// ---------------------------------------------------------------------------
// engine-core
// ---------------------------------------------------------------------------

const ENGINE_CORE_SHA: &str = "ecb3231c7d26ad553e902ac24d40daf3d3fbe5786a7d8e78af8038fc389cab47";
const ENGINE_CORE_NAME: &str = "engine-core-260722.zip";

/// (relative path, minimum plausible size) — a truncated download must not
/// count as ready, which is why sizes are checked and not just existence.
fn engine_core_files() -> Vec<(&'static str, u64)> {
    vec![
        ("assets/hubert/hubert_base.pt", 1_000_000),
        ("assets/rmvpe/rmvpe.pt", 1_000_000),
        ("assets/rmvpe/rmvpe.onnx", 100_000),
        ("ffmpeg.exe", 1_000_000),
        ("ffprobe.exe", 1_000_000),
    ]
}

/// 核心输出、旧包的包裹目录以及下载缓存。共享目录本身不互斥。
pub(crate) fn engine_core_write_paths(root: &Path) -> Vec<PathBuf> {
    let mut files: Vec<_> = engine_core_files()
        .into_iter()
        .flat_map(|(rel, _)| {
            [
                root.join(rel),
                root.join("engine-core").join(rel),
                root.join("engine_core").join(rel),
            ]
        })
        .collect();
    let cache = paths::update_cache(root);
    files.extend(
        ["", ".part", ".part.src"].map(|suffix| cache.join(format!("{ENGINE_CORE_NAME}{suffix}"))),
    );
    files
}

pub fn engine_core_missing(root: &Path) -> Vec<String> {
    engine_core_files()
        .into_iter()
        .filter(|(rel, min)| {
            let p = root.join(rel);
            match std::fs::metadata(&p) {
                Ok(m) => !m.is_file() || m.len() < *min,
                Err(_) => true,
            }
        })
        .map(|(rel, _)| rel.to_string())
        .collect()
}

pub fn engine_core_ready(root: &Path) -> bool {
    engine_core_missing(root).is_empty()
}

// ---------------------------------------------------------------------------
// audio-tools
// ---------------------------------------------------------------------------

const AUDIO_TOOLS_SHA: &str = "cb64b8af7d50c8198cdf8a0adb023ab12e36fddbfd9d5d4b3fbe8ae007bfb1dc";
const AUDIO_TOOLS_NAME: &str = "audio-tools-261017.zip";
/// Shown in the download prompt before the request starts.
pub const AUDIO_TOOLS_SIZE: u64 = 70_906_118;

pub fn audio_tools_ready(root: &Path) -> bool {
    fabric_audio::decode::AudioTools::at(root).ready()
}

/// Download + extract ffmpeg/ffprobe into the install root. Returns at once
/// when they are already there (from engine-core or an older installer).
pub fn ensure_audio_tools(
    root: &Path,
    cancel: Arc<AtomicBool>,
    progress: Option<download::ProgressFn>,
) -> Result<(), String> {
    let _flight = pack_lock();
    if audio_tools_ready(root) {
        return Ok(());
    }
    fetch_and_extract(
        AUDIO_TOOLS_NAME,
        AUDIO_TOOLS_SHA,
        root,
        root,
        cancel,
        progress,
        None,
    )?;
    if !audio_tools_ready(root) {
        hoist_nested(root, "audio-tools");
    }
    if audio_tools_ready(root) {
        Ok(())
    } else {
        Err(crate::i18n::te("s.f36aff2870", &"ffmpeg.exe / ffprobe.exe"))
    }
}

// ---------------------------------------------------------------------------
// VB-Cable
// ---------------------------------------------------------------------------

const VBCABLE_SHA: &str = "0518435a76264856e4e2733ac22143ff16595c763cbf58106ed04d6895c6ddf5";
const VBCABLE_NAME: &str = "vbcable-setup.zip";

pub fn vbcable_dir(root: &Path) -> PathBuf {
    root.join("VBCABLE")
}

/// The unpacked pack must have both an installer and the driver files next to
/// it — the installer refuses to work from a directory without the INF/SYS.
pub fn vbcable_pack_ready(root: &Path) -> bool {
    let dir = vbcable_dir(root);
    find_vbcable_setup(&dir).is_some() && has_driver_files(&dir)
}

fn find_vbcable_setup(dir: &Path) -> Option<PathBuf> {
    for name in [
        "VBCABLE_Setup_x64.exe",
        "VBCABLE_Setup.exe",
        "VBCable_Setup_x64.exe",
    ] {
        let p = dir.join(name);
        if p.is_file() {
            return Some(p);
        }
    }
    let mut found: Vec<PathBuf> = std::fs::read_dir(dir)
        .ok()?
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| {
            p.extension()
                .and_then(|e| e.to_str())
                .map(|e| e.eq_ignore_ascii_case("exe"))
                == Some(true)
                && p.file_name()
                    .and_then(|n| n.to_str())
                    .map(|n| n.to_ascii_lowercase().contains("setup"))
                    == Some(true)
                && p.metadata().map(|m| m.len() > 50_000).unwrap_or(false)
        })
        .collect();
    found.sort();
    found.into_iter().next()
}

fn has_driver_files(dir: &Path) -> bool {
    let Ok(rd) = std::fs::read_dir(dir) else {
        return false;
    };
    rd.filter_map(|e| e.ok()).any(|e| {
        e.path()
            .extension()
            .and_then(|x| x.to_str())
            .map(|x| x.eq_ignore_ascii_case("inf") || x.eq_ignore_ascii_case("sys"))
            == Some(true)
    })
}

// ---------------------------------------------------------------------------
// Shared download + extract
// ---------------------------------------------------------------------------

/// engine-core / VB-Cable 的旧 CNB 备用地址。
///
/// 以前只有官方仓库一条 —— CNB 一挂，谁都装不上，而这是首次运行的必经之路。
/// 现在基址列表从清单来（`mirrors::lfs_bases`），官方仓库永远排第一，要加备份
/// 源改一行 JSON 就行，不用发新版本。
///
/// **这条路只对老制品有效。** 实测 engine-core 和 vbcable 按 sha 能取到
/// （206），而 setup 和新传的 vcredist 都是 404 —— 前两个是仓库当年还在用
/// git-lfs 时留下的对象，后来 LFS 清掉了，但对象永远留在历史里。之后用
/// Release 附件传上去的东西，**不会**进这个命名空间。
///
/// 所以每个包都必须另外挂一条按标签直连的地址（`release_urls`）。只写这一条
/// 的话，新加的包会在用户机器上报「下载失败」，而我们本地什么都测不出来。
fn lfs_urls(root: &Path, sha: &str) -> Vec<String> {
    crate::mirrors::lfs_bases(root)
        .into_iter()
        .map(|base| format!("{base}/-/lfs/{sha}"))
        .collect()
}

/// 按 Release 标签直连的下载地址，作为 `/-/lfs/<sha>` 的备用源。
///
/// 按 sha 寻址那条路要等 CNB 侧建索引，刚传上去的制品会 404 一段时间（实测
/// 新传的包直连 206、按 sha 404）。只挂一条源等于把「能不能装」押在一个我们
/// 控制不了的后台任务上。
///
/// 两条路指向同一个文件，而下载完照样按 sha 校验，多一条源不会放松任何检查。
pub fn release_urls(root: &Path, tag: &str, file: &str) -> Vec<String> {
    crate::mirrors::lfs_bases(root)
        .into_iter()
        .map(|base| format!("{base}/-/releases/download/{tag}/{file}"))
        .collect()
}

fn catalog_urls_for_pack(sha: &str, fallback: Vec<String>) -> Vec<String> {
    let data = crate::catalog::fetch_remote_catalog_cached(12).ok();
    crate::catalog::file_download_urls(data.as_ref(), sha, fallback)
}

/// Prefer catalog file URLs, then retain SHA-addressed and caller-supplied fallbacks.
pub fn fetch_pack_with_fallback(
    cache_name: &str,
    sha: &str,
    extra: Vec<String>,
    dest_root: &Path,
    root: &Path,
    cancel: Arc<AtomicBool>,
    progress: Option<download::ProgressFn>,
) -> Result<(), String> {
    let cache = paths::update_cache(root);
    std::fs::create_dir_all(&cache).map_err(|e| e.to_string())?;
    let archive = cache.join(cache_name);
    let cached_ok = archive.is_file() && download::verify_sha256(&archive, sha).is_ok();
    if !cached_ok {
        let mut urls = lfs_urls(root, sha);
        urls.extend(extra);
        let urls = catalog_urls_for_pack(sha, urls);
        download::download_request(
            download::DownloadRequest {
                urls,
                root: Some(root.to_path_buf()),
                dest: archive.clone(),
                expected_sha256: sha.to_string(),
                size_hint: catalog_size_for(root, cache_name),
                connections: None,
                kind: download::DownloadKind::Dependency,
            },
            cancel,
            progress,
        )
        .map_err(|e| crate::i18n::te("s.04c4e3b2b3", &(e)))?;
    }
    extract::extract_zip(&archive, dest_root).map_err(|e| crate::i18n::te("s.0707e8af4e", &(e)))?;
    let _ = std::fs::remove_file(&archive);
    Ok(())
}

/// 制品的 Release 标签。按 sha 寻址那条路只对**老制品**有效（见 `lfs_urls`
/// 上面那段），所以每个包都要能按标签直连兜底。
fn release_ref(cache_name: &str) -> Option<(&'static str, &'static str)> {
    match cache_name {
        ENGINE_CORE_NAME => Some(("engine-core", ENGINE_CORE_NAME)),
        VBCABLE_NAME => Some(("vbcable", VBCABLE_NAME)),
        AUDIO_TOOLS_NAME => Some(("audio-tools", AUDIO_TOOLS_NAME)),
        _ => None,
    }
}

fn fetch_and_extract(
    cache_name: &str,
    sha: &str,
    dest_root: &Path,
    root: &Path,
    cancel: Arc<AtomicBool>,
    progress: Option<download::ProgressFn>,
    reservation: Option<&DownloadGuard>,
) -> Result<(), String> {
    check_cancel(&cancel)?;
    let cache = paths::update_cache(root);
    std::fs::create_dir_all(&cache).map_err(|e| e.to_string())?;
    let archive = cache.join(cache_name);

    // Reuse a previously completed download, but only after verifying it.
    let cached_ok = archive.is_file() && download::verify_sha256(&archive, sha).is_ok();
    if !cached_ok {
        // Passing progress through is what keeps the first-run gate honest:
        // without it the bar sits still while the NIC is busy for minutes.
        let mut urls = if cache_name == AUDIO_TOOLS_NAME {
            Vec::new()
        } else {
            lfs_urls(root, sha)
        };
        if let Some((tag, file)) = release_ref(cache_name) {
            urls.extend(release_urls(root, tag, file));
        }
        let urls = catalog_urls_for_pack(sha, urls);
        download::download_request(
            download::DownloadRequest {
                urls,
                root: Some(root.to_path_buf()),
                dest: archive.clone(),
                expected_sha256: sha.to_string(),
                size_hint: if cache_name == AUDIO_TOOLS_NAME {
                    AUDIO_TOOLS_SIZE
                } else {
                    catalog_size_for(root, cache_name)
                },
                connections: None,
                kind: download::DownloadKind::Dependency,
            },
            cancel.clone(),
            progress,
        )
        .map_err(|e| crate::i18n::te("s.04c4e3b2b3", &(e)))?;
    }

    check_cancel(&cancel)?;
    if let Some(guard) = reservation {
        guard.claim_paths(archive_write_paths(&archive, dest_root)?)?;
    }
    extract::extract_zip(&archive, dest_root).map_err(|e| crate::i18n::te("s.0707e8af4e", &(e)))?;
    check_cancel(&cancel)?;
    let _ = std::fs::remove_file(&archive);
    Ok(())
}

/// 按 extract_zip 使用的 enclosed_name 登记包内实际文件，不能只假定包里有五个文件。
fn archive_write_paths(archive: &Path, root: &Path) -> Result<Vec<PathBuf>, String> {
    let file = std::fs::File::open(archive).map_err(|e| crate::i18n::te("s.e32a4f9295", &e))?;
    let mut zip = zip::ZipArchive::new(file).map_err(|e| crate::i18n::te("s.c9aafa74d7", &e))?;
    if zip.len() > crate::extract::ArchiveLimits::default().entries {
        return Err(crate::i18n::t("s.archiveEntryCountLimit"));
    }
    let mut files = Vec::new();
    for i in 0..zip.len() {
        let entry = zip.by_index(i).map_err(|e| e.to_string())?;
        if entry.is_dir() || entry.name().replace('\\', "/").ends_with('/') {
            continue;
        }
        let rel = entry
            .enclosed_name()
            .ok_or_else(|| crate::i18n::te("s.4a02ebe151", &entry.name()))?;
        files.push(root.join(rel));
    }
    Ok(files)
}

/// 只提升已知核心文件，不能用整目录替换删掉 assets/ 下正在下载的附加资源。
fn hoist_engine_core(root: &Path, name: &str, cancel: &AtomicBool) -> Result<(), String> {
    let nested = root.join(name);
    for (rel, _) in engine_core_files() {
        check_cancel(cancel)?;
        let from = nested.join(rel);
        if !from.is_file() {
            continue;
        }
        let to = root.join(rel);
        if let Some(parent) = to.parent() {
            std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        if to.is_file() {
            std::fs::remove_file(&to).map_err(|e| e.to_string())?;
        }
        std::fs::rename(&from, &to).map_err(|e| crate::i18n::t2("s.538ff61331", &rel, &e))?;
        let mut parent = from.parent();
        while let Some(dir) = parent.filter(|p| p.starts_with(&nested)) {
            if std::fs::remove_dir(dir).is_err() {
                break;
            }
            parent = dir.parent();
        }
    }
    Ok(())
}

/// Hoist `<dir>/<name>/*` up into `<dir>` when the zip carried a single
/// top-level folder of that name.
///
/// The VB-Cable pack ships this way about half the time; without the hoist the
/// installer lands at `VBCABLE/VBCABLE/VBCABLE_Setup_x64.exe`, nothing finds
/// it, and the user simply cannot install the virtual cable. The Python shell
/// had this same guard.
fn hoist_nested(dir: &Path, name: &str) {
    let nested = dir.join(name);
    if !nested.is_dir() {
        return;
    }
    let Ok(entries) = std::fs::read_dir(&nested) else {
        return;
    };
    for e in entries.filter_map(|e| e.ok()) {
        let from = e.path();
        let to = dir.join(e.file_name());
        if to.exists() {
            let _ = if to.is_dir() {
                std::fs::remove_dir_all(&to)
            } else {
                std::fs::remove_file(&to)
            };
        }
        let _ = std::fs::rename(&from, &to);
    }
    let _ = std::fs::remove_dir(&nested);
}

/// Download + extract engine-core into the install root.
///
/// `progress` mirrors the shared downloader's (done, total, phase) so the
/// caller can forward it to the UI. Before it existed, the first-run gate
/// showed a frozen bar during this step — several hundred MB of hubert / rmvpe
/// / ffmpeg with no event at all, which reads exactly like a hang.
pub(crate) fn ensure_engine_core(
    root: &Path,
    reservation: &DownloadGuard,
    progress: Option<download::ProgressFn>,
) -> Result<(), String> {
    // core 入口已拒绝重复任务；这里保留与 audio-tools 的互斥（共写 ffmpeg）。
    // 等待其它资源包时也能取消，附加资源不使用 PACK_LOCK。
    let cancel = &reservation.cancel;
    let _flight = cancellable_pack_lock(cancel)?;
    if engine_core_ready(root) {
        return Ok(());
    }
    fetch_and_extract(
        ENGINE_CORE_NAME,
        ENGINE_CORE_SHA,
        root,
        root,
        cancel.clone(),
        progress,
        Some(reservation),
    )?;
    if !engine_core_ready(root) {
        // Same guard: a single top-level folder in the zip would put
        // assets/ and ffmpeg.exe one level too deep.
        for name in ["engine-core", "engine_core"] {
            hoist_engine_core(root, name, cancel)?;
        }
    }
    check_cancel(cancel)?;
    let missing = engine_core_missing(root);
    if missing.is_empty() {
        Ok(())
    } else {
        Err(crate::i18n::te(
            "s.f36aff2870",
            &crate::i18n::join_list(&missing),
        ))
    }
}

/// Download + extract the VB-Cable pack into `VBCABLE/`. Does **not** run the
/// installer — that needs UAC and is a separate, user-initiated step.
pub fn ensure_vbcable_pack(
    root: &Path,
    cancel: Arc<AtomicBool>,
    progress: Option<download::ProgressFn>,
) -> Result<(), String> {
    // 与 engine-core 共用一把锁：两个包都走 update_cache 里的同一条下载管线，
    // 弱网下同时抢带宽只会两个都下不动，串行反而各自更快落地。
    let _flight = pack_lock();
    if vbcable_pack_ready(root) {
        return Ok(());
    }
    let dir = vbcable_dir(root);
    fetch_and_extract(
        VBCABLE_NAME,
        VBCABLE_SHA,
        &dir,
        root,
        cancel,
        progress,
        None,
    )?;
    if !vbcable_pack_ready(root) {
        // Some builds of the pack have a single top-level VBCABLE/ folder.
        hoist_nested(&dir, "VBCABLE");
    }
    if vbcable_pack_ready(root) {
        Ok(())
    } else {
        Err(crate::i18n::t("s.vbcablePackBroken").into())
    }
}

/// Official install location after a successful setup. Windows "Apps &
/// features" points here. Uninstall must run this copy when it exists;
/// the downloaded pack is only a fallback (user may have installed Cable
/// themselves, or the pack has not been fetched yet).
fn system_vbcable_dirs() -> Vec<PathBuf> {
    let mut out = Vec::new();
    for key in ["ProgramFiles", "ProgramFiles(x86)"] {
        if let Ok(pf) = std::env::var(key) {
            let dir = PathBuf::from(pf).join("VB").join("CABLE");
            if !out.iter().any(|p| p == &dir) {
                out.push(dir);
            }
        }
    }
    out
}

pub fn vbcable_system_dir() -> Option<PathBuf> {
    system_vbcable_dirs()
        .into_iter()
        .find(|d| find_vbcable_setup(d).is_some())
}

/// Driver is on the machine (setup lives under Program Files), not just
/// that we have a downloaded pack. Device names only appear after reboot,
/// so the Help page cannot rely on the worker list alone.
pub fn vbcable_installed() -> bool {
    vbcable_system_dir().is_some()
}

fn pick_setup_dir(root: &Path, prefer_system: bool) -> Result<(PathBuf, PathBuf), String> {
    if prefer_system {
        if let Some(dir) = vbcable_system_dir() {
            if let Some(setup) = find_vbcable_setup(&dir) {
                return Ok((dir, setup));
            }
        }
    }
    let dir = vbcable_dir(root);
    let setup = find_vbcable_setup(&dir).ok_or(crate::i18n::t("s.vbcableNoSetup"))?;
    Ok((dir, setup))
}

/// `-i -h` / `-u -h` 是 VB-Audio 官方静默参数（i=install，u=uninstall，h=不显示界面）。
/// 提权躲不掉 —— 动的是驱动，系统那道 UAC 必须由用户点确认。
///
/// cwd 必须是安装程序所在目录：它要从工作目录里找 INF/SYS，找不到就装不上。
///
/// `-Wait -PassThru` 之后把安装程序的退出码原样带回来。以前是 spawn 完就
/// 返回，界面只能说「已启动安装程序」，装成没装成谁都不知道。
#[cfg(target_os = "windows")]
fn run_vbcable_setup(setup: &Path, dir: &Path, uninstall: bool) -> Result<(), String> {
    use std::os::windows::process::CommandExt;

    let args = if uninstall { "'-u','-h'" } else { "'-i','-h'" };
    let fail_key = if uninstall {
        "s.vbcableUninstallFailedCode"
    } else {
        "s.vbcableFailedCode"
    };
    let cancel_key = if uninstall {
        "s.vbcableUninstallCancelled"
    } else {
        "s.vbcableCancelled"
    };
    // UAC 被用户点「否」时 Start-Process 抛异常，单靠退出码分不出「拒绝提权」
    // 和「装失败」。这里把它归一成 1223（ERROR_CANCELLED）。
    let ps = format!(
        "try {{ $p = Start-Process -FilePath '{}' -ArgumentList {args} \
         -WorkingDirectory '{}' -Verb RunAs -Wait -PassThru }} catch {{ exit 1223 }}; \
         exit $p.ExitCode",
        setup.to_string_lossy().replace('\'', "''"),
        dir.to_string_lossy().replace('\'', "''"),
    );
    let status = std::process::Command::new("powershell")
        .args([
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-Command",
            &ps,
        ])
        .creation_flags(0x08000000) // CREATE_NO_WINDOW：别闪一下黑框
        .status()
        .map_err(|e| crate::i18n::te("s.23220ab448", &(e)))?;
    match status.code() {
        // 3010 = 做完了，等重启生效。对用户来说是成功。
        Some(0) | Some(3010) => Ok(()),
        Some(1223) => Err(crate::i18n::t(cancel_key)),
        code => Err(vbcable_failure(setup, uninstall, code, fail_key)),
    }
}

/// 安装程序失败时带上退出码与程序路径，诊断按「虚拟声卡」归类，而不是笼统的
/// 「运行环境补全」。VB-Audio 没有公开退出码的含义，这里只如实记录。
fn vbcable_failure(setup: &Path, uninstall: bool, code: Option<i32>, fail_key: &str) -> String {
    let mut e = fabric_diagnostics::Evidence::new(
        fabric_diagnostics::Feature::Provision,
        crate::diagnostics::error_id(),
    );
    e.stage = Some("vbcable".into());
    e.source_code = Some(fail_key.into());
    e.exit_code = code;
    e.text = match code {
        Some(c) => format!(
            "VB-Cable setup ({}) exited with code {c} (0x{:08X})",
            if uninstall { "-u -h" } else { "-i -h" },
            c as u32
        ),
        None => "VB-Cable setup ended without an exit code".into(),
    };
    e.context.executable = Some(setup.to_string_lossy().into_owned());
    e.context.outcome = Some(fabric_diagnostics::Outcome::Failed);
    e.context.retry_safe = Some(true);
    crate::diagnostics::failure(e, crate::i18n::t(fail_key)).encoded()
}

#[cfg(target_os = "windows")]
pub fn install_vbcable(root: &Path) -> Result<(), String> {
    let (dir, setup) = pick_setup_dir(root, false)?;
    run_vbcable_setup(&setup, &dir, false)
}

#[cfg(target_os = "windows")]
pub fn uninstall_vbcable(root: &Path) -> Result<(), String> {
    let (dir, setup) = pick_setup_dir(root, true)?;
    run_vbcable_setup(&setup, &dir, true)
}

#[cfg(not(target_os = "windows"))]
pub fn install_vbcable(_root: &Path) -> Result<(), String> {
    Err(crate::i18n::t("s.vbcableWindowsOnly").into())
}

#[cfg(not(target_os = "windows"))]
pub fn uninstall_vbcable(_root: &Path) -> Result<(), String> {
    Err(crate::i18n::t("s.vbcableWindowsOnly").into())
}

/// Status for the first-run gate and the Help page.
pub fn assets_status(root: &Path) -> Value {
    let missing = engine_core_missing(root);
    json!({
        "engine_core_ready": missing.is_empty(),
        "engine_core_missing": missing,
        "engine_core_size_bytes": catalog_size_for(root, ENGINE_CORE_NAME),
        "audio_tools_ready": audio_tools_ready(root),
        "audio_tools_size_bytes": AUDIO_TOOLS_SIZE,
        "vbcable_pack_ready": vbcable_pack_ready(root),
        "vbcable_installed": vbcable_installed(),
        "vbcable_dir": vbcable_dir(root).to_string_lossy(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn core_hoist_preserves_neighboring_extras_and_partial_downloads() {
        let root = crate::testutil::scratch("core-hoist-neighbors");
        let nested = root.join("engine-core/assets/rmvpe");
        let extra = root.join("assets/pymss");
        std::fs::create_dir_all(&nested).unwrap();
        std::fs::create_dir_all(&extra).unwrap();
        std::fs::write(nested.join("rmvpe.pt"), b"core").unwrap();
        std::fs::write(extra.join("model.ckpt"), b"installed").unwrap();
        std::fs::write(extra.join("model.ckpt.part.part"), b"downloading").unwrap();
        hoist_engine_core(&root, "engine-core", &AtomicBool::new(false)).unwrap();
        assert_eq!(
            std::fs::read(root.join("assets/rmvpe/rmvpe.pt")).unwrap(),
            b"core"
        );
        assert_eq!(
            std::fs::read(extra.join("model.ckpt")).unwrap(),
            b"installed"
        );
        assert_eq!(
            std::fs::read(extra.join("model.ckpt.part.part")).unwrap(),
            b"downloading"
        );
        assert!(!root.join("engine-core").exists());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn core_archive_reserves_actual_members_before_extraction() {
        use std::io::Write;
        let root = crate::testutil::scratch("core-archive-conflict");
        std::fs::create_dir_all(&root).unwrap();
        let archive = root.join("core.zip");
        let mut zip = zip::ZipWriter::new(std::fs::File::create(&archive).unwrap());
        zip.start_file(
            "assets/pymss/unexpected.ckpt",
            zip::write::SimpleFileOptions::default(),
        )
        .unwrap();
        zip.write_all(b"core member").unwrap();
        zip.finish().unwrap();
        let paths = archive_write_paths(&archive, &root).unwrap();
        assert_eq!(paths, vec![root.join("assets/pymss/unexpected.ckpt")]);
        let extra = crate::extra_assets::begin_download("test-archive-extra").unwrap();
        extra.claim_paths(paths).unwrap();
        let core = crate::extra_assets::begin_download("test-archive-core").unwrap();
        let sha = download::file_sha256(&archive).unwrap();
        // Point the pack cache at the archive without needing any network.
        let cache = paths::update_cache(&root);
        std::fs::create_dir_all(&cache).unwrap();
        std::fs::copy(&archive, cache.join("test-core.zip")).unwrap();
        assert!(fetch_and_extract(
            "test-core.zip",
            &sha,
            &root,
            &root,
            core.cancel.clone(),
            None,
            Some(&core)
        )
        .is_err());
        assert!(!root.join("assets/pymss/unexpected.ckpt").exists());
        drop(extra);
        fetch_and_extract(
            "test-core.zip",
            &sha,
            &root,
            &root,
            core.cancel.clone(),
            None,
            Some(&core),
        )
        .unwrap();
        assert_eq!(
            std::fs::read(root.join("assets/pymss/unexpected.ckpt")).unwrap(),
            b"core member"
        );
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn cancellation_is_observed_before_waiting_for_the_pack_lock() {
        let _lang = crate::i18n::testing::pin("zh-CN");
        let _held = pack_lock();
        assert_eq!(
            cancellable_pack_lock(&AtomicBool::new(true)).err(),
            Some(crate::i18n::t("s.a5ffdc95ee"))
        );
    }

    #[test]
    fn cancelled_cached_pack_does_not_start_extraction() {
        let _lang = crate::i18n::testing::pin("zh-CN");
        let root = crate::testutil::scratch("core-cancel-before-extract");
        let result = fetch_and_extract(
            ENGINE_CORE_NAME,
            ENGINE_CORE_SHA,
            &root,
            &root,
            Arc::new(AtomicBool::new(true)),
            None,
            None,
        );
        assert_eq!(result, Err(crate::i18n::t("s.a5ffdc95ee")));
        assert!(!root.exists());
    }

    #[test]
    fn catalog_size_feeds_the_engine_core_download() {
        // 754MB 的包以前 size_hint 恒为 0，auto_connections 只给一条连接慢慢
        // 爬，进度条连分母都没有。大小得从内置清单里查出来。
        let root = crate::testutil::scratch("catalog-size");
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("configs")).unwrap();
        std::fs::write(
            root.join("configs").join("online_catalog.json"),
            r#"{"engine_core":{"name":"engine-core-260722.zip","size_bytes":753796337}}"#,
        )
        .unwrap();
        assert_eq!(
            catalog_size_for(&root, "engine-core-260722.zip"),
            753_796_337
        );
        assert_eq!(catalog_size_for(&root, "not-in-catalog.zip"), 0);
        assert_eq!(assets_status(&root)["engine_core_size_bytes"], 753_796_337);
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn missing_when_root_is_empty() {
        let tmp = crate::testutil::scratch("engine-core-test");
        let _ = std::fs::create_dir_all(&tmp);
        assert_eq!(engine_core_missing(&tmp).len(), 5);
        assert!(!engine_core_ready(&tmp));
    }

    #[test]
    fn truncated_file_does_not_count_as_ready() {
        let tmp = crate::testutil::scratch("engine-core-trunc");
        let f = tmp.join("assets/hubert");
        let _ = std::fs::create_dir_all(&f);
        let _ = std::fs::write(f.join("hubert_base.pt"), b"too small");
        assert!(engine_core_missing(&tmp)
            .iter()
            .any(|m| m.contains("hubert_base.pt")));
    }

    #[test]
    fn hoists_a_single_nested_folder() {
        // The VB-Cable pack sometimes ships with a top-level VBCABLE/ folder.
        // Without the hoist the installer ends up one level too deep and the
        // user simply cannot install the virtual cable.
        let base = crate::testutil::scratch("hoist-test");
        let _ = std::fs::remove_dir_all(&base);
        let nested = base.join("VBCABLE");
        std::fs::create_dir_all(&nested).unwrap();
        std::fs::write(nested.join("VBCABLE_Setup_x64.exe"), b"x".repeat(60_000)).unwrap();
        std::fs::write(nested.join("vbcable.inf"), b"inf").unwrap();

        assert!(
            find_vbcable_setup(&base).is_none(),
            "before hoist: nothing at top"
        );
        hoist_nested(&base, "VBCABLE");
        assert!(
            find_vbcable_setup(&base).is_some(),
            "after hoist: setup found"
        );
        assert!(has_driver_files(&base), "after hoist: inf found");
        assert!(!nested.exists(), "nested dir removed");
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn lfs_url_is_sha_addressed() {
        let root = crate::testutil::scratch("lfs-url");
        let _ = std::fs::remove_dir_all(&root);
        let u = lfs_urls(&root, ENGINE_CORE_SHA);
        // 没有清单时就只有官方仓库那一条
        assert_eq!(u.len(), 1);
        assert!(u[0].starts_with(CNB_REPO));
        assert!(u[0].ends_with(ENGINE_CORE_SHA));
        assert!(u[0].contains("/-/lfs/"));
    }

    #[test]
    fn system_vbcable_dirs_are_under_program_files() {
        let dirs = system_vbcable_dirs();
        for d in &dirs {
            assert!(
                d.ends_with(Path::new("VB").join("CABLE")),
                "unexpected system cable dir: {}",
                d.display()
            );
        }
    }

    #[test]
    fn a_release_tag_url_is_built_for_every_mirror() {
        // 按 sha 寻址要等 CNB 建索引，新传的包会 404 一阵子。备用源必须跟着
        // 镜像一起铺开，只有官方仓一条的话 CNB 一挂就全断。
        let root = crate::testutil::scratch("rel-url");
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("configs")).unwrap();
        std::fs::write(
            root.join("configs").join("online_catalog.json"),
            r#"{"download_mirrors":{"lfs":["https://backup.example.cn/Turing-Mirror/Rel"]}}"#,
        )
        .unwrap();
        let u = release_urls(&root, "vcredist", "vcredist-x64.zip");
        assert_eq!(u.len(), 2, "{u:?}");
        assert!(u[0].starts_with(CNB_REPO), "官方仓库必须还是第一个");
        assert!(
            u[0].ends_with("/-/releases/download/vcredist/vcredist-x64.zip"),
            "{}",
            u[0]
        );
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn lfs_urls_pick_up_catalog_mirrors() {
        // engine-core 是首次运行的必经之路，以前只有一个源，CNB 一挂谁都装不上。
        let root = crate::testutil::scratch("lfs-mirror");
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("configs")).unwrap();
        std::fs::write(
            root.join("configs").join("online_catalog.json"),
            r#"{"download_mirrors":{"lfs":["https://backup.example.cn/Turing-Mirror/Rel"]}}"#,
        )
        .unwrap();
        let u = lfs_urls(&root, ENGINE_CORE_SHA);
        assert_eq!(u.len(), 2, "{u:?}");
        assert!(u[0].starts_with(CNB_REPO), "官方仓库必须还是第一个");
        assert!(u[1].starts_with("https://backup.example.cn/"));
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    #[ignore = "Read-only live catalog check; ModelScope publication is controlled separately"]
    fn live_dependency_catalog_urls() {
        let data = crate::catalog::fetch_remote_catalog_cached(20).expect("Read live index.json");
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let mut failures = Vec::new();
        println!("CATALOG_CHECK_AT {}", chrono::Utc::now().to_rfc3339());
        for (key, name, sha) in [
            ("engine_core", ENGINE_CORE_NAME, ENGINE_CORE_SHA),
            ("vbcable", VBCABLE_NAME, VBCABLE_SHA),
        ] {
            let (tag, file) = release_ref(name).unwrap();
            let mut fallback = lfs_urls(&root, sha);
            fallback.extend(release_urls(&root, tag, file));
            let urls = catalog_urls_for_pack(sha, fallback);
            let raw_first = data[key]["urls"][0].as_str().unwrap_or_default();
            let first = urls.first().map(String::as_str).unwrap_or_default();
            let pass = first == raw_first.trim()
                && first.starts_with("https://modelscope.cn/models/Kara251/kara-rvc-model/");
            println!(
                "CATALOG_URL_RESULT {}",
                json!({"key":key,"sha256":sha,"catalog_sha256":data[key]["sha256"],
                    "catalog_first":raw_first,"urls":urls,"pass":pass})
            );
            if !pass {
                failures.push(key);
            }
        }
        assert!(
            failures.is_empty(),
            "ModelScope is not first for: {failures:?}"
        );
    }
}
