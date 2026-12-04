//! 按需下载的附加资源：分离模型、训练底模。
//!
//! 和 `engine_assets.rs` 的区别是**规格不写死在客户端里**。engine-core 和
//! VB-Cable 各只有一个版本，sha256 硬编码在二进制里没问题；但分离模型和训练
//! 底模是会加的 —— 每加一个模型就发一版客户端，谁都受不了。
//!
//! 所以规格从线上清单的 `extras` 段读：
//!
//! ```json
//! "extras": {
//!   "pymss_vocals": {
//!     "label": "人声分离模型",
//!     "dest": "assets/pymss",
//!     "files": [{"name": "...ckpt", "sha256": "...", "size_bytes": 1,
//!                "channel": "release", "release_tag": "pymss"}]
//!   }
//! }
//! ```
//!
//! `dest` 是相对安装根目录的路径，**只允许相对路径**：清单是从网上拉的，
//! 让它决定一个绝对路径等于把任意写文件的权限交出去。

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

use serde_json::{json, Value};
use tauri::{AppHandle, Emitter};

use crate::{catalog, download};

const CNB_REPO: &str = "https://cnb.cool/Turing-Mirror/RVC-Fabric-Releases";

/// key、文件占用和取消标志一起登记/释放，重试不能拿到上一轮的标志。
static RESERVATIONS: Mutex<Option<Reservations>> = Mutex::new(None);

#[derive(Default)]
struct Reservations {
    tasks: HashMap<String, Reservation>,
}

struct Reservation {
    extra_key: Option<String>,
    cancel: Option<Arc<AtomicBool>>,
    files: HashSet<PathBuf>,
}

impl Reservations {
    fn occupy(&mut self, id: &str, task: Reservation) -> Result<(), String> {
        if self.tasks.contains_key(id) {
            return Err(crate::i18n::t("s.42b898eb36"));
        }
        self.tasks.insert(id.to_owned(), task);
        Ok(())
    }

    fn claim(&mut self, id: &str, paths: Vec<PathBuf>) -> Result<(), String> {
        let files: HashSet<_> = paths.iter().map(|p| file_identity(p)).collect();
        if self
            .tasks
            .iter()
            .any(|(other, task)| other != id && !task.files.is_disjoint(&files))
        {
            return Err(crate::i18n::t("s.42b898eb36"));
        }
        self.tasks
            .get_mut(id)
            .expect("active reservation")
            .files
            .extend(files);
        Ok(())
    }

    fn cancel(&self, key: Option<&str>) {
        for task in self.tasks.values().filter(|task| {
            task.extra_key
                .as_deref()
                .is_some_and(|k| key.is_none_or(|wanted| wanted == k))
        }) {
            if let Some(flag) = &task.cancel {
                flag.store(true, Ordering::SeqCst);
            }
        }
    }
}

/// 与卸载判定共用文件使用同一个完整路径身份；Windows 路径不区分大小写。
fn file_identity(path: &Path) -> PathBuf {
    #[cfg(windows)]
    {
        PathBuf::from(path.to_string_lossy().to_lowercase())
    }
    #[cfg(not(windows))]
    {
        path.to_path_buf()
    }
}

fn occupied_keys() -> Vec<String> {
    let g = RESERVATIONS.lock().unwrap_or_else(|e| e.into_inner());
    g.as_ref()
        .map(|r| {
            r.tasks
                .values()
                .filter_map(|t| t.extra_key.clone())
                .collect()
        })
        .unwrap_or_default()
}

pub(crate) struct DownloadGuard {
    id: String,
    pub(crate) cancel: Arc<AtomicBool>,
}

impl DownloadGuard {
    fn new(id: String, extra_key: Option<String>, cancellable: bool) -> Result<Self, String> {
        let cancel = Arc::new(AtomicBool::new(false));
        RESERVATIONS
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .get_or_insert_with(Reservations::default)
            .occupy(
                &id,
                Reservation {
                    extra_key,
                    cancel: cancellable.then(|| cancel.clone()),
                    files: HashSet::new(),
                },
            )?;
        Ok(Self { id, cancel })
    }

    pub(crate) fn claim_paths(&self, paths: Vec<PathBuf>) -> Result<(), String> {
        RESERVATIONS
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .as_mut()
            .expect("active reservations")
            .claim(&self.id, paths)
    }
}

impl Drop for DownloadGuard {
    fn drop(&mut self) {
        if let Some(r) = RESERVATIONS
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .as_mut()
        {
            r.tasks.remove(&self.id);
        }
    }
}

pub(crate) fn begin_download(key: &str) -> Result<DownloadGuard, String> {
    DownloadGuard::new(format!("extra:{key}"), Some(key.to_owned()), true)
}

pub(crate) fn reserve_engine_core(paths: Vec<PathBuf>) -> Result<DownloadGuard, String> {
    let guard = DownloadGuard::new("core".into(), None, true)?;
    guard.claim_paths(paths)?;
    Ok(guard)
}

pub fn cancel(key: Option<&str>) {
    if let Some(r) = RESERVATIONS
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .as_ref()
    {
        r.cancel(key);
    }
}

fn spec_file_paths(root: &Path, spec: &ExtraSpec) -> Result<Vec<PathBuf>, String> {
    let dir =
        safe_dest(root, &spec.dest).ok_or_else(|| crate::i18n::te("s.341bc35cbf", &spec.dest))?;
    Ok(spec.files.iter().map(|f| dir.join(&f.name)).collect())
}

/// download_file 的目标也是临时名，底层还会追加 .part / .part.src。
fn extra_write_paths(root: &Path, spec: &ExtraSpec) -> Result<Vec<PathBuf>, String> {
    Ok(spec_file_paths(root, spec)?
        .into_iter()
        .flat_map(|path| {
            ["", ".part", ".part.part", ".part.part.src"].map(|suffix| {
                let mut name = path.as_os_str().to_owned();
                name.push(suffix);
                PathBuf::from(name)
            })
        })
        .collect())
}

pub(crate) fn check_cancel(cancel: &AtomicBool) -> Result<(), String> {
    if cancel.load(Ordering::SeqCst) {
        Err(crate::i18n::t("s.a5ffdc95ee"))
    } else {
        Ok(())
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct ExtraFile {
    pub name: String,
    pub sha256: String,
    pub size_bytes: u64,
    pub urls: Vec<String>,
}

impl ExtraFile {
    /// Release 附件按平铺文件名寻址（上传时就是按 base name 传的），
    /// 清单里的 `name` 可以是嵌套相对路径（只决定本地摆哪），拼 URL 只用末段。
    pub fn base_name(&self) -> &str {
        self.name.rsplit('/').next().unwrap_or(&self.name)
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct ExtraSpec {
    pub key: String,
    pub label: String,
    pub label_i18n: HashMap<String, String>,
    pub dest: String,
    /// 客户端分组：`train` 训练音色 / `separate` 人声分离 / `other`。
    pub group: String,
    /// 对应功能的推荐项（列表里排前、标「推荐」）。
    pub recommended: bool,
    /// 组内排序，越小越靠前。
    pub order: i32,
    /// 给用户看的用途说明，不是路径。
    pub notes: String,
    pub notes_i18n: HashMap<String, String>,
    pub files: Vec<ExtraFile>,
}

impl ExtraSpec {
    pub fn total_bytes(&self) -> u64 {
        self.files.iter().map(|f| f.size_bytes).sum()
    }
}

/// 老清单没写 group 时按 key 兜底，避免下载列表又堆成一坨无意义名字。
fn infer_group(key: &str, raw: &str) -> String {
    let g = raw.trim().to_ascii_lowercase();
    if g == "train" || g == "separate" || g == "other" {
        return g;
    }
    if key.starts_with("pretrained") {
        "train".into()
    } else if key.starts_with("pymss") || key.starts_with("uvr") {
        "separate".into()
    } else {
        "other".into()
    }
}

fn group_rank(g: &str) -> u8 {
    match g {
        "train" => 0,
        "separate" => 1,
        _ => 2,
    }
}

/// 清单里的 `dest` 只能是安装目录下的相对路径。
///
/// 这是从网上拉来的字符串。放行 `C:\Windows\System32` 或 `../..` 就等于把
/// 任意写文件的能力交给了任何能改到那份清单的人。
fn safe_dest(root: &Path, dest: &str) -> Option<PathBuf> {
    let d = dest.trim().replace('\\', "/");
    if d.is_empty() {
        return None;
    }
    let p = Path::new(&d);
    if p.is_absolute() || d.starts_with("//") || d.contains(':') {
        return None;
    }
    let mut out = root.to_path_buf();
    for part in p.components() {
        match part {
            std::path::Component::Normal(s) => out.push(s),
            // `.` 无害但没意义；`..` 是要拦的那个。一律拒绝，规则简单好审。
            _ => return None,
        }
    }
    Some(out)
}

/// 清单里的文件名同样是拼进路径的字符串，但允许嵌套相对路径：PyMSS 的模型
/// 要按 `vocal/vocal_extraction/xxx.ckpt` 这种目录摆放才能被引擎解析到。
/// 规则与 `safe_dest` 同源：只放行普通目录段，`.` 与 `..` 一律拒绝。
fn safe_name(name: &str) -> Option<String> {
    let n = name.trim().replace('\\', "/");
    if n.is_empty() || n.contains(':') || n.starts_with('/') {
        return None;
    }
    let mut out: Vec<&str> = Vec::new();
    for part in n.split('/') {
        match part {
            // 空段 = `a//b` 或结尾斜杠，无意义且可能让路径解析出歧义，拒绝。
            "" | "." | ".." => return None,
            s => out.push(s),
        }
    }
    Some(out.join("/"))
}

fn normalize_sha(s: &str) -> String {
    s.chars()
        .filter(|c| c.is_ascii_hexdigit())
        .collect::<String>()
        .to_ascii_lowercase()
}

fn localized_map(blob: &Value, key: &str) -> HashMap<String, String> {
    blob.get(key)
        .and_then(Value::as_object)
        .map(|map| {
            map.iter()
                .filter_map(|(locale, value)| {
                    value
                        .as_str()
                        .map(str::trim)
                        .filter(|text| !text.is_empty())
                        .map(|text| (locale.clone(), text.to_string()))
                })
                .collect()
        })
        .unwrap_or_default()
}

fn release_url(tag: &str, name: &str) -> String {
    format!("{CNB_REPO}/-/releases/download/{tag}/{name}")
}

fn lfs_url(sha: &str) -> String {
    format!("{CNB_REPO}/-/lfs/{sha}")
}

/// 把清单里的一条 `extras` 解析成规格。任何一个文件不合法就整条丢掉 ——
/// 下一半的模型不如没有。
pub fn parse_spec(key: &str, blob: &Value) -> Option<ExtraSpec> {
    let dest = blob
        .get("dest")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    if dest.trim().is_empty() {
        return None;
    }
    let label = blob
        .get("label")
        .and_then(|v| v.as_str())
        .unwrap_or(key)
        .to_string();
    let notes = blob
        .get("notes")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let label_i18n = localized_map(blob, "label_i18n");
    let notes_i18n = localized_map(blob, "notes_i18n");
    let group = infer_group(
        key,
        blob.get("group").and_then(|v| v.as_str()).unwrap_or(""),
    );
    let recommended = blob
        .get("recommended")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let order = blob.get("order").and_then(|v| v.as_i64()).unwrap_or(100) as i32;
    let default_tag = blob
        .get("release_tag")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();

    let arr = blob.get("files")?.as_array()?;
    let mut files = Vec::new();
    for f in arr {
        let name = safe_name(f.get("name").or_else(|| f.get("file"))?.as_str()?)?;
        let sha = normalize_sha(f.get("sha256").and_then(|v| v.as_str()).unwrap_or(""));
        if sha.len() != 64 {
            return None; // 没有可校验的哈希就不下：几百 MB 下错了没人看得出来
        }
        let size = f.get("size_bytes").and_then(|v| v.as_u64()).unwrap_or(0);
        let channel = f
            .get("channel")
            .and_then(|v| v.as_str())
            .unwrap_or("release")
            .to_ascii_lowercase();
        let tag = f
            .get("release_tag")
            .and_then(|v| v.as_str())
            .unwrap_or(&default_tag)
            .to_string();

        let mut urls: Vec<String> = f
            .get("urls")
            .and_then(|v| v.as_array())
            .map(|a| {
                a.iter()
                    .filter_map(|u| u.as_str())
                    .map(str::trim)
                    .filter(|u| u.starts_with("https://"))
                    .map(str::to_string)
                    .collect()
            })
            .unwrap_or_default();
        if urls.is_empty() {
            let base = name.rsplit('/').next().unwrap_or(&name);
            urls.push(if channel == "lfs" {
                lfs_url(&sha)
            } else if tag.trim().is_empty() {
                return None;
            } else {
                release_url(&tag, base)
            });
        }
        files.push(ExtraFile {
            name,
            sha256: sha,
            size_bytes: size,
            urls,
        });
    }
    if files.is_empty() {
        return None;
    }
    Some(ExtraSpec {
        key: key.to_string(),
        label,
        label_i18n,
        dest,
        group,
        recommended,
        order,
        notes,
        notes_i18n,
        files,
    })
}

fn extras_from(data: &Value) -> Vec<ExtraSpec> {
    let Some(map) = data.get("extras").and_then(|v| v.as_object()) else {
        return Vec::new();
    };
    let mut out: Vec<ExtraSpec> = map.iter().filter_map(|(k, v)| parse_spec(k, v)).collect();
    // 训练 → 分离 → 其它；组内推荐优先，再按 order / key。
    out.sort_by(|a, b| {
        group_rank(&a.group)
            .cmp(&group_rank(&b.group))
            .then_with(|| b.recommended.cmp(&a.recommended))
            .then_with(|| a.order.cmp(&b.order))
            .then_with(|| a.key.cmp(&b.key))
    });
    out
}

/// 读安装目录里的内置清单 `configs/online_catalog.json`（离线兜底）。
fn local_catalog(root: &Path) -> Value {
    let p = root.join("configs").join("online_catalog.json");
    match std::fs::read_to_string(&p) {
        Ok(s) => serde_json::from_str(&s).unwrap_or_else(|_| json!({})),
        Err(_) => json!({}),
    }
}

fn extras_nonempty(data: &Value) -> bool {
    data.get("extras")
        .and_then(|v| v.as_object())
        .map(|m| !m.is_empty())
        .unwrap_or(false)
}

/// 优先线上，拿不到或 extras 为空时用内置清单顶上。
///
/// 下载 URL 仍指向 CNB，所以「能列清单」≠「能下下来」；但至少用户能看清
/// 训练 / 分离分别该下什么，而不是对着空列表发呆。
fn catalog_for_extras(root: &Path, prefer_remote: bool) -> (Value, bool) {
    if prefer_remote {
        match catalog::fetch_remote_catalog_cached(12) {
            Ok(remote) if extras_nonempty(&remote) => return (remote, true),
            Ok(_remote) => {
                // 线上通了但还没登记 extras（老 index）→ 用内置补。
                let local = local_catalog(root);
                if extras_nonempty(&local) {
                    return (local, true);
                }
                return (local, true);
            }
            Err(_) => return (local_catalog(root), false),
        }
    }
    (local_catalog(root), false)
}

/// 线上清单里的全部附加资源。
///
/// `available` 说的是**清单拿到没有**，不是**清单里有没有东西**。以前这两件
/// 事被合成一个判断（`!specs.is_empty()`），结果清单明明拉下来了、只是里面
/// 一个模型都没登记，界面却报「暂时无法获取下载清单，检查网络后再试」——
/// 让用户去查一个根本没坏的网络。
pub fn list(root: &Path) -> Value {
    let (data, reachable) = catalog_for_extras(root, true);
    let specs = extras_from(&data);
    let items: Vec<Value> = specs
        .iter()
        .map(|s| {
            let dir = safe_dest(root, &s.dest);
            let installed = dir
                .as_ref()
                .map(|d| s.files.iter().all(|f| file_ok(&d.join(&f.name), f)))
                .unwrap_or(false);
            json!({
                "key": s.key,
                "label": s.label,
                "label_i18n": s.label_i18n,
                "dest": s.dest,
                "group": s.group,
                "recommended": s.recommended,
                "order": s.order,
                "notes": s.notes,
                "notes_i18n": s.notes_i18n,
                "size_bytes": s.total_bytes(),
                "files": s.files.iter().map(|f| f.base_name().to_string()).collect::<Vec<_>>(),
                "installed": installed,
            })
        })
        .collect();
    let keys = occupied_keys();
    json!({
        "available": reachable,
        "items": items,
        "busy": !keys.is_empty(),
        "busy_keys": keys,
    })
}

/// 已经在本地且大小对得上。**不在这里重算 sha256** —— 六百 MB 的文件每次开
/// 界面都哈希一遍，用户会以为软件卡死了。哈希在下载完那一刻校验过。
fn file_ok(p: &Path, f: &ExtraFile) -> bool {
    match std::fs::metadata(p) {
        Ok(m) if m.is_file() => {
            if f.size_bytes > 0 {
                m.len() == f.size_bytes
            } else {
                m.len() > 0
            }
        }
        _ => false,
    }
}

/// 删完文件顺手收掉空下来的子目录，止步于 `dest` 本身。
///
/// `dest` 留着不删：它是十几条资源共用的（分离模型全在 `assets/pymss`），
/// 而且分离启动时要按这个目录扫模型，没了会报另一种错。
fn prune_empty_dirs(from: Option<&Path>, stop: &Path) {
    let Some(p) = from else { return };
    let mut cur = p.to_path_buf();
    while cur.starts_with(stop) && cur.as_path() != stop {
        // 非空就删不掉，那再往上也一样非空，直接收工。
        if std::fs::remove_dir(&cur).is_err() {
            return;
        }
        match cur.parent() {
            Some(parent) => cur = parent.to_path_buf(),
            None => return,
        }
    }
}

/// 卸载一条已下载的附加资源。
///
/// 只删这条规格登记过的文件名（外加它半途留下的 `.part`），**不按目录整删**：
/// `dest` 是共用的 —— 十二条分离模型全落在 `assets/pymss`，按目录删等于把
/// 用户其它模型一起端了。
///
/// 别的规格也登记了同一个文件时跳过。今天的清单没有这种交叉，但清单在线上，
/// 改一版就可能有；共用权重被删掉，表现是「卸了 A，B 也用不了了」。
///
/// 文件本来就不在不算错：用户要的是「删干净」，那它已经是干净的。
///
/// `sep_busy` / `train_busy` 是「谁正在跑」。正用着的权重删掉，Windows 上是
/// 当场删不掉（os error 32），Linux 上是删得掉、任务跑到中途才炸 —— 两种都
/// 不如在这里拦下来。哪条资源归哪个任务管，按清单里的 `group` 判，不按 key
/// 猜：key 的命名规则将来会变，group 是清单明写的。
pub fn remove(root: &Path, key: &str, sep_busy: bool, train_busy: bool) -> Result<Value, String> {
    // 占住这条资源，不是全局一把锁：别的模型可以同时在下，只拦「同一条一边
    // 下一边删」。判完到删完之间如果允许再点下载，两边就会对着同一批文件一个
    // 写一个删。
    let guard = DownloadGuard::new(format!("extra:{key}"), Some(key.to_owned()), false)
        .map_err(|_| crate::i18n::t("s.extraRemoveBusy"))?;
    let (data, _) = catalog_for_extras(root, true);
    let specs = extras_from(&data);
    if let Some(spec) = specs.iter().find(|s| s.key == key) {
        guard
            .claim_paths(extra_write_paths(root, spec)?)
            .map_err(|_| crate::i18n::t("s.extraRemoveBusy"))?;
    }
    remove_with(root, key, &specs, sep_busy, train_busy)
}

/// 卸载的实际动作。清单从外面递进来，测试才能不碰网络也不碰全局 BUSY。
fn remove_with(
    root: &Path,
    key: &str,
    specs: &[ExtraSpec],
    sep_busy: bool,
    train_busy: bool,
) -> Result<Value, String> {
    let spec = specs
        .iter()
        .find(|s| s.key == key)
        .ok_or_else(|| crate::i18n::te("s.ae3f0d2168", &key))?;
    match spec.group.as_str() {
        "train" if train_busy => return Err(crate::i18n::t("s.extraRemoveTrainBusy")),
        "separate" if sep_busy => return Err(crate::i18n::t("s.extraRemoveSepBusy")),
        _ => {}
    }
    let dir =
        safe_dest(root, &spec.dest).ok_or_else(|| crate::i18n::te("s.341bc35cbf", &spec.dest))?;

    // 整条落地路径一致才算共用；同名文件落在不同目录是两份东西。
    let mut shared: HashSet<PathBuf> = HashSet::new();
    for other in specs.iter().filter(|s| s.key != spec.key) {
        let Ok(paths) = spec_file_paths(root, other) else {
            continue;
        };
        shared.extend(paths.iter().map(|p| file_identity(p)));
    }

    let mut removed = 0usize;
    let mut kept = 0usize;
    let mut freed = 0u64;
    for f in &spec.files {
        let path = dir.join(&f.name);
        // 半截下载谁也不想留，跟正主一起收走。
        let part = dir.join(format!("{}.part", f.name));
        if part.is_file() {
            let _ = std::fs::remove_file(&part);
        }
        if shared.contains(&file_identity(&path)) {
            kept += 1;
            continue;
        }
        if let Ok(m) = std::fs::metadata(&path) {
            if m.is_file() {
                let len = m.len();
                std::fs::remove_file(&path)
                    .map_err(|e| crate::i18n::t2("s.extraRemoveFailed", &f.name, &e))?;
                removed += 1;
                freed += len;
            }
        }
        prune_empty_dirs(path.parent(), &dir);
    }

    Ok(json!({
        "ok": true,
        "key": spec.key,
        "removed": removed,
        "kept_shared": kept,
        "freed_bytes": freed,
    }))
}

/// 下载一条附加资源。阻塞，调用方负责挪到后台线程。
///
/// 调用方在排队前登记 guard；不同 key 且落地文件无冲突时可以同时下载。
pub(crate) fn download(
    app: &AppHandle,
    root: &Path,
    key: &str,
    guard: DownloadGuard,
) -> Result<Value, String> {
    let r = download_inner(app, root, key, &guard)
        .map_err(|e| check_cancel(&guard.cancel).err().unwrap_or(e));
    if let Err(ref e) = r {
        let _ = crate::diagnostics::emit(
            &app,
            "extra-progress",
            json!({
                "key": key,
                "phase": if guard.cancel.load(Ordering::SeqCst) { "cancelled" } else { "error" },
                "message": e,
            }),
        );
    }
    r
}

fn download_inner(
    app: &AppHandle,
    root: &Path,
    key: &str,
    guard: &DownloadGuard,
) -> Result<Value, String> {
    let cancel = &guard.cancel;
    check_cancel(cancel)?;
    // 下载也允许内置清单：规格里已经带了 sha256 和 CNB URL，不依赖 index 在线。
    let (data, _) = catalog_for_extras(root, true);
    check_cancel(cancel)?;
    // 用户主动点下载时再硬拉一次线上，避免内置过旧；失败就用刚才那份。
    let data = catalog::fetch_remote_catalog(20).unwrap_or(data);
    check_cancel(cancel)?;
    let spec = extras_from(&data)
        .into_iter()
        .find(|s| s.key == key)
        .ok_or_else(|| crate::i18n::te("s.ae3f0d2168", &(key)))?;
    let dir =
        safe_dest(root, &spec.dest).ok_or_else(|| crate::i18n::te("s.341bc35cbf", &(spec.dest)))?;
    guard.claim_paths(extra_write_paths(root, &spec)?)?;
    std::fs::create_dir_all(&dir).map_err(|e| crate::i18n::te("s.ec982d9c98", &(e)))?;

    let total: u64 = spec.total_bytes();
    let mut before: u64 = 0;
    for f in &spec.files {
        check_cancel(cancel)?;
        let dest = dir.join(&f.name);
        if file_ok(&dest, f) {
            before += f.size_bytes;
            continue;
        }
        if let Some(parent) = dest.parent() {
            std::fs::create_dir_all(parent).map_err(|e| crate::i18n::te("s.ec982d9c98", &(e)))?;
        }
        let app2 = app.clone();
        let key2 = key.to_string();
        let label = f.name.clone();
        let base = before;
        let cb: download::ProgressFn = Arc::new(move |got, _len, stage| {
            let message = download::parse_retry_attempt(stage)
                .map(|n| crate::i18n::te("s.dlReconnect", &n))
                .unwrap_or_else(|| crate::i18n::te("s.407187444b", &(label)));
            let _ = app2.emit(
                "extra-progress",
                json!({
                    "key": key2,
                    "phase": "run",
                    "done": base + got,
                    "total": total.max(1),
                    "message": message,
                }),
            );
        });
        // 先落到临时名，校验通过再改名：中断留下的半截文件如果就叫最终名，
        // 下次开界面会被 file_ok 当成已装好（大小刚好撞上就更糟）。
        let tmp = dir.join(format!("{}.part", f.name));
        download::download_file(&f.urls, &tmp, &f.sha256, cancel.clone(), Some(cb))
            .map_err(|e| crate::i18n::t2("s.0df1f31a67", &f.name, &e))?;
        check_cancel(cancel)?;
        if dest.exists() {
            let _ = std::fs::remove_file(&dest);
        }
        std::fs::rename(&tmp, &dest).map_err(|e| crate::i18n::t2("s.538ff61331", &f.name, &e))?;
        before += f.size_bytes;
    }

    check_cancel(cancel)?;
    let _ = crate::diagnostics::emit(
        &app,
        "extra-progress",
        json!({ "key": key, "phase": "done", "done": total.max(1),
                "total": total.max(1), "message": &crate::i18n::t("s.4bbcf94739") }),
    );
    Ok(json!({ "ok": true, "dest": dir.to_string_lossy() }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_hostile_dest_cannot_escape_the_install() {
        // 清单是从网上拉的。放行绝对路径或 .. 等于把任意写文件的权限交出去。
        let root = Path::new("C:\\App");
        for bad in [
            "",
            "   ",
            "/etc/cron.d",
            "C:\\Windows\\System32",
            "../../Windows",
            "assets/../../evil",
            "\\\\server\\share",
        ] {
            assert!(safe_dest(root, bad).is_none(), "should reject {bad:?}");
        }
        assert_eq!(
            safe_dest(root, "assets/pymss"),
            Some(Path::new("C:\\App").join("assets").join("pymss"))
        );
        // 反斜杠写法也要能认，清单里两种都可能出现。
        assert_eq!(
            safe_dest(root, "assets\\pretrained_v2"),
            Some(Path::new("C:\\App").join("assets").join("pretrained_v2"))
        );
    }

    #[test]
    fn a_hostile_filename_cannot_escape_either() {
        for bad in ["", " ", "..", ".", "C:evil", "a/../b", "/abs", "a//b", "a/"] {
            assert!(safe_name(bad).is_none(), "should reject {bad:?}");
        }
        assert_eq!(safe_name(" model.ckpt "), Some("model.ckpt".into()));
    }

    #[test]
    fn nested_relative_paths_are_allowed() {
        // PyMSS 的模型必须按 catalog relpath 的子目录摆放，引擎才解析得到。
        assert_eq!(
            safe_name("vocal/vocal_extraction/x.ckpt"),
            Some("vocal/vocal_extraction/x.ckpt".into())
        );
        // 反斜杠写法归一成 /，与 dest 同规则。
        assert_eq!(
            safe_name("legacy_vr\\vr_hp2\\7_HP2-UVR.pth"),
            Some("legacy_vr/vr_hp2/7_HP2-UVR.pth".into())
        );
        let root = Path::new("C:\\App");
        let d = safe_dest(root, "assets/pymss").unwrap();
        assert_eq!(
            d.join("vocal/vocal_extraction/x.ckpt"),
            root.join("assets/pymss/vocal/vocal_extraction/x.ckpt")
        );
    }

    fn sha(c: char) -> String {
        std::iter::repeat(c).take(64).collect()
    }

    #[test]
    fn a_file_without_a_usable_hash_is_dropped_whole() {
        // 六百 MB 下错了没人看得出来，所以宁可不给下也不给一条没法校验的。
        let blob = json!({
            "dest": "assets/pymss",
            "files": [
                {"name": "a.ckpt", "sha256": sha('a'), "release_tag": "pymss"},
                {"name": "b.yaml", "release_tag": "pymss"}
            ]
        });
        assert!(parse_spec("pymss", &blob).is_none());
    }

    #[test]
    fn urls_default_to_the_release_attachment() {
        // 语言是进程级全局状态，cargo 默认多线程跑测试。不钉住的话，
        // 断言里两次取文案可能落在不同语言上（实测到过法语 vs 韩语）。
        let _g = crate::i18n::testing::pin("zh-CN");
        let blob = json!({
            "label": &crate::i18n::t("s.f6bccbff47"),
            "dest": "assets/pymss",
            "release_tag": "pymss",
            "files": [{"name": "a.ckpt", "sha256": sha('a'), "size_bytes": 10}]
        });
        let s = parse_spec("pymss", &blob).expect("spec");
        assert_eq!(s.total_bytes(), 10);
        assert_eq!(
            s.files[0].urls,
            vec![format!("{CNB_REPO}/-/releases/download/pymss/a.ckpt")]
        );
    }

    #[test]
    fn nested_names_use_the_flat_base_name_in_urls() {
        // 附件在 CNB 上是平铺的（上传时就是按 base name 传的），目录只决定本地摆哪。
        let blob = json!({
            "dest": "assets/pymss",
            "release_tag": "pymss",
            "files": [{"name": "legacy_vr/vr_hp2/7_HP2-UVR.pth", "sha256": sha('a')}]
        });
        let s = parse_spec("pymss", &blob).expect("spec");
        assert_eq!(s.files[0].base_name(), "7_HP2-UVR.pth");
        assert_eq!(
            s.files[0].urls,
            vec![format!(
                "{CNB_REPO}/-/releases/download/pymss/7_HP2-UVR.pth"
            )]
        );
    }

    #[test]
    fn lfs_channel_addresses_by_hash() {
        let blob = json!({
            "dest": "assets/pymss",
            "files": [{"name": "a.ckpt", "sha256": sha('b'), "channel": "lfs"}]
        });
        let s = parse_spec("pymss", &blob).expect("spec");
        assert!(s.files[0].urls[0].contains("/-/lfs/"));
    }

    #[test]
    fn release_channel_without_a_tag_is_rejected() {
        // 没 tag 拼不出地址；退一个默认值只会让用户下到别的东西。
        let blob = json!({
            "dest": "assets/pymss",
            "files": [{"name": "a.ckpt", "sha256": sha('c')}]
        });
        assert!(parse_spec("pymss", &blob).is_none());
    }

    #[test]
    fn non_https_urls_are_ignored() {
        let blob = json!({
            "dest": "assets/pymss",
            "release_tag": "pymss",
            "files": [{"name": "a.ckpt", "sha256": sha('d'),
                       "urls": ["http://evil.example/a.ckpt"]}]
        });
        let s = parse_spec("pymss", &blob).expect("spec");
        assert_eq!(s.files[0].urls.len(), 1);
        assert!(s.files[0].urls[0].starts_with("https://cnb.cool/"));
    }

    #[test]
    fn a_catalog_without_extras_yields_nothing() {
        assert!(extras_from(&json!({})).is_empty());
        assert!(extras_from(&json!({"extras": []})).is_empty());
    }

    /// 造一个装着两条资源的假安装目录：`a` 有嵌套子目录，`b` 平铺。
    fn fixture(tag: &str) -> (PathBuf, Value) {
        let root = crate::testutil::scratch(tag);
        let _ = std::fs::remove_dir_all(&root);
        let dir = root.join("assets").join("pymss");
        std::fs::create_dir_all(dir.join("vocal").join("v1")).unwrap();
        std::fs::write(dir.join("vocal/v1/a.ckpt"), b"aaaa").unwrap();
        std::fs::write(dir.join("b.ckpt"), b"bbbbbb").unwrap();
        let catalog = json!({"extras": {
            "pymss-a": {
                "dest": "assets/pymss", "release_tag": "pymss", "group": "separate",
                "files": [{"name": "vocal/v1/a.ckpt", "sha256": sha('a'), "size_bytes": 4}]
            },
            "pymss-b": {
                "dest": "assets/pymss", "release_tag": "pymss", "group": "separate",
                "files": [{"name": "b.ckpt", "sha256": sha('b'), "size_bytes": 6}]
            }
        }});
        (root, catalog)
    }

    #[test]
    fn removing_one_resource_leaves_the_others_alone() {
        // dest 是十几条资源共用的。按目录整删等于把用户其它模型一起端了。
        let (root, cat) = fixture("neighbors");
        let specs = extras_from(&cat);
        let a = specs.iter().find(|s| s.key == "pymss-a").unwrap();
        let dir = safe_dest(&root, &a.dest).unwrap();

        let out = remove_with(&root, "pymss-a", &specs, false, false).expect("remove");
        assert_eq!(out["removed"], json!(1));
        assert_eq!(out["freed_bytes"], json!(4));
        assert!(!dir.join("vocal/v1/a.ckpt").exists());
        // 邻居和它的落地目录都要原样留着。
        assert!(dir.join("b.ckpt").is_file());
        assert!(dir.is_dir());
        // 空下来的子目录顺手收掉，但止步于 dest。
        assert!(!dir.join("vocal").exists());

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn a_file_another_resource_also_claims_is_kept() {
        // 共用权重删掉，表现是「卸了 A，B 也用不了了」—— 最难查的那种。
        let (root, _) = fixture("shared");
        let cat = json!({"extras": {
            "pymss-a": {
                "dest": "assets/pymss", "release_tag": "pymss", "group": "separate",
                "files": [{"name": "b.ckpt", "sha256": sha('b'), "size_bytes": 6}]
            },
            "pymss-b": {
                "dest": "assets/pymss", "release_tag": "pymss", "group": "separate",
                "files": [{"name": "b.ckpt", "sha256": sha('b'), "size_bytes": 6}]
            }
        }});
        let specs = extras_from(&cat);
        let dir = root.join("assets").join("pymss");

        let out = remove_with(&root, "pymss-a", &specs, false, false).expect("remove");
        assert_eq!(out["removed"], json!(0));
        assert_eq!(out["kept_shared"], json!(1));
        assert!(dir.join("b.ckpt").is_file());

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn a_half_downloaded_part_file_goes_too() {
        let (root, cat) = fixture("partfile");
        let specs = extras_from(&cat);
        let dir = root.join("assets").join("pymss");
        std::fs::write(dir.join("b.ckpt.part"), b"half").unwrap();

        remove_with(&root, "pymss-b", &specs, false, false).expect("remove");
        assert!(!dir.join("b.ckpt").exists());
        assert!(!dir.join("b.ckpt.part").exists());

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn removing_something_already_gone_is_not_an_error() {
        // 用户要的是「删干净」。文件本来就不在，那它已经是干净的。
        let (root, cat) = fixture("idempotent");
        let specs = extras_from(&cat);
        remove_with(&root, "pymss-b", &specs, false, false).expect("first");
        let out = remove_with(&root, "pymss-b", &specs, false, false).expect("second");
        assert_eq!(out["removed"], json!(0));
        assert_eq!(out["freed_bytes"], json!(0));

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn a_running_job_blocks_only_its_own_kind() {
        // 分离在跑不该拦住卸载训练底模，反过来也一样。
        let _g = crate::i18n::testing::pin("zh-CN");
        let (root, _) = fixture("busy");
        let cat = json!({"extras": {
            "pymss-b": {
                "dest": "assets/pymss", "release_tag": "pymss", "group": "separate",
                "files": [{"name": "b.ckpt", "sha256": sha('b'), "size_bytes": 6}]
            },
            "pretrained-40k": {
                "dest": "assets/pretrained_v2", "release_tag": "pretrained", "group": "train",
                "files": [{"name": "G40k.pth", "sha256": sha('c'), "size_bytes": 3}]
            }
        }});
        let specs = extras_from(&cat);

        assert!(remove_with(&root, "pymss-b", &specs, true, false).is_err());
        assert!(remove_with(&root, "pretrained-40k", &specs, false, true).is_err());
        // 交叉方向要放行。
        assert!(remove_with(&root, "pymss-b", &specs, false, true).is_ok());
        assert!(remove_with(&root, "pretrained-40k", &specs, true, false).is_ok());

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn an_unknown_key_is_rejected() {
        let _g = crate::i18n::testing::pin("zh-CN");
        let (root, cat) = fixture("unknown");
        let specs = extras_from(&cat);
        assert!(remove_with(&root, "pymss-nope", &specs, false, false).is_err());
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn size_mismatch_means_not_installed() {
        // 半截下载的文件存在但没用；只判存在会让分离在加载模型时才炸。
        let base = crate::testutil::scratch("extra-fileok");
        let _ = std::fs::remove_dir_all(&base);
        std::fs::create_dir_all(&base).unwrap();
        let p = base.join("a.ckpt");
        std::fs::write(&p, b"1234").unwrap();
        let f = ExtraFile {
            name: "a.ckpt".into(),
            sha256: sha('a'),
            size_bytes: 999,
            urls: vec![],
        };
        assert!(!file_ok(&p, &f));
        let f2 = ExtraFile { size_bytes: 4, ..f };
        assert!(file_ok(&p, &f2));
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn different_keys_can_be_occupied_at_once() {
        // 广场一次点好几条分离模型，全局一把锁只会让第二条报「已有下载」。
        let a = format!("occupy-a-{}", std::process::id());
        let b = format!("occupy-b-{}", std::process::id());
        let ga = begin_download(&a).unwrap();
        let gb = begin_download(&b).unwrap();
        let keys = occupied_keys();
        assert!(keys.contains(&a) && keys.contains(&b));
        assert!(begin_download(&a).is_err(), "同一条不能叠两次");
        cancel(Some(&a));
        assert!(ga.cancel.load(Ordering::SeqCst));
        assert!(!gb.cancel.load(Ordering::SeqCst));
        drop(ga);
        drop(gb);
        let keys = occupied_keys();
        assert!(!keys.contains(&a) && !keys.contains(&b));
        let next = begin_download(&a).unwrap();
        assert!(!next.cancel.load(Ordering::SeqCst), "重试使用新的取消标志");
    }

    fn reserve(r: &mut Reservations, id: &str, key: Option<&str>) -> Arc<AtomicBool> {
        let flag = Arc::new(AtomicBool::new(false));
        r.occupy(
            id,
            Reservation {
                extra_key: key.map(str::to_owned),
                cancel: Some(flag.clone()),
                files: HashSet::new(),
            },
        )
        .unwrap();
        flag
    }

    #[test]
    fn cancelling_all_extras_leaves_core_alone() {
        let mut r = Reservations::default();
        let a = reserve(&mut r, "extra:a", Some("a"));
        let b = reserve(&mut r, "extra:b", Some("b"));
        let core = reserve(&mut r, "core", None);
        r.cancel(Some("missing"));
        assert!(!a.load(Ordering::SeqCst) && !b.load(Ordering::SeqCst));
        r.cancel(None);
        assert!(a.load(Ordering::SeqCst) && b.load(Ordering::SeqCst));
        assert!(!core.load(Ordering::SeqCst));
    }

    fn spec_at(key: &str, dest: &str, name: &str) -> ExtraSpec {
        parse_spec(
            key,
            &json!({
                "dest": dest, "release_tag": "test",
                "files": [{"name": name, "sha256": sha('a')}],
            }),
        )
        .unwrap()
    }

    #[test]
    fn shared_final_paths_reject_a_different_key_until_released() {
        let _lang = crate::i18n::testing::pin("zh-CN");
        let root = Path::new("install");
        let a = spec_at("a", "assets/pymss", "vocal/model.ckpt");
        let b = spec_at("b", "assets/pymss/vocal", "model.ckpt");
        assert_eq!(
            spec_file_paths(root, &a).unwrap(),
            spec_file_paths(root, &b).unwrap()
        );
        let mut r = Reservations::default();
        reserve(&mut r, "a", Some("a"));
        reserve(&mut r, "b", Some("b"));
        r.claim("a", extra_write_paths(root, &a).unwrap()).unwrap();
        assert_eq!(
            r.claim("b", extra_write_paths(root, &b).unwrap()),
            Err(crate::i18n::t("s.42b898eb36"))
        );
        assert!(r.tasks["b"].files.is_empty(), "拒绝时不留部分占用");
        r.tasks.remove("a");
        assert!(r.claim("b", extra_write_paths(root, &b).unwrap()).is_ok());
    }

    #[test]
    fn equal_basenames_in_different_directories_can_download_together() {
        let mut r = Reservations::default();
        for key in ["a", "b"] {
            reserve(&mut r, key, Some(key));
            let spec = spec_at(key, &format!("assets/{key}"), "model.ckpt");
            r.claim(key, extra_write_paths(Path::new("install"), &spec).unwrap())
                .unwrap();
        }
    }

    #[test]
    fn download_temporary_files_are_reserved_too() {
        let root = Path::new("install");
        for suffix in [".part", ".part.part", ".part.part.src"] {
            let mut r = Reservations::default();
            reserve(&mut r, "a", Some("a"));
            reserve(&mut r, "b", Some("b"));
            r.claim(
                "a",
                extra_write_paths(root, &spec_at("a", "assets", "model.ckpt")).unwrap(),
            )
            .unwrap();
            let b = spec_at("b", "assets", &format!("model.ckpt{suffix}"));
            assert!(r.claim("b", extra_write_paths(root, &b).unwrap()).is_err());
        }
    }

    #[test]
    fn engine_core_only_blocks_extras_with_overlapping_paths_in_either_order() {
        let root = Path::new("install");
        for core_first in [true, false] {
            let mut r = Reservations::default();
            reserve(&mut r, "core", None);
            reserve(&mut r, "extra", Some("extra"));
            let core = crate::engine_assets::engine_core_write_paths(root);
            let extra =
                extra_write_paths(root, &spec_at("extra", "assets/rmvpe", "rmvpe.pt")).unwrap();
            let (first, first_paths, second, second_paths) = if core_first {
                ("core", core, "extra", extra)
            } else {
                ("extra", extra, "core", core)
            };
            r.claim(first, first_paths).unwrap();
            assert!(r.claim(second, second_paths).is_err());
        }
        let mut r = Reservations::default();
        reserve(&mut r, "core", None);
        reserve(&mut r, "extra", Some("extra"));
        r.claim("core", crate::engine_assets::engine_core_write_paths(root))
            .unwrap();
        r.claim(
            "extra",
            extra_write_paths(root, &spec_at("extra", "assets/pymss", "model.ckpt")).unwrap(),
        )
        .unwrap();
    }

    #[cfg(windows)]
    #[test]
    fn windows_case_aliases_share_the_same_file_identity() {
        assert_eq!(
            file_identity(Path::new("install/Assets/RMVPE/rmvpe.pt")),
            file_identity(Path::new("install/assets/rmvpe/RMVPE.PT"))
        );
    }
}
