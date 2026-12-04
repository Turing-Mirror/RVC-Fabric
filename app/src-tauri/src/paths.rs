//! Resolve product root (dev repo or install dir next to the exe).

use std::fs;
use std::path::{Path, PathBuf};

const MANAGED_RUNTIME_VARIANTS: [&str; 3] = ["nvidia", "nvidia50", "amd"];

/// Walk from `start` upward looking for a product root marker.
fn looks_like_root(p: &Path) -> bool {
    let has_worker = p.join("tools").join("realtime_worker.py").is_file();
    let has_runtime = p.join("Runtime").join("pythonw.exe").is_file()
        || p.join("Runtime").join("python.exe").is_file()
        || p.join("runtime").join("pythonw.exe").is_file();
    let has_user = p.join("User_Data").is_dir() || p.join("UserData").is_dir();
    // Prefer trees that have the worker script; Runtime optional in pure-UI dev.
    has_worker && (has_runtime || has_user || p.join("gui_v1.py").is_file())
}

/// Product root: install dir (exe parent) or repo root (dev).
pub fn product_root() -> PathBuf {
    // 1) Env override (dev / packaging tests)
    if let Ok(v) = std::env::var("TM_VOICE_ROOT") {
        let p = PathBuf::from(v);
        if looks_like_root(&p) {
            return p;
        }
    }

    // 2) Walk up from current_exe (release: exe at root; dev: target/debug)
    if let Ok(exe) = std::env::current_exe() {
        let mut cur = exe.parent().map(|p| p.to_path_buf());
        for _ in 0..8 {
            if let Some(ref p) = cur {
                if looks_like_root(p) {
                    return p.clone();
                }
                // cargo run: .../app/src-tauri/target/debug → climb to repo
                if p.join("src-tauri").is_dir() {
                    if let Some(parent) = p.parent() {
                        if looks_like_root(parent) {
                            return parent.to_path_buf();
                        }
                    }
                }
            }
            cur = cur.and_then(|p| p.parent().map(|x| x.to_path_buf()));
        }
    }

    // 3) CWD
    if let Ok(cwd) = std::env::current_dir() {
        if looks_like_root(&cwd) {
            return cwd;
        }
        // app/ working directory while running vite/tauri from app/
        if let Some(parent) = cwd.parent() {
            if looks_like_root(parent) {
                return parent.to_path_buf();
            }
        }
        // app/src-tauri
        if cwd.ends_with("src-tauri") {
            if let Some(repo) = cwd.parent().and_then(|p| p.parent()) {
                if looks_like_root(repo) {
                    return repo.to_path_buf();
                }
            }
        }
    }

    // Last resort: cwd (may fail later with clear errors)
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

pub fn user_data(root: &Path) -> PathBuf {
    if root.join("User_Data").is_dir() || !root.join("UserData").is_dir() {
        root.join("User_Data")
    } else {
        root.join("UserData")
    }
}

pub fn control_dir(root: &Path) -> PathBuf {
    user_data(root).join("runtime_control")
}

pub fn logs_dir(root: &Path) -> PathBuf {
    user_data(root).join("logs")
}

/// Normalize the stable runtime ids shared by the release catalog and the UI.
pub fn normalize_runtime_variant(value: &str) -> Option<&'static str> {
    match value.trim().to_ascii_lowercase().as_str() {
        "nvidia" => Some("nvidia"),
        "nvidia50" => Some("nvidia50"),
        "amd" => Some("amd"),
        _ => None,
    }
}

/// Installed runtime trees live beside each other under User_Data. The short
/// variant name is intentional: it is also the value stored in app_config.
pub fn runtimes_dir(root: &Path) -> PathBuf {
    user_data(root).join("runtimes")
}

pub fn runtime_variant_dir(root: &Path, variant: &str) -> PathBuf {
    let id = normalize_runtime_variant(variant).unwrap_or("nvidia");
    runtimes_dir(root).join(id)
}

pub fn runtime_meta_path(root: &Path, variant: &str) -> PathBuf {
    runtime_variant_dir(root, variant).join("runtime.json")
}

/// The active variant is kept in the existing app_config instead of a second
/// state file. Read the raw file here so paths.rs does not depend on config.rs.
pub fn active_runtime_variant(root: &Path) -> Option<String> {
    let text = fs::read_to_string(app_config_path(root)).ok()?;
    let value: serde_json::Value = serde_json::from_str(&text).ok()?;
    value
        .get("runtime_variant")
        .and_then(|v| v.as_str())
        .and_then(normalize_runtime_variant)
        .map(str::to_string)
}

/// The pre-1.6 layout. This function is deliberately retained as the upgrade
/// source for future versions; it is never used as a second installed runtime.
pub fn legacy_runtime_dir(root: &Path) -> Option<PathBuf> {
    ["Runtime", "runtime"]
        .iter()
        .map(|name| root.join(name))
        .find(|path| path.is_dir())
}

pub fn runtime_tree_ready(runtime: &Path) -> bool {
    let Some(py) = ["python.exe", "pythonw.exe"]
        .iter()
        .map(|name| runtime.join(name))
        .find(|path| path.is_file())
    else {
        return false;
    };
    py.parent()
        .map(|p| {
            p.join("Lib")
                .join("site-packages")
                .join("torch")
                .join("__init__.py")
        })
        .map(|p| p.is_file())
        .unwrap_or(false)
}

pub fn runtime_variant_ready(root: &Path, variant: &str) -> bool {
    runtime_tree_ready(&runtime_variant_dir(root, variant))
}

/// Managed trees that are complete but have not yet been selected. This also
/// lets a later build recover if the process stopped after moving a tree and
/// before it could write the active setting.
pub fn managed_runtime_variants(root: &Path) -> Vec<String> {
    MANAGED_RUNTIME_VARIANTS
        .iter()
        .filter(|id| runtime_variant_ready(root, id))
        .map(|id| (*id).to_string())
        .collect()
}

/// True when an installed pre-1.6 tree needs the one-time move into User_Data.
/// Development checkouts and bare test fixtures must continue using Runtime.
pub fn runtime_migration_required(root: &Path) -> bool {
    if root.join(".git").exists() {
        return false;
    }
    if !package_meta_path(root).is_file() && !app_config_path(root).is_file() {
        return false;
    }

    if legacy_runtime_dir(root).is_some() {
        return active_runtime_variant(root)
            .map(|id| !runtime_variant_ready(root, &id))
            .unwrap_or(true);
    }

    active_runtime_variant(root).is_none() && !managed_runtime_variants(root).is_empty()
}

pub fn runtime_dir(root: &Path) -> PathBuf {
    if let Some(active) = active_runtime_variant(root) {
        let managed = runtime_variant_dir(root, &active);
        if managed.is_dir() {
            return managed;
        }
    }
    legacy_runtime_dir(root).unwrap_or_else(|| root.join("Runtime"))
}

/// Prefer pythonw (no console). Fall back to python.exe only if needed.
pub fn runtime_pythonw(root: &Path) -> Option<PathBuf> {
    let rt = runtime_dir(root);
    for name in ["pythonw.exe", "python.exe"] {
        let p = rt.join(name);
        if p.is_file() {
            return Some(p);
        }
    }
    None
}

pub fn runtime_python(root: &Path) -> Option<PathBuf> {
    let rt = runtime_dir(root);
    for name in ["python.exe", "pythonw.exe"] {
        let p = rt.join(name);
        if p.is_file() {
            return Some(p);
        }
    }
    None
}

/// True when Runtime looks usable (python + torch present), same spirit as
/// launcher.runtime_provision.runtime_ready.
pub fn runtime_ready(root: &Path) -> bool {
    if runtime_migration_required(root) {
        return false;
    }
    runtime_tree_ready(&runtime_dir(root))
}

pub fn worker_script(root: &Path) -> PathBuf {
    root.join("tools").join("realtime_worker.py")
}

/// 纯 DSP 变声：不 import torch，启动只要几秒。
pub fn dsp_worker_script(root: &Path) -> PathBuf {
    root.join("tools").join("dsp_worker.py")
}

pub fn package_meta_path(root: &Path) -> PathBuf {
    root.join("package_meta.json")
}

/// During `tauri dev`, the staged product tree lives under
/// `app/src-tauri/target/{debug,release}`. Keep its package metadata lookup
/// connected to the source checkout when the staged tree has no copy yet.
/// Installed products always use the metadata beside the executable.
pub fn development_package_meta_path(root: &Path) -> Option<PathBuf> {
    let target = root.parent()?;
    if target.file_name()?.to_str()? != "target" {
        return None;
    }
    let src_tauri = target.parent()?;
    if src_tauri.file_name()?.to_str()? != "src-tauri" || !src_tauri.join("Cargo.toml").is_file() {
        return None;
    }
    let app = src_tauri.parent()?;
    let repo = app.parent()?;
    if !repo.join(".git").exists() {
        return None;
    }
    let path = repo.join("package_meta.json");
    path.is_file().then_some(path)
}

pub fn models_dir(root: &Path) -> PathBuf {
    user_data(root).join("models")
}

pub fn engine_weights(root: &Path) -> PathBuf {
    root.join("assets").join("weights")
}

pub fn ch_banner_dir(root: &Path) -> PathBuf {
    user_data(root).join("ch-banner")
}

pub fn app_config_path(root: &Path) -> PathBuf {
    user_data(root).join("app_config.json")
}

/// Engine-facing config the worker reads. Must never contain absolute paths
/// from a build machine — see config::sanitize_inuse.
pub fn inuse_config_path(root: &Path) -> PathBuf {
    root.join("configs").join("inuse").join("config.json")
}

pub fn update_cache(root: &Path) -> PathBuf {
    user_data(root).join("update_cache")
}

/// 安装根下的 TEMP：上游 RVC WebUI 把 `os.environ["TEMP"]` 指到这里，
/// 分离/转码中间文件会堆在里面；不清理就会一直涨。
pub fn temp_dir(root: &Path) -> PathBuf {
    root.join("TEMP")
}

pub fn ensure_user_dirs(root: &Path) -> std::io::Result<()> {
    fs_create_all(&user_data(root))?;
    fs_create_all(&models_dir(root))?;
    fs_create_all(&ch_banner_dir(root))?;
    fs_create_all(&update_cache(root))?;
    fs_create_all(&control_dir(root))?;
    fs_create_all(&logs_dir(root))?;
    fs_create_all(&temp_dir(root))?;
    Ok(())
}

/// 清理结果，方便日志核对「有没有真的清」。
#[derive(Debug, Default, Clone)]
pub struct CleanStats {
    pub removed_files: u64,
    pub removed_dirs: u64,
    pub failed: u64,
    pub freed_bytes: u64,
}

impl CleanStats {
    fn merge(&mut self, o: CleanStats) {
        self.removed_files += o.removed_files;
        self.removed_dirs += o.removed_dirs;
        self.failed += o.failed;
        self.freed_bytes += o.freed_bytes;
    }
}

/// 一小时内有写入的半截下载不算垃圾。
///
/// 活跃下载的 `.part` 每秒都在落盘，mtime 一直是新的；被放弃的半截则永远
/// 停在最后一次写入。diag 26.8.22/1：用户重启了一次应用，启动清理把下到
/// 322 MB 的 Runtime 半截当垃圾删了 —— 那一晚进度条反复归零，六 GB 的包下了
/// 十四个小时。阈值取一小时：真在下的文件不可能一小时没有新字节。
const ACTIVE_DOWNLOAD_WINDOW_SECS: u64 = 60 * 60;

fn recently_modified(p: &Path) -> bool {
    let Ok(m) = std::fs::metadata(p) else {
        return false;
    };
    let Ok(modified) = m.modified() else {
        return false;
    };
    match modified.elapsed() {
        Ok(age) => age.as_secs() < ACTIVE_DOWNLOAD_WINDOW_SECS,
        // 时钟回拨等算不出年龄的情况：宁可当成活跃的，不删。
        Err(_) => true,
    }
}

/// 清临时垃圾。启动、退出、分离/训练结束都应调。
///
/// - `TEMP/`：引擎/UVR 中间产物。先整目录删，失败再逐文件删（锁占用时常见）。
/// - `User_Data/update_cache`：半截下载、OTA 暂存、一次性请求 json。
///   正在下的大文件不在此列 —— 删了它就是让用户从头再下一遍。
/// - 绝不碰 Runtime / models / app_config / 已装音色。
pub fn clean_temps(root: &Path) -> CleanStats {
    clean_temps_impl(root, false)
}

fn clean_temps_impl(root: &Path, clear_downloads: bool) -> CleanStats {
    let mut stats = CleanStats::default();

    let temp = temp_dir(root);
    stats.merge(wipe_dir_contents(&temp, /*recreate*/ true));

    let cache = update_cache(root);
    let runtime_cache = cache.join("runtime");
    let installing = crate::provision::is_busy();
    stats.merge(remove_matching_files(&cache, |name, path| {
        // Keep verified archives until that specific install succeeds, even
        // when another runtime is already installed.
        if path.starts_with(&runtime_cache) {
            return clear_downloads && !installing && !recently_modified(path);
        }
        let lower = name.to_ascii_lowercase();
        if lower.ends_with(".part.src") {
            return !recently_modified(path) && !path.with_extension("").exists();
        }
        if lower.ends_with(".part") && path.with_extension("part.src").is_file() && !clear_downloads
        {
            return false;
        }
        (lower.ends_with(".part")
            || lower.ends_with(".tmp")
            || lower.ends_with(".download")
            || lower.ends_with(".reformatted.wav")
            || lower.ends_with(".crdownload"))
            && !recently_modified(path)
    }));
    for sub in [
        "gui_stage",
        "frontend_stage",
        "runtime_install",
        "runtime_extract",
    ] {
        if installing && sub.starts_with("runtime_") {
            continue;
        }
        let p = cache.join(sub);
        if p.is_dir() {
            stats.merge(wipe_dir_contents(&p, /*recreate*/ false));
            match std::fs::remove_dir_all(&p) {
                Ok(()) => stats.removed_dirs += 1,
                Err(_) => {
                    // 非空或占用：上面已尽量清空内容
                }
            }
        }
    }
    // 一次性工具请求
    for name in [
        "separate_request.json",
        "train_request.json",
        "tts_request.json",
        "tts_sapi.wav",
        "tts_out.wav",
        "sts_request.json",
        "record_request.json",
        "record_stop",
    ] {
        let p = cache.join(name);
        if p.is_file() {
            let sz = p.metadata().map(|m| m.len()).unwrap_or(0);
            match std::fs::remove_file(&p) {
                Ok(()) => {
                    stats.removed_files += 1;
                    stats.freed_bytes += sz;
                }
                Err(_) => stats.failed += 1,
            }
        }
    }

    // 系统 TEMP 里可能残留我们以前没改 TEMP 环境时留下的文件
    stats.merge(clean_system_temp_leftovers());

    stats
}

/// 记录一次清理结果（启动/退出日志里能看见有没有真清）。
pub fn log_clean_stats(phase: &str, root: &Path, stats: &CleanStats) {
    crate::logging::shell_log!(
        "临时清理（{phase}）root={}：删文件 {} 个、目录 {} 个，失败 {}，约 {:.1} MB",
        root.display(),
        stats.removed_files,
        stats.removed_dirs,
        stats.failed,
        stats.freed_bytes as f64 / (1024.0 * 1024.0),
    );
}

/// 清空目录内容。`recreate=true` 时保证目录存在（TEMP 用）。
fn wipe_dir_contents(dir: &Path, recreate: bool) -> CleanStats {
    let mut stats = CleanStats::default();
    if dir.is_dir() {
        // 先尝试整棵拔掉（最快，和官方 WebUI 一样）。
        match std::fs::remove_dir_all(dir) {
            Ok(()) => {
                // 整目录算作一次目录删除；具体文件数不必精确。
                stats.removed_dirs += 1;
            }
            Err(_) => {
                // 有文件被占用：逐个删，删不掉的留下记 failed。
                stats.merge(remove_tree_best_effort(dir));
            }
        }
    }
    if recreate {
        let _ = std::fs::create_dir_all(dir);
    }
    stats
}

/// 逐文件/子目录删除，锁住的跳过。
fn remove_tree_best_effort(dir: &Path) -> CleanStats {
    let mut stats = CleanStats::default();
    let Ok(rd) = std::fs::read_dir(dir) else {
        stats.failed += 1;
        return stats;
    };
    for e in rd.flatten() {
        let p = e.path();
        if p.is_dir() {
            stats.merge(remove_tree_best_effort(&p));
            match std::fs::remove_dir(&p) {
                Ok(()) => stats.removed_dirs += 1,
                Err(_) => {
                    // 非空：子项可能删失败
                    if std::fs::remove_dir_all(&p).is_ok() {
                        stats.removed_dirs += 1;
                    } else {
                        stats.failed += 1;
                    }
                }
            }
        } else {
            let sz = p.metadata().map(|m| m.len()).unwrap_or(0);
            match std::fs::remove_file(&p) {
                Ok(()) => {
                    stats.removed_files += 1;
                    stats.freed_bytes += sz;
                }
                Err(_) => stats.failed += 1,
            }
        }
    }
    stats
}

fn remove_matching_files(dir: &Path, pred: impl Fn(&str, &Path) -> bool + Copy) -> CleanStats {
    let mut stats = CleanStats::default();
    let Ok(rd) = std::fs::read_dir(dir) else {
        return stats;
    };
    for e in rd.flatten() {
        let p = e.path();
        if p.is_dir() {
            stats.merge(remove_matching_files(&p, pred));
            continue;
        }
        let Some(name) = p.file_name().and_then(|s| s.to_str()) else {
            continue;
        };
        if pred(name, &p) {
            let sz = p.metadata().map(|m| m.len()).unwrap_or(0);
            match std::fs::remove_file(&p) {
                Ok(()) => {
                    stats.removed_files += 1;
                    stats.freed_bytes += sz;
                }
                Err(_) => stats.failed += 1,
            }
        }
    }
    stats
}

/// 这个名字是不是**本产品自己**留下的残留。
///
/// 判据抽出来是为了能测，而且这是个删文件的判据 —— 它必须能被断言，不能靠读。
///
/// 收窄过一次（26.8.27）。这几个仓的壳是同源的，这张表也就跟着抄来抄去：
/// 三个产品的清理器扫的都是 `rvcf-` 前缀。结果是各自都删不到自己的东西，
/// 而只要用户同时装了 RVC Fabric，谁先启动谁就去清它的残留。
///
/// 现在只认自己的名字。`.tmp` / `.part` 那条也要求带产品特征串，不再用
/// 三个字母的短词去 contains —— 系统 TEMP 是所有软件共用的，短词会误伤。
fn is_our_leftover(name: &str) -> bool {
    let lower = name.to_ascii_lowercase();
    lower.starts_with("rvcf-")
        || lower.starts_with("rvc-fabric")
        || lower.ends_with(".reformatted.wav")
        || ((lower.contains("rvc-fabric") || lower.contains("rvcf"))
            && (lower.ends_with(".tmp") || lower.ends_with(".part")))
}

/// 系统 TEMP 里带我们特征的残留（改 TEMP 环境之前写进去的）。
fn clean_system_temp_leftovers() -> CleanStats {
    let mut stats = CleanStats::default();
    let sys = std::env::temp_dir();
    let Ok(rd) = std::fs::read_dir(&sys) else {
        return stats;
    };
    for e in rd.flatten() {
        let p = e.path();
        let Some(name) = p.file_name().and_then(|s| s.to_str()) else {
            continue;
        };
        if !is_our_leftover(name) {
            continue;
        }
        if p.is_dir() {
            match std::fs::remove_dir_all(&p) {
                Ok(()) => stats.removed_dirs += 1,
                Err(_) => stats.failed += 1,
            }
        } else {
            let sz = p.metadata().map(|m| m.len()).unwrap_or(0);
            match std::fs::remove_file(&p) {
                Ok(()) => {
                    stats.removed_files += 1;
                    stats.freed_bytes += sz;
                }
                Err(_) => stats.failed += 1,
            }
        }
    }
    stats
}

/// User-triggered cache wipe from the More page.
///
/// Deletes **regenerable** junk only: conversion TEMP, leftover downloads,
/// log files, and old diagnostic zips. Never touches Runtime, User_Data/models,
/// app_config, wallpaper, or installed voices.
pub fn clear_user_cache(root: &Path) -> CleanStats {
    let mut stats = clean_temps_impl(root, true);
    stats.merge(clear_log_files(&logs_dir(root)));
    let diag = user_data(root).join("diagnostics");
    stats.merge(remove_matching_files(&diag, |name, _| {
        let lower = name.to_ascii_lowercase();
        lower.ends_with(".zip") || lower.ends_with(".tmp")
    }));
    // Recreate the log tree so the next write does not fail.
    let _ = fs_create_all(&logs_dir(root));
    stats
}

/// 存储页上可以按类别勾选清理的几类。每类只删可再生、或用户已明确不要的东西；
/// 训练实验的中间产物另走 `train::cleanup_apply`，逐个实验勾选。
pub const STORAGE_CLEAN_KINDS: [&str; 5] =
    ["temp", "app_logs", "diagnostics", "perf_reports", "trash"];

/// 每一类对应的目录。大小按目录算，清理后重新量一遍得出释放了多少。
fn storage_clean_dirs(root: &Path, kind: &str) -> Vec<PathBuf> {
    match kind {
        "temp" => vec![temp_dir(root), update_cache(root)],
        "app_logs" => vec![logs_dir(root)],
        "diagnostics" => vec![user_data(root).join("diagnostics")],
        "perf_reports" => vec![user_data(root).join("perf_reports")],
        "trash" => vec![crate::voices::trash_dir(root)],
        _ => vec![],
    }
}

/// 按存储页勾选的类别清理。先核对全部类别，有一个认不出就一个都不删。
///
/// - temp：与启动时的清理同一套规则，正在下载的半截与待解压的 Runtime 不动。
/// - app_logs：只删 .log，目录留着，下一次写日志不会失败。
/// - diagnostics：只删已生成的诊断包（.zip）与半截文件。
/// - perf_reports：性能报告整批删掉。
/// - trash：清空音色回收站，已删的音色从此不能恢复。
pub fn storage_clean(root: &Path, kinds: &[String]) -> Result<CleanStats, String> {
    if let Some(bad) = kinds
        .iter()
        .find(|k| !STORAGE_CLEAN_KINDS.contains(&k.as_str()))
    {
        return Err(format!("unknown storage kind: {bad}"));
    }
    let dirs: Vec<PathBuf> = kinds
        .iter()
        .flat_map(|k| storage_clean_dirs(root, k))
        .collect();
    let before: u64 = dirs.iter().map(|d| dir_size_best_effort(d)).sum();
    let mut stats = CleanStats::default();
    for k in kinds {
        match k.as_str() {
            "temp" => stats.merge(clean_temps_impl(root, true)),
            "app_logs" => {
                stats.merge(clear_log_files(&logs_dir(root)));
                let _ = fs_create_all(&logs_dir(root));
            }
            "diagnostics" => stats.merge(remove_matching_files(
                &user_data(root).join("diagnostics"),
                |name, _| {
                    let lower = name.to_ascii_lowercase();
                    lower.ends_with(".zip") || lower.ends_with(".tmp")
                },
            )),
            "perf_reports" => stats.merge(wipe_dir_contents(
                &user_data(root).join("perf_reports"),
                true,
            )),
            "trash" => stats.merge(wipe_dir_contents(&crate::voices::trash_dir(root), true)),
            _ => {}
        }
    }
    let after: u64 = dirs.iter().map(|d| dir_size_best_effort(d)).sum();
    stats.freed_bytes = before.saturating_sub(after);
    Ok(stats)
}

/// Approximate size of what [`clear_user_cache`] would remove.
pub fn cache_footprint(root: &Path) -> u64 {
    let mut n = dir_size_logs_only(&logs_dir(root));
    n += dir_size_best_effort(&temp_dir(root));
    n += dir_size_best_effort(&user_data(root).join("diagnostics"));
    n
}

fn dir_size_best_effort(dir: &Path) -> u64 {
    let Ok(rd) = std::fs::read_dir(dir) else {
        return 0;
    };
    let mut n = 0u64;
    for e in rd.flatten() {
        let p = e.path();
        if p.is_dir() {
            n += dir_size_best_effort(&p);
        } else {
            n += p.metadata().map(|m| m.len()).unwrap_or(0);
        }
    }
    n
}

fn dir_size_logs_only(dir: &Path) -> u64 {
    let Ok(rd) = std::fs::read_dir(dir) else {
        return 0;
    };
    let mut n = 0u64;
    for e in rd.flatten() {
        let p = e.path();
        if p.is_dir() {
            n += dir_size_logs_only(&p);
            continue;
        }
        let name = p
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        if name.ends_with(".log") || name.ends_with(".log.1") {
            n += p.metadata().map(|m| m.len()).unwrap_or(0);
        }
    }
    n
}

fn clear_log_files(dir: &Path) -> CleanStats {
    remove_matching_files(dir, |name, _| {
        let lower = name.to_ascii_lowercase();
        lower.ends_with(".log") || lower.ends_with(".log.1")
    })
}

fn fs_create_all(p: &Path) -> std::io::Result<()> {
    if !p.is_dir() {
        std::fs::create_dir_all(p)?;
    }
    Ok(())
}

#[cfg(test)]
mod cache_clear_tests {
    use super::*;

    /// 清理器只许删本产品自己留下的东西。
    ///
    /// 这几个仓的壳同源，这张表一度是抄来的 —— 三个产品扫的都是 `rvcf-`，
    /// 各自都删不到自己的，反倒会去清同机器上 RVC Fabric 的残留。这条测试
    /// 就是为了别再抄回去。
    #[test]
    fn the_temp_sweeper_never_touches_another_products_leftovers() {
        for name in [
            "svcf-abc",
            "gpt-sovits-x",
            "trm-fps-y",
            "python-3.11.tmp",
            "Microsoft-Update.part",
            "some-users-own-file.tmp",
        ] {
            assert!(!is_our_leftover(name), "不该删：{name}");
        }
        for name in [
            "rvcf-cache",
            "rvc-fabric-dl.part",
            "whatever.reformatted.wav",
        ] {
            assert!(is_our_leftover(name), "该删：{name}");
        }
    }

    #[test]
    fn clear_user_cache_drops_logs_keeps_models_and_config() {
        // Must not start with `rvcf-`: clean_temps also sweeps system TEMP
        // entries with that prefix, and would delete this fixture first.
        let td = crate::testutil::scratch("cache-clear-test");
        let _ = std::fs::remove_dir_all(&td);
        let logs = td.join("User_Data").join("logs").join("sts");
        let models = td.join("User_Data").join("models").join("Anon");
        std::fs::create_dir_all(&logs).unwrap();
        std::fs::create_dir_all(&models).unwrap();
        std::fs::write(logs.join("sts_fail.log"), b"boom").unwrap();
        std::fs::write(td.join("User_Data").join("app_config.json"), b"{}").unwrap();
        std::fs::write(models.join("a.pth"), b"pth").unwrap();
        std::fs::create_dir_all(td.join("TEMP")).unwrap();
        std::fs::write(td.join("TEMP").join("junk.bin"), b"xxxx").unwrap();

        let stats = clear_user_cache(&td);
        assert!(stats.removed_files >= 1);
        assert!(!logs.join("sts_fail.log").exists());
        assert!(models.join("a.pth").exists());
        assert!(td.join("User_Data").join("app_config.json").exists());
        let _ = std::fs::remove_dir_all(&td);
    }

    #[test]
    fn storage_clean_only_touches_the_picked_kinds() {
        let td = crate::testutil::scratch("storage-clean");
        let _ = std::fs::remove_dir_all(&td);
        let ud = td.join("User_Data");
        std::fs::create_dir_all(ud.join("logs")).unwrap();
        std::fs::create_dir_all(ud.join("perf_reports")).unwrap();
        std::fs::create_dir_all(ud.join("trash").join("20260801_120000_old")).unwrap();
        std::fs::create_dir_all(ud.join("models").join("Anon")).unwrap();
        std::fs::write(ud.join("logs").join("shell.log"), b"log").unwrap();
        std::fs::write(ud.join("perf_reports").join("r.json"), vec![0u8; 2048]).unwrap();
        std::fs::write(
            ud.join("trash").join("20260801_120000_old").join("a.pth"),
            b"pth",
        )
        .unwrap();
        std::fs::write(ud.join("models").join("Anon").join("a.pth"), b"pth").unwrap();

        let stats = storage_clean(&td, &["perf_reports".to_string()]).unwrap();
        assert!(stats.freed_bytes >= 2048);
        assert!(!ud.join("perf_reports").join("r.json").exists());
        assert!(ud.join("perf_reports").is_dir(), "folder is recreated");
        assert!(
            ud.join("logs").join("shell.log").exists(),
            "logs untouched when not picked"
        );
        assert!(
            ud.join("trash").join("20260801_120000_old").exists(),
            "trash untouched when not picked"
        );

        storage_clean(&td, &["trash".to_string(), "app_logs".to_string()]).unwrap();
        assert!(!ud.join("trash").join("20260801_120000_old").exists());
        assert!(!ud.join("logs").join("shell.log").exists());
        assert!(
            ud.join("models").join("Anon").join("a.pth").exists(),
            "models never touched"
        );
        let _ = std::fs::remove_dir_all(&td);
    }

    #[test]
    fn storage_clean_refuses_unknown_kinds_before_deleting_anything() {
        let td = crate::testutil::scratch("storage-clean-bad");
        let _ = std::fs::remove_dir_all(&td);
        let reports = td.join("User_Data").join("perf_reports");
        std::fs::create_dir_all(&reports).unwrap();
        std::fs::write(reports.join("r.json"), b"x").unwrap();
        let err = storage_clean(&td, &["perf_reports".to_string(), "models".to_string()]);
        assert!(err.is_err());
        assert!(
            reports.join("r.json").exists(),
            "nothing deleted when one kind is unknown"
        );
        let _ = std::fs::remove_dir_all(&td);
    }

    #[test]
    fn clean_temps_preserves_resumable_downloads_across_restarts() {
        // diag 26.8.22/1：启动清理把下到 322MB 的 Runtime 半截当垃圾删了，
        // 六 GB 的包只好从零再来。刚写过的 .part 必须活过清理。
        let td = crate::testutil::scratch("fresh-part");
        let _ = std::fs::remove_dir_all(&td);
        let cache = td.join("User_Data").join("update_cache");
        std::fs::create_dir_all(&cache).unwrap();
        let part = cache.join("engine-core-260722.zip.part");
        std::fs::write(&part, vec![0u8; 4096]).unwrap();

        clean_temps(&td);
        assert!(part.exists(), "freshly written .part must survive cleanup");
        std::fs::write(
            part.with_extension("part.src"),
            b"https://example.com/archive",
        )
        .unwrap();
        std::fs::OpenOptions::new()
            .write(true)
            .open(&part)
            .unwrap()
            .set_times(
                std::fs::FileTimes::new().set_modified(
                    std::time::SystemTime::now() - std::time::Duration::from_secs(7200),
                ),
            )
            .unwrap();
        clean_temps(&td);
        assert!(
            part.exists(),
            "a tagged partial must survive even after a long pause"
        );

        // Runtime 还没就绪时，update_cache/runtime 里下完待解压的 tar 也得留。
        let rt_cache = cache.join("runtime");
        std::fs::create_dir_all(&rt_cache).unwrap();
        let tar = rt_cache.join("runtime-secondary.tar");
        std::fs::write(&tar, vec![0u8; 4096]).unwrap();
        clean_temps(&td);
        assert!(tar.exists(), "unextracted runtime tar must survive cleanup");

        // A different installed runtime must not clear the pending archive.
        std::fs::create_dir_all(
            td.join("Runtime")
                .join("Lib")
                .join("site-packages")
                .join("torch"),
        )
        .unwrap();
        std::fs::write(td.join("Runtime").join("python.exe"), b"py").unwrap();
        std::fs::write(
            td.join("Runtime")
                .join("Lib")
                .join("site-packages")
                .join("torch")
                .join("__init__.py"),
            b"torch",
        )
        .unwrap();
        assert!(runtime_ready(&td), "fixture must look installed");
        clean_temps(&td);
        assert!(
            tar.exists(),
            "another installed runtime must not clear the archive"
        );
        // 活跃半截的保护与引擎是否装好无关。
        assert!(part.exists());
        let _ = std::fs::remove_dir_all(&td);
    }
}

/// 这个路径所在盘还剩多少字节。取不到就是 None（别把「问不出来」当成「盘满了」）。
#[cfg(windows)]
pub fn free_space_bytes(path: &Path) -> Option<u64> {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;

    let mut wide: Vec<u16> = OsStr::new(path).encode_wide().collect();
    wide.push(0);
    let mut free: u64 = 0;
    let ok = unsafe {
        GetDiskFreeSpaceExW(
            wide.as_ptr(),
            &mut free,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
        )
    };
    if ok == 0 {
        return None;
    }
    Some(free)
}

#[cfg(not(windows))]
pub fn free_space_bytes(_path: &Path) -> Option<u64> {
    None
}
