//! RVC Fabric shell (Tauri).
//!
//! Stages 1–4: window/UI, worker bridge, Runtime provision, voice catalog & store.

mod asset_scope;
mod audio_bus;
mod audio_distribution;
mod audio_edit;
mod audio_library;
mod audio_mix;
#[cfg(windows)]
mod audio_pcm_mapping;
mod audio_preview;
mod audio_probe;
mod audio_recovery;
mod audio_session;
mod audio_voice;
mod audio_waveform;
mod autostart;
mod browser_keys;
pub mod catalog;
mod ckpt;
mod community_account;
mod community_catalog;
mod community_publish;
mod config;
mod consult;
mod crash;
mod device_watch;
mod diagnostics;
mod disk_kind;
mod download;
mod dsp;
#[cfg(test)]
#[path = "../tests/support/e2e_modelscope_runtime.rs"]
mod e2e_modelscope_runtime;
mod engine_assets;
mod extra_assets;
mod extract;
mod file_publish;
mod gpu_pref;
mod hf;
mod hotkey_catalog;
mod i18n;
pub mod install_move;
mod known_issues;
mod legacy;
mod link_check;
mod local_api;
mod logging;
mod mic;
mod mirrors;
mod mobile;
mod model_versions;
pub mod paths;
pub mod plaza;
mod protocol;
mod provision;
mod publication_packs;
mod runtime_migration;
mod selfcheck;
mod separate;
mod shell_extras;
mod store;
mod sts;
mod sts_sources;
mod tearing;
mod telemetry;
#[cfg(test)]
mod testutil;
mod tool_window;
mod train;
mod train_queue;
mod tts;
mod ui_assets;
pub mod update;
mod vcredist;
mod voice_iso;
mod voices;
mod wallpaper;
mod win_realtime;
mod window_watch;
mod worker;

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use serde_json::{json, Map, Value};
use tauri::{AppHandle, Emitter, Manager, State};

struct AppState {
    root: PathBuf,
}

fn root_clone(state: &State<'_, Mutex<AppState>>) -> Result<PathBuf, String> {
    let g = state.lock().map_err(|e| e.to_string())?;
    Ok(g.root.clone())
}

/// engine-core / VB-Cable readiness for the first-run gate.
#[tauri::command]
fn assets_status(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| Ok(engine_assets::assets_status(&root_clone(&state)?)))();
    result.map_err(|error| crate::diagnostics::command_error("assets_status", error))
}

/// 下载进度文案用的体积格式（与 provision 侧保持一致）。
fn fmt_size(n: u64) -> String {
    if n >= 1_000_000_000 {
        format!("{:.2} GB", n as f64 / 1e9)
    } else if n >= 1_000_000 {
        format!("{:.1} MB", n as f64 / 1e6)
    } else if n >= 1_000 {
        format!("{:.0} KB", n as f64 / 1e3)
    } else {
        format!("{n} B")
    }
}

static ENGINE_CORE_CANCEL: Mutex<Option<Arc<std::sync::atomic::AtomicBool>>> = Mutex::new(None);

struct EngineCoreDownload(extra_assets::DownloadGuard);

impl EngineCoreDownload {
    fn begin(root: &Path) -> Result<Self, String> {
        let mut active = ENGINE_CORE_CANCEL.lock().unwrap_or_else(|e| e.into_inner());
        if active.is_some() {
            return Err(crate::i18n::t("s.42b898eb36"));
        }
        let guard =
            extra_assets::reserve_engine_core(engine_assets::engine_core_write_paths(root))?;
        *active = Some(guard.cancel.clone());
        Ok(Self(guard))
    }
}

impl Drop for EngineCoreDownload {
    fn drop(&mut self) {
        ENGINE_CORE_CANCEL
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .take();
    }
}

#[tauri::command]
fn assets_cancel_engine_core() {
    if let Some(cancel) = ENGINE_CORE_CANCEL
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .as_ref()
    {
        cancel.store(true, std::sync::atomic::Ordering::SeqCst);
    }
}

#[cfg(test)]
mod engine_core_download_tests {
    use super::*;
    use std::sync::atomic::Ordering;

    #[test]
    fn core_is_single_flight_cancellable_and_releases_its_files() {
        let root = crate::testutil::scratch("core-single-flight");
        let extra = extra_assets::begin_download("test-core-parallel-extra").unwrap();
        extra
            .claim_paths(vec![root.join("assets/pymss/model.ckpt")])
            .unwrap();
        let task = EngineCoreDownload::begin(&root).unwrap();
        assert!(EngineCoreDownload::begin(&root).is_err());
        assets_cancel_engine_core();
        assert!(task.0.cancel.load(Ordering::SeqCst));
        assert!(!extra.cancel.load(Ordering::SeqCst));
        assert!(
            EngineCoreDownload::begin(&root).is_err(),
            "取消请求还未释放任务"
        );
        drop(task);
        let retry = EngineCoreDownload::begin(&root).unwrap();
        assert!(!retry.0.cancel.load(Ordering::SeqCst));
        drop(retry);
        extra
            .claim_paths(vec![root.join("assets/rmvpe/rmvpe.pt")])
            .unwrap();
        assert!(EngineCoreDownload::begin(&root).is_err());
        drop(extra);
        assert!(
            EngineCoreDownload::begin(&root).is_ok(),
            "冲突不能留下 core 占用"
        );
    }
}

/// 补全引擎资源（hubert / rmvpe / ffmpeg）。
///
/// 下载进度转发到 `provision-progress` 事件（phase=engine-core）。以前这里
/// 不传进度回调，首次安装的进度条在 Runtime 下完后停在原地不动 —— 而引擎
/// 资源几百 MB 正在下载，看起来和卡死一模一样。
#[tauri::command]
async fn assets_ensure_engine_core(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // 在 spawn_blocking 排队前登记，刚开始就取消也不会丢掉请求。
        let task = EngineCoreDownload::begin(&root)?;
        tauri::async_runtime::spawn_blocking(move || {
            let cb: download::ProgressFn = Arc::new(move |done, total, phase| {
                let pct = ((done as f64 / total.max(1) as f64) * 100.0).clamp(0.0, 100.0);
                let m = match phase {
                    "verify" => crate::i18n::t("s.34e863a12e"),
                    other if other.starts_with("connecting:") => {
                        crate::i18n::te("s.727e8c1993", &(fmt_size(total)))
                    }
                    _ if done == 0 => crate::i18n::t("s.6bde20da46"),
                    _ => crate::i18n::tn(
                        "s.1342ffb704",
                        &[&fmt_size(done), &fmt_size(total), &format!("{:.1}", pct)],
                    ),
                };
                let _ = app.emit(
                    "provision-progress",
                    json!({
                        "phase": "engine-core",
                        "done": done,
                        "total": total.max(1),
                        "percent": pct,
                        "message": m,
                    }),
                );
            });
            engine_assets::ensure_engine_core(&root, &task.0, Some(cb))
                .map_err(|error| {
                    extra_assets::check_cancel(&task.0.cancel)
                        .err()
                        .unwrap_or(error)
                })
                .map(|_| json!({"ok": true}))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("assets_ensure_engine_core", error))
}

/// 补全音频组件（ffmpeg / ffprobe）。安装包不再自带，用户在提示窗里点了
/// 下载才走到这里；已有就直接返回。进度走 `audio-tools-progress`。
#[tauri::command]
async fn assets_ensure_audio_tools(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        let cancel = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
        tauri::async_runtime::spawn_blocking(move || {
            let cb: download::ProgressFn = Arc::new(move |done, total, _phase| {
                let pct = ((done as f64 / total.max(1) as f64) * 100.0).clamp(0.0, 100.0);
                let _ = app.emit(
                    "audio-tools-progress",
                    json!({ "done": done, "total": total.max(1), "percent": pct }),
                );
            });
            engine_assets::ensure_audio_tools(&root, cancel, Some(cb)).map(|_| json!({"ok": true}))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("assets_ensure_audio_tools", error))
}

/// 喂一次心跳给撕裂判定。只可能建议放宽块长（要停流重开，得用户点头）。
/// 音高算法（rmvpe 等）这里绝不改 —— 欠载误判把用户的 rmvpe 改成 fcpe
/// 比漏降一档更糟。
#[tauri::command]
fn tearing_step(
    state: State<'_, Mutex<AppState>>,
    underrun: u32,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        let cfg = config::read(&root);
        let f0 = cfg
            .get("f0method")
            .and_then(|v| v.as_str())
            .unwrap_or("rmvpe")
            .to_string();
        let bt = cfg
            .get("block_time")
            .and_then(|v| v.as_f64())
            .unwrap_or(0.25);

        match tearing::step(underrun, &f0, bt) {
            tearing::Action::None => Ok(json!({"action": "none"})),
            tearing::Action::AskBlock => {
                let Some(next) = tearing::next_block(bt) else {
                    return Ok(json!({"action": "none"}));
                };
                Ok(json!({
                    "action": "ask_block",
                    "block_time": next,
                    "message": crate::i18n::t("s.tearAskBlock"),
                }))
            }
        }
    })();
    result.map_err(|error| crate::diagnostics::command_error("tearing_step", error))
}

/// 起播时清掉判定窗口。
#[tauri::command]
fn tearing_reset() {
    tearing::reset();
}

/// 机器上装没装 VC++ 运行库。补全页据此决定要不要显示那一步。
#[tauri::command]
fn vcredist_installed() -> bool {
    vcredist::installed()
}

/// 补全 VC++ 运行库安装包。进度走 `provision-progress`（phase=vcredist）。
#[tauri::command]
async fn assets_ensure_vcredist(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        let cancel = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
        tauri::async_runtime::spawn_blocking(move || {
            let cb: download::ProgressFn = Arc::new(move |done, total, phase| {
                let pct = ((done as f64 / total.max(1) as f64) * 100.0).clamp(0.0, 100.0);
                let m = match phase {
                    "verify" => crate::i18n::t("s.3b227dfa30"),
                    other if other.starts_with("connecting:") => {
                        crate::i18n::te("s.c86b0f4fc1", &(fmt_size(total)))
                    }
                    _ if done == 0 => crate::i18n::t("s.3a05d4d51e"),
                    _ => crate::i18n::tn(
                        "s.350261fb86",
                        &[&fmt_size(done), &fmt_size(total), &format!("{:.1}", pct)],
                    ),
                };
                let _ = app.emit(
                    "provision-progress",
                    json!({
                        "phase": "vcredist",
                        "done": done,
                        "total": total.max(1),
                        "percent": pct,
                        "message": m,
                    }),
                );
            });
            vcredist::ensure_pack(&root, cancel, Some(cb)).map(|_| json!({"ok": true}))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("assets_ensure_vcredist", error))
}

/// 静默安装 VC++ 运行库。要 UAC，用户点了才走到这里。
#[tauri::command]
async fn vcredist_install(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            vcredist::install(&root).map(|m| json!({"ok": true, "message": m}))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("vcredist_install", error))
}

/// 补全 VB-Cable 安装包。进度同样走 `provision-progress`（phase=vbcable）。
#[tauri::command]
async fn assets_ensure_vbcable(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        let cancel = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
        tauri::async_runtime::spawn_blocking(move || {
            let cb: download::ProgressFn = Arc::new(move |done, total, phase| {
                let pct = ((done as f64 / total.max(1) as f64) * 100.0).clamp(0.0, 100.0);
                let m = match phase {
                    "verify" => crate::i18n::t("s.3b227dfa30"),
                    other if other.starts_with("connecting:") => {
                        crate::i18n::te("s.c86b0f4fc1", &(fmt_size(total)))
                    }
                    _ if done == 0 => crate::i18n::t("s.3a05d4d51e"),
                    _ => crate::i18n::tn(
                        "s.350261fb86",
                        &[&fmt_size(done), &fmt_size(total), &format!("{:.1}", pct)],
                    ),
                };
                let _ = app.emit(
                    "provision-progress",
                    json!({
                        "phase": "vbcable",
                        "done": done,
                        "total": total.max(1),
                        "percent": pct,
                        "message": m,
                    }),
                );
            });
            engine_assets::ensure_vbcable_pack(&root, cancel, Some(cb)).map(|_| json!({"ok": true}))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("assets_ensure_vbcable", error))
}

/// 静默安装虚拟声卡。装驱动能跑十几秒，同步命令会把界面卡死，所以丢到
/// 阻塞线程池里等。
#[tauri::command]
async fn assets_install_vbcable(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            engine_assets::install_vbcable(&root).map(|_| json!({"ok": true}))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("assets_install_vbcable", error))
}

/// 静默卸载虚拟声卡。优先跑 Program Files 里那份官方卸载程序（和系统
/// 「应用和功能」同一条），没有再退回软件下的安装包。
#[tauri::command]
async fn assets_uninstall_vbcable(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            engine_assets::uninstall_vbcable(&root).map(|_| json!({"ok": true}))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("assets_uninstall_vbcable", error))
}

/// Full effective settings (defaults overlaid with saved values).
#[tauri::command]
fn config_get(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let mut cfg = config::read(&root_clone(&state)?);
        // 「这一次该走 DSP 还是 RVC」由 `config::wants_dsp` 一家说了算，前端不要
        // 自己再推一遍。以前 useEngine 里是「dsp_enabled 或 有预设」，比 wants_dsp
        // 松：配置里剩一个旧预设名，前端就当成纯 DSP，开启前先调一次
        // `activateDsp` —— 那一下会把 pth_path 清掉并让引擎丢掉模型。用户选好的
        // 音色就是这么在「开启变声」的瞬间被抹掉的。
        let dsp = config::wants_dsp(&cfg);
        cfg.insert("dsp_active".into(), json!(dsp));
        Ok(Value::Object(cfg))
    })();
    result.map_err(|error| crate::diagnostics::command_error("config_get", error))
}

/// Switch shell locale (tray / status message_code). Frontend keeps its own pack.
#[tauri::command]
fn i18n_set_locale(locale: String) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        if !i18n::supported(&locale) {
            return Err(i18n::te("s.unsupportedLocale", &locale));
        }
        i18n::set_locale(&locale);
        Ok(json!({"ok": true, "locale": locale}))
    })();
    result.map_err(|error| crate::diagnostics::command_error("i18n_set_locale", error))
}

#[tauri::command]
fn i18n_get_locale() -> String {
    i18n::current()
}

/// Which keys belong to which settings group, and which are hot vs cold.
#[tauri::command]
fn config_describe() -> Value {
    config::describe()
}

/// Merge a patch, persist, mirror into inuse, and push hot keys to a running
/// stream. Returns `needs_restart` for the cold keys the UI must warn about.
#[tauri::command]
async fn config_set(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    patch: Map<String, Value>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let _operation = mobile::local_operation().await;
    config_set_impl(app, state, patch, || {}).await
}

async fn config_set_impl(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    patch: Map<String, Value>,
    on_hot_error: impl FnOnce() + Send + 'static,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // set_hot 派发要等上一条命令被认领（上限 CMD_ACK_TIMEOUT_MS），同步命令
        // 会让这段等待落在 IPC 线程上 —— 拖一次滑条窗口就冻结几秒（R01）。
        tauri::async_runtime::spawn_blocking(move || {
            let hotkey_change = patch.contains_key("audio_hotkeys")
                || hotkey_catalog::catalog()
                    .legacy
                    .iter()
                    .any(|binding| patch.contains_key(&binding.key));
            let _hotkey_guard = hotkey_change.then(|| {
                hotkey_catalog::WRITE_LOCK
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
            });
            if hotkey_change {
                let mut proposed = config::read(&root);
                proposed.extend(patch.clone());
                let bindings: Vec<hotkey_catalog::AudioBinding> = serde_json::from_value(
                    proposed
                        .get("audio_hotkeys")
                        .cloned()
                        .unwrap_or_else(|| json!([])),
                )
                .map_err(|_| "audio_hotkey_config_invalid")?;
                hotkey_catalog::validate_bindings(&bindings)?;
                if patch.contains_key("audio_hotkeys") {
                    let library = audio_library::snapshot(&root)?;
                    hotkey_catalog::validate_entry_targets(
                        &bindings,
                        library.entries.iter().map(|entry| entry.id.as_str()),
                    )?;
                }
                if shell_extras::audio_conflicts_with_legacy_config(&proposed, &bindings)
                    || shell_extras::legacy_duplicates_config(&proposed)
                {
                    return Err("audio_hotkey_conflict".into());
                }
            }
            let out = config::update(&root, patch.clone())?;
            if ["monitor_self", "monitor_device", "audio_preview_device_id"]
                .iter()
                .any(|key| patch.contains_key(*key))
            {
                audio_voice::refresh_mic_monitor(&root);
            }
            if patch.contains_key("audio_preview_volume") {
                audio_preview::refresh_volume(&root)?;
            }
            // 壁纸路径也可能由导入配置档案写进来（不是走选择框），同样要放行。
            if let Some(Value::String(p)) = patch.get("wallpaper_path") {
                asset_scope::grant_file(&app, p);
            }
            if let Err(e) = voices::persist_profile_patch(&root, &patch) {
                logging::shell_log!("persist profile: {e}");
            }
            if let Some(hot) = out.get("hot").and_then(|v| v.as_object()) {
                if !hot.is_empty() && worker::is_worker_alive(&root) {
                    // 派发被有界拒绝 ≠ 已应用：配置已经落盘，如实报「存了没生效」，
                    // 前端走既有的错误提示路径；worker 不在跑时是纯持久化，不算错。
                    worker::set_hot(&root, hot.clone()).map_err(|e| {
                        on_hot_error();
                        format!("{} ({})", crate::i18n::t("s.9249d39bac"), e)
                    })?;
                }
            }
            let _ = app.emit("config-changed", &out);
            Ok(out)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("config_set", error))
}

/// 开机自启状态（读 HKCU Run 键）。状态以注册表为准，不走 app_config：
/// 自启是这台机器的行为，不该跟着配置档案走。
#[tauri::command]
fn autostart_get() -> autostart::AutostartStatus {
    autostart::get()
}

#[tauri::command]
fn autostart_set(enabled: bool) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = autostart::set(enabled);
    result.map_err(|error| crate::diagnostics::command_error("autostart_set", error))
}

/// 封面批量本地化（商店 / 模型页 / 首页共用）。返回 url → 本地缓存路径；
/// 失败的条目为空串，前端回退远程直连。
#[tauri::command]
async fn cover_resolve_many(
    state: State<'_, Mutex<AppState>>,
    urls: Vec<String>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            Ok::<Value, String>(Value::Object(store::resolve_covers(&root, &urls)))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("cover_resolve_many", error))
}

/// Native image picker for the wallpaper setting. Returns the chosen path or
/// null when the user cancels. No size/dimension limits: the file is only
/// referenced by path and decoded by the webview on its own time — a huge
/// image merely loads slowly, it cannot break anything.
#[tauri::command]
fn pick_wallpaper(window: tauri::WebviewWindow) -> Option<String> {
    let picked = crate::shell_extras::dialog_on(Some(&window))
        .add_filter(
            crate::i18n::t("s.be8da62ea1"),
            &["jpg", "jpeg", "png", "webp", "bmp"],
        )
        .set_title(crate::i18n::t("s.501fdcd3ef"))
        .pick_file()
        .map(|p| p.to_string_lossy().into_owned());
    // 壁纸可以是盘上任何一张图，asset 协议只放行选中的这一个文件。
    if let Some(ref p) = picked {
        asset_scope::grant_file(window.app_handle(), p);
    }
    picked
}

/// Ask the catalog whether a newer build exists.
#[tauri::command]
async fn update_check() -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        tauri::async_runtime::spawn_blocking(|| update::check(12))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("update_check", error))
}

/// Download a gui_patch and swap the external frontend/ directory.
#[tauri::command]
async fn update_apply(
    state: State<'_, Mutex<AppState>>,
    url: String,
    sha256: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        let cancel = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
        tauri::async_runtime::spawn_blocking(move || {
            update::apply_gui_patch(&root, &url, &sha256, cancel)
                .map(|p| json!({"ok": true, "path": p.to_string_lossy(), "restart_required": true}))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("update_apply", error))
}

/// Register / unregister the global hotkeys.
#[tauri::command]
fn hotkeys_apply(app: AppHandle, enabled: bool) -> Value {
    let out = shell_extras::apply_hotkeys(&app, enabled);
    // 取消了「全局」的那些组合由前端的 keydown 接住，前端得知道改了什么。
    // 设置页每改一次快捷键都会调到这里，正好是通知的时机。
    let _ = app.emit("hotkeys://changed", ());
    out
}

/// Save one of the original nine (combo and/or its global flag). A combo the
/// system or another program already holds is rolled back, not left saved as
/// if it worked.
#[tauri::command]
fn legacy_hotkey_set(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    patch: Map<String, Value>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let legacy = &hotkey_catalog::catalog().legacy;
        let touched: Vec<&str> = patch
            .keys()
            .map(|key| {
                legacy
                    .iter()
                    .find(|binding| {
                        *key == binding.key || *key == format!("{}_global", binding.key)
                    })
                    .map(|binding| binding.key.as_str())
                    .ok_or("hotkey_key_invalid")
            })
            .collect::<Result<_, _>>()?;
        let root = root_clone(&state)?;
        let _hotkey_guard = hotkey_catalog::WRITE_LOCK
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let current = config::read(&root);
        let mut proposed = current.clone();
        proposed.extend(patch.clone());
        let bindings: Vec<hotkey_catalog::AudioBinding> = serde_json::from_value(
            proposed
                .get("audio_hotkeys")
                .cloned()
                .unwrap_or_else(|| json!([])),
        )
        .map_err(|_| "audio_hotkey_config_invalid")?;
        if shell_extras::audio_conflicts_with_legacy_config(&proposed, &bindings)
            || shell_extras::legacy_duplicates_config(&proposed)
        {
            return Err("audio_hotkey_conflict".into());
        }
        let previous: Map<String, Value> = patch
            .keys()
            .filter_map(|key| current.get(key).map(|value| (key.clone(), value.clone())))
            .collect();
        let changed = config::update(&root, patch)?;
        let enabled = current
            .get("hotkeys_enabled")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let result = shell_extras::apply_hotkeys(&app, enabled);
        let rejected = result
            .get("legacy_status")
            .and_then(Value::as_array)
            .is_some_and(|states| {
                states.iter().any(|item| {
                    item.get("state") == Some(&json!("conflict"))
                        && item
                            .get("key")
                            .and_then(Value::as_str)
                            .is_some_and(|key| touched.contains(&key))
                })
            });
        if rejected {
            config::update(&root, previous)?;
            shell_extras::apply_hotkeys(&app, enabled);
            let _ = app.emit("hotkeys://changed", ());
            return Err("hotkey_registration_failed".into());
        }
        let _ = app.emit("config-changed", &changed);
        let _ = app.emit("hotkeys://changed", ());
        Ok(result)
    })();
    result.map_err(|error| crate::diagnostics::command_error("legacy_hotkey_set", error))
}

#[tauri::command]
fn legacy_hotkeys_status(app: AppHandle) -> Result<Vec<Value>, crate::diagnostics::CommandError> {
    let result: Result<_, String> = shell_extras::legacy_hotkey_status(&app);
    result.map_err(|error| crate::diagnostics::command_error("legacy_hotkeys_status", error))
}

#[tauri::command]
fn audio_hotkeys_get(
    state: State<'_, Mutex<AppState>>,
) -> Result<Vec<hotkey_catalog::AudioBinding>, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| hotkey_catalog::read_bindings(&root_clone(&state)?))();
    result.map_err(|error| crate::diagnostics::command_error("audio_hotkeys_get", error))
}

#[tauri::command]
fn audio_hotkeys_status(app: AppHandle) -> Result<Vec<Value>, crate::diagnostics::CommandError> {
    let result: Result<_, String> = shell_extras::audio_hotkey_status(&app);
    result.map_err(|error| crate::diagnostics::command_error("audio_hotkeys_status", error))
}

#[tauri::command]
fn audio_hotkeys_set(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    bindings: Vec<hotkey_catalog::AudioBinding>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let _hotkey_guard = hotkey_catalog::WRITE_LOCK
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        hotkey_catalog::validate_bindings(&bindings)?;
        let root = root_clone(&state)?;
        let library = audio_library::snapshot(&root)?;
        hotkey_catalog::validate_entry_targets(
            &bindings,
            library.entries.iter().map(|entry| entry.id.as_str()),
        )?;
        if shell_extras::audio_conflicts_with_legacy(&root, &bindings) {
            return Err("audio_hotkey_conflict".into());
        }
        let previous = hotkey_catalog::read_bindings(&root)?;
        let mut patch = Map::new();
        patch.insert("audio_hotkeys".into(), json!(bindings));
        let changed = config::update(&root, patch)?;
        let enabled = config::read(&root)
            .get("hotkeys_enabled")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let result = shell_extras::apply_hotkeys(&app, enabled);
        if result
            .get("audio_failed")
            .and_then(Value::as_array)
            .is_some_and(|v| !v.is_empty())
        {
            let mut rollback = Map::new();
            rollback.insert("audio_hotkeys".into(), json!(previous));
            config::update(&root, rollback)?;
            shell_extras::apply_hotkeys(&app, enabled);
            return Err("audio_hotkey_registration_failed".into());
        }
        let _ = app.emit("config-changed", &changed);
        let _ = app.emit("hotkeys://changed", ());
        Ok(result)
    })();
    result.map_err(|error| crate::diagnostics::command_error("audio_hotkeys_set", error))
}

#[tauri::command]
fn audio_hotkey_run(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    binding_id: String,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        let config = config::read(&root);
        if !config
            .get("hotkeys_enabled")
            .and_then(Value::as_bool)
            .unwrap_or(false)
        {
            return Err("audio_hotkey_disabled".into());
        }
        let binding = hotkey_catalog::read_bindings(&root)?
            .into_iter()
            .find(|binding| binding.binding_id == binding_id)
            .ok_or("audio_hotkey_missing")?;
        if !binding.enabled
            || binding.scope != hotkey_catalog::HotkeyScope::Window
            || binding.combo.trim().is_empty()
        {
            return Err("audio_hotkey_disabled".into());
        }
        shell_extras::run_audio_binding(&app, binding)
    })();
    result.map_err(|error| crate::diagnostics::command_error("audio_hotkey_run", error))
}

/// 出包之前，把这个包里已经能看出来的问题先摆给用户看。
///
/// 支援收到的包里，相当一部分结论用户自己就能得出（选错模型、数据集没读进去、
/// 上次训练是被显存不足带走的）。这条命令只读盘，不改任何东西。
#[tauri::command]
async fn diagnostics_self_check(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || json!(selfcheck::run(&root)))
            .await
            .map_err(|e| e.to_string())
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("diagnostics_self_check", error))
}

/// 数据集抽样体检：总时长估计、采样率与声道分布。拿不到 ffprobe 就返回
/// available=false，界面不显示这一块。
#[tauri::command]
async fn train_inspect_dataset(
    state: State<'_, Mutex<AppState>>,
    path: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            train::inspect_dataset(&root, std::path::Path::new(&path))
        })
        .await
        .map_err(|e| e.to_string())
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("train_inspect_dataset", error))
}

/// 每个实验、每一类可清理的产物各占多少。只扫不删。
#[tauri::command]
async fn train_cleanup_scan(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || train::cleanup_scan(&root))
            .await
            .map_err(|e| e.to_string())
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("train_cleanup_scan", error))
}

/// 删掉指定实验的指定几类。类别必须明确勾选，没有「一键清理全部」。
#[tauri::command]
async fn train_cleanup_apply(
    state: State<'_, Mutex<AppState>>,
    exp: String,
    kinds: Vec<String>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            train::cleanup_apply(&root, &exp, &kinds).map(|freed| {
                json!({
                    "freed_bytes": freed,
                    "freed_mb": format!("{:.1}", freed as f64 / (1024.0 * 1024.0)),
                })
            })
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("train_cleanup_apply", error))
}

/// 各个目录各占多少磁盘。
#[tauri::command]
async fn storage_usage(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || shell_extras::storage_usage(&root))
            .await
            .map_err(|e| e.to_string())
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("storage_usage", error))
}

/// 清空一个实验的中间产物（切片 / 音高 / 特征），返回释放的字节数。
///
/// 只删可再生的那几样，训练存档、索引和日志一律不碰。训练进行中拒绝执行。
#[tauri::command]
async fn train_reset_stages(
    state: State<'_, Mutex<AppState>>,
    exp: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            train::reset_stages(&root, &exp).map(|freed| {
                json!({
                    "freed_bytes": freed,
                    "freed_mb": format!("{:.1}", freed as f64 / (1024.0 * 1024.0)),
                })
            })
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("train_reset_stages", error))
}

/// 选完数据集立刻数一遍：这个目录里到底有几个音频。
#[tauri::command]
async fn train_scan_dataset(path: String) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        tauri::async_runtime::spawn_blocking(move || {
            train::scan_dataset(std::path::Path::new(&path))
        })
        .await
        .map_err(|e| e.to_string())
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("train_scan_dataset", error))
}

/// 这台机器踩到哪些我们已经知道的坑。开机后台校验一次，命中就在底栏上方提示。
#[tauri::command]
async fn known_issues_check(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || json!(known_issues::hits(&root)))
            .await
            .map_err(|e| e.to_string())
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("known_issues_check", error))
}

/// 随包附带的 MCP 程序的完整路径。开发环境里找不到时返回 None。
#[tauri::command]
fn api_mcp_path() -> Option<String> {
    let exe = std::env::current_exe().ok()?;
    let mcp = exe.parent()?.join("rvc-fabric-mcp.exe");
    mcp.is_file().then(|| mcp.to_string_lossy().into_owned())
}

/// 一段可以直接粘进群里的环境信息。
#[tauri::command]
async fn diagnostics_summary_text(
    state: State<'_, Mutex<AppState>>,
) -> Result<String, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || shell_extras::summary_text(&root))
            .await
            .map_err(|e| e.to_string())
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("diagnostics_summary_text", error))
}

/// 链路自检：读事实不出结论，毫秒级（见 link_check.rs）。
#[tauri::command(async)]
fn link_check(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| Ok(link_check::gather(&root_clone(&state)?)))();
    result.map_err(|error| crate::diagnostics::command_error("link_check", error))
}

/// 新手进度的五步状态（见 link_check.rs 的 onboarding）。
#[tauri::command(async)]
fn onboarding_status(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| Ok(link_check::onboarding(&root_clone(&state)?)))();
    result.map_err(|error| crate::diagnostics::command_error("onboarding_status", error))
}

/// 打开 Windows 声音设置页。方案串是写死的系统值，不收任何外部输入。
///
/// 产品只出 Windows，但仓库要能在 macOS / Linux 上编过 —— 测试和 CI 都在
/// 那边跑。没有 cfg 门的话 `std::os::windows` 直接让整个 crate 编不过。
#[tauri::command]
fn open_sound_settings() -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = {
        use std::os::windows::process::CommandExt;
        std::process::Command::new("explorer.exe")
            .arg("ms-settings:sound")
            .creation_flags(0x0800_0000) // CREATE_NO_WINDOW
            .spawn()
            .map(|_| ())
            .map_err(|e| e.to_string())
    };
    result.map_err(|error| crate::diagnostics::command_error("open_sound_settings", error))
}

/// 出包之前，把包里会有哪些文件、各自多大摆出来。
///
/// 用户是拿这个包去群里求助的。「里面只有日志和配置」是一句承诺，这份清单是
/// 这句承诺的凭据。
#[tauri::command]
async fn diagnostics_preview(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || shell_extras::diagnostics_preview(&root))
            .await
            .map_err(|e| e.to_string())
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("diagnostics_preview", error))
}

/// Zip logs + machine info + settings for support.
///
/// `with_perf`：前端先问用户是否跑约一分钟的性能测试。
/// `report`：用户填的群昵称 / QQ / 问题描述，可以整个不给（老前端、或用户
/// 什么都没填），那就不写 `report.json`。
#[tauri::command]
async fn diagnostics_build(
    state: State<'_, Mutex<AppState>>,
    with_perf: bool,
    report: Option<shell_extras::UserReport>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        let report = report.unwrap_or_default();
        tauri::async_runtime::spawn_blocking(move || {
            shell_extras::build_diagnostics(&root, with_perf, &report).map(|(p, perf_note)| {
                let _ = shell_extras::reveal(&p);
                json!({
                    "ok": true,
                    "path": p.to_string_lossy(),
                    "perf_note": perf_note,
                })
            })
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("diagnostics_build", error))
}

/// 朗读稿 + 现在录到什么程度了。界面照着它画。
#[tauri::command]
fn consult_state(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| Ok(consult::state(&root_clone(&state)?)))();
    result.map_err(|error| crate::diagnostics::command_error("consult_state", error))
}

/// 开始录一种语言的原声。语言只认 zh / en / ja。
#[tauri::command]
async fn consult_record_start(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    lang: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || consult::record_start(&app, &root, &lang))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("consult_record_start", error))
}

/// 停止录音。和语音转换那边共用同一个录音器，所以直接借它的停。
#[tauri::command]
fn consult_record_stop() {
    sts::cancel_record();
}

/// 仅本人声音：样本是否已录、模型是否就绪。
#[tauri::command]
fn voice_iso_state(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    root_clone(&state)
        .map(|root| voice_iso::state(&root))
        .map_err(|error| crate::diagnostics::command_error("voice_iso_state", error))
}

/// 仅本人声音：录制本人的声音样本，到时自动停止。
#[tauri::command]
async fn voice_iso_record_start(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || voice_iso::record(&app, &root))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("voice_iso_record_start", error))
}

/// 仅本人声音：提前停止录制样本。
#[tauri::command]
fn voice_iso_record_stop() {
    sts::cancel_record();
}

/// 把录好的全删掉，重来一次。
#[tauri::command]
fn consult_clear(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        consult::clear(&root);
        Ok(consult::state(&root))
    })();
    result.map_err(|error| crate::diagnostics::command_error("consult_clear", error))
}

/// 出包：把每种语言的原声用当前参数转一遍，连同性能记录一起打成 zip。
///
/// 转换要几十秒（第一次还要付冷启动），所以丢给阻塞线程池。
#[tauri::command]
async fn consult_build(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    note: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            consult::build(&app, &root, &note).map(|(p, missing)| {
                let _ = shell_extras::reveal(&p);
                json!({"ok": true, "path": p.to_string_lossy(), "missing": missing})
            })
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("consult_build", error))
}

/// More page: how much regenerable cache is sitting on disk.
///
/// `(async)`: footprint 递归走 TEMP 与诊断目录，文件多时上百毫秒。同步命令
/// 跑在主线程上，「其他」页每次进存储区都会顿一下；挪到线程池只是加个词。
#[tauri::command(async)]
fn cache_status(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        let bytes = paths::cache_footprint(&root);
        Ok(json!({
            "bytes": bytes,
            "mb": format!("{:.1}", bytes as f64 / (1024.0 * 1024.0)),
        }))
    })();
    result.map_err(|error| crate::diagnostics::command_error("cache_status", error))
}

/// More page: wipe logs + TEMP + leftover downloads. Confirm in the UI first.
///
/// `(async)` 同上：删除是成片的文件操作，不该占着主线程。
#[tauri::command(async)]
fn cache_clear(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        let stats = paths::clear_user_cache(&root);
        paths::log_clean_stats(&crate::i18n::t("s.cacheClear"), &root, &stats);
        Ok(json!({
            "ok": true,
            "removed_files": stats.removed_files,
            "removed_dirs": stats.removed_dirs,
            "failed": stats.failed,
            "freed_bytes": stats.freed_bytes,
            "freed_mb": format!("{:.1}", stats.freed_bytes as f64 / (1024.0 * 1024.0)),
        }))
    })();
    result.map_err(|error| crate::diagnostics::command_error("cache_clear", error))
}

/// 存储页按类别清理：临时文件、软件日志、诊断包、性能报告、音色回收站。
/// 类别只认 `paths::STORAGE_CLEAN_KINDS` 里的几个，训练实验走 `train_cleanup_apply`。
#[tauri::command]
async fn storage_clean(
    state: State<'_, Mutex<AppState>>,
    kinds: Vec<String>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            let stats = paths::storage_clean(&root, &kinds)?;
            paths::log_clean_stats(&crate::i18n::t("s.cacheClear"), &root, &stats);
            Ok(json!({ "freed_bytes": stats.freed_bytes, "failed": stats.failed }))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("storage_clean", error))
}

/// Open a folder under User_Data in the file manager.
#[tauri::command]
fn reveal_user_dir(
    state: State<'_, Mutex<AppState>>,
    name: String,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        let dir = paths::user_data(&root).join(name);
        std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
        shell_extras::reveal(&dir.join("x"))
    })();
    result.map_err(|error| crate::diagnostics::command_error("reveal_user_dir", error))
}

/// Opt-in daily ping. No-op when the user has not agreed.
#[tauri::command]
async fn telemetry_tick(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        let accel = provision::read_package_meta_variant(&root).unwrap_or_else(|| "unknown".into());
        tauri::async_runtime::spawn_blocking(move || {
            Ok(telemetry::tick(&root, update::APP_VERSION, &accel))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("telemetry_tick", error))
}

/// The UI answered the close prompt.
#[tauri::command]
fn close_finish(app: AppHandle, to_tray: bool) {
    shell_extras::finish_close(&app, to_tray);
}

/// Strategy B: replace the exe through the signed updater feed.
#[tauri::command]
async fn update_app(app: AppHandle) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async { update::run_app_updater(&app).await }.await;
    result.map_err(|error| crate::diagnostics::command_error("update_app", error))
}

/// 打开一个独立工具窗口（人声分离 / 训练音色 / 语音转换）。
///
/// 必须是 async：同步 command 跑在 WebView2 的 IPC 消息回调里，在那里同步建
/// 第二个 webview，wry 会泵消息等 controller 创建完成（wait_with_pump），
/// 而完成回调要等外层 IPC 回调先返回才能送达——两边互等，窗口永远白屏，
/// 之后所有命令全部挂起（wry#583 同款死锁）。改成 async 后命令体跑在
/// tokio 线程上，建窗经事件循环顶层派发，回调能正常送达。
#[tauri::command]
async fn tools_open(app: AppHandle, kind: String) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = async { tool_window::open(&app, &kind) }.await;
    result.map_err(|error| crate::diagnostics::command_error("tools_open", error))
}

#[tauri::command]
async fn overlay_audio_layout(
    window: tauri::WebviewWindow,
    active: bool,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        tauri::async_runtime::spawn_blocking(move || tool_window::resize_overlay(&window, active))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("overlay_audio_layout", error))
}

/// Shipping version. The 「其他」page had this typed in as a literal, so it
/// would quietly disagree with the binary after any bump.
#[tauri::command]
fn shell_version() -> &'static str {
    update::APP_VERSION
}

/// Reported by the UI on first paint. Turns "the window is blank" from an
/// unfalsifiable user report into a line in `shell.log`.
#[tauri::command]
fn ui_ready() {
    ui_assets::mark_ui_ready();
}

/// Anything the UI's own error screen wants to show, written to `shell.log`.
/// Frontend exceptions otherwise die inside the webview console, which nobody
/// on a user's machine can open.
#[tauri::command]
fn ui_log(line: String) {
    // Bound it: an error loop must not be able to fill the disk one message at
    // a time.
    let line: String = line.chars().take(2000).collect();
    // Rate-limit too. This command is synchronous, which means it runs inline
    // on the thread that receives IPC — the window's own UI thread on Windows —
    // and it touches the disk. A frontend stuck in an error loop calling it
    // would freeze the window rather than report the problem.
    static GATE: Mutex<Option<(std::time::Instant, u32)>> = Mutex::new(None);
    const PER_WINDOW: u32 = 30;
    let window = std::time::Duration::from_secs(10);
    let mut g = GATE.lock().unwrap_or_else(|e| e.into_inner());
    let (since, count) = match *g {
        Some((t, n)) if t.elapsed() < window => (t, n),
        _ => (std::time::Instant::now(), 0),
    };
    *g = Some((since, count + 1));
    drop(g);
    match count {
        n if n < PER_WINDOW => logging::shell_log!("[ui] {line}"),
        n if n == PER_WINDOW => {
            logging::shell_log!(crate::i18n::t("s.b76d1399ec"))
        }
        _ => {}
    }
}

/// Plaza feed + changelog, already filtered for this version and today's date.
///
/// `plaza.rs` had no caller at all: the page shipped hardcoded placeholder
/// cards and a stale 1.2.4 changelog while the parser, the cnb.cool image
/// restriction and the placement rules all sat unused.
#[tauri::command]
async fn plaza_fetch(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            let (items, changelog, errors) = plaza::fetch(12);
            let today = plaza::today_yymmdd();
            let dismissed = config::dismissed_ads(&root);
            // Plaza placements are never dismissible — that rule lives in the
            // parser, so an empty `dismissed` list here would be equivalent. Pass
            // it anyway so the two placements go through one code path.
            let feed = plaza::visible_items(
                &items,
                plaza::PLACEMENT_PLAZA,
                update::APP_VERSION,
                &today,
                &dismissed,
            );
            let banner = plaza::pick_models_banner(&items, update::APP_VERSION, &today, &dismissed);
            // Newest dated row decides the tab dot. Undated rows carry no "new"
            // signal — otherwise an evergreen sponsor slot would keep the dot lit
            // forever, which is exactly the old hardcoded behaviour.
            let newest = feed
                .iter()
                .map(|it| it.date.as_str())
                .filter(|d| !d.is_empty())
                .max()
                .unwrap_or("")
                .to_string();
            let unread = !newest.is_empty() && newest > config::plaza_seen(&root);
            Ok(json!({
                "items": feed,
                "banner": banner,
                "changelog": changelog,
                "errors": errors,
                "app_version": update::APP_VERSION,
                "newest": newest,
                "unread": unread,
            }))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("plaza_fetch", error))
}

/// The user opened the plaza — clear the tab dot up to `newest`.
#[tauri::command]
fn plaza_mark_seen(
    state: State<'_, Mutex<AppState>>,
    newest: String,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| config::set_plaza_seen(&root_clone(&state)?, &newest))();
    result.map_err(|error| crate::diagnostics::command_error("plaza_mark_seen", error))
}

/// Remember a dismissed models-page banner so it stays gone across restarts.
#[tauri::command]
fn plaza_dismiss(
    state: State<'_, Mutex<AppState>>,
    id: String,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| config::dismiss_ad(&root_clone(&state)?, &id))();
    result.map_err(|error| crate::diagnostics::command_error("plaza_dismiss", error))
}

/// Open a link in the user's own browser. Restricted to http/https so a feed
/// can never hand us a `file://` or a shell scheme to launch.
#[tauri::command]
fn open_external(app: AppHandle, url: String) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let ok = url.starts_with("https://") || url.starts_with("http://");
        if !ok {
            return Err(crate::i18n::t("s.88d3b1cad9"));
        }
        use tauri_plugin_opener::OpenerExt;
        app.opener()
            .open_url(url, None::<&str>)
            .map_err(|e| e.to_string())
    })();
    result.map_err(|error| crate::diagnostics::command_error("open_external", error))
}

/// 「其他」page → 打开原版实时面板（gui_v1）。
#[tauri::command]
async fn legacy_open_panel(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || legacy::open_realtime_panel(&root))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("legacy_open_panel", error))
}

/// 「其他」page → 打开原版 WebUI（infer-web.py）。
#[tauri::command]
async fn legacy_open_webui(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || legacy::open_webui(&root))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("legacy_open_webui", error))
}

/// Path of the shell log, for the 「其他」page's "打开日志" action.
#[tauri::command]
fn log_path() -> Option<String> {
    logging::path().map(|p| p.to_string_lossy().into_owned())
}

#[tauri::command]
fn product_root(
    state: State<'_, Mutex<AppState>>,
) -> Result<String, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| Ok(root_clone(&state)?.to_string_lossy().into_owned()))();
    result.map_err(|error| crate::diagnostics::command_error("product_root", error))
}

#[tauri::command]
fn engine_status(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        let mut status = worker::status_for_ui(&root);
        if audio_voice::microphone_failed() {
            if let Some(object) = status.as_object_mut() {
                object.insert("mic_bridge_error".into(), json!(true));
            }
        }
        Ok(status)
    })();
    result
        .map(|value| {
            crate::diagnostics::status(value, crate::diagnostics::command_feature("engine_status"))
        })
        .map_err(|error| crate::diagnostics::command_error("engine_status", error))
}

#[tauri::command]
async fn engine_ensure(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        if !paths::runtime_ready(&root) {
            let mut st = worker::status_for_ui(&root);
            if let Some(obj) = st.as_object_mut() {
                obj.insert("state".into(), json!("idle"));
                obj.insert("error".into(), json!(crate::i18n::t("s.75b84a31d6")));
                obj.insert("worker_alive".into(), json!(false));
            }
            return Ok(st);
        }
        // Called on app start and waits up to 90s for the worker. Inline, that is
        // a 90-second freeze on the first launch after an install.
        tauri::async_runtime::spawn_blocking(move || {
            let ms = if worker::dsp_requested(&root) {
                20_000
            } else {
                90_000
            };
            Ok(worker::ensure_worker_and_devices(&root, ms))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result
        .map(|value| {
            crate::diagnostics::status(value, crate::diagnostics::command_feature("engine_ensure"))
        })
        .map_err(|error| crate::diagnostics::command_error("engine_ensure", error))
}

#[tauri::command]
async fn engine_start_worker(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        if !paths::runtime_ready(&root) {
            return Ok(
                json!({"state": "error", "error": crate::i18n::t("s.a36cb645c2"), "pid": 0}),
            );
        }
        // Waits up to 90s for the worker to come up. A sync command runs inline on
        // the IPC thread, so that wait froze the whole window.
        tauri::async_runtime::spawn_blocking(move || {
            worker::start_worker(&root)?;
            Ok(worker::wait_worker_ready(&root, 90_000))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result
        .map(|value| {
            crate::diagnostics::status(
                value,
                crate::diagnostics::command_feature("engine_start_worker"),
            )
        })
        .map_err(|error| crate::diagnostics::command_error("engine_start_worker", error))
}

#[tauri::command]
async fn engine_start_vc(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let _operation = mobile::local_operation().await;
    engine_start_vc_impl(state).await
}

async fn engine_start_vc_impl(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        if !paths::runtime_ready(&root) {
            return Ok(
                json!({"state": "error", "error": crate::i18n::t("s.45309ba4c5"), "pid": 0}),
            );
        }
        // The cold start is 20–40s (torch/CUDA) and the wait allows up to 180s.
        // Run it off the IPC thread or the window is frozen for that whole time —
        // no status updates, no way to press 停止.
        let mobile_start = mobile::prepare_start()?;
        let is_mobile = mobile_start.is_some();
        let result = tauri::async_runtime::spawn_blocking(move || {
            let mut audio_gate = if mobile_start.is_none() {
                Some(audio_voice::begin_engine_start(&root)?)
            } else {
                None
            };
            // 重新把 app_config 刷进 inuse 再启动。app_config 才是选中音色的权威，
            // 而 worker 冷启动只认 inuse 那个文件。「其他」页强制结束引擎之后，
            // 新起的 worker 就是从这个文件里读模型 —— 它但凡漂了一点，用户看到的
            // 就是「引擎错误：请选择pth文件」，而唯一的解法是回去重新点一次音色，
            // 也就是手动干这里该干的事。
            let out = worker::start_vc_with_input(
                &root,
                audio_gate.as_ref().and_then(|g| g.descriptor()),
                mobile_start.as_ref().map(|m| &m.descriptor),
            )?;
            let st = worker::wait_vc_running(&root, 180_000);
            if mobile_start
                .as_ref()
                .is_some_and(|start| !mobile::start_current(start))
            {
                let _ = worker::stop_vc(&root, false);
                return Ok(worker::status_for_ui(&root));
            }
            if st.get("state").and_then(|v| v.as_str()) == Some("running") {
                if let Some(gate) = audio_gate.as_mut() {
                    gate.commit();
                }
                // 验收身份 = start_vc 冻结进命令的那一份（pth/index 随命令本体
                // 下发给 worker）。启动中途用户再选音色会把配置改走 —— 拿新
                // 配置验收旧命令是假失败，这里只认冻结值。纯 DSP 启动没有音色
                // 指针，跳过这条确认。
                if !out.dsp && !out.pth.is_empty() {
                    if let Err(e) = worker::wait_model_applied(
                        &root,
                        out.seq,
                        &out.pth,
                        &out.index,
                        worker::MODEL_APPLY_CONFIRM_MS,
                    ) {
                        let mut st = st;
                        if let Some(obj) = st.as_object_mut() {
                            obj.insert("state".into(), json!("error"));
                            obj.insert("error".into(), json!(e));
                        }
                        return Ok(st);
                    }
                }
                // 热推要的是最新意图，不是冻结值 —— 这里才重新读配置。
                let cfg = crate::config::read(&root);
                let _ = worker::push_running_hot(&root, &cfg);
            }
            Ok(st)
        })
        .await
        .map_err(|e| e.to_string())?;
        if is_mobile && result.as_ref().map_or(true, |st| st["state"] != "running") {
            mobile::stop_audio();
        }
        result
    }
    .await;
    result
        .map(|value| {
            crate::diagnostics::status(
                value,
                crate::diagnostics::command_feature("engine_start_vc"),
            )
        })
        .map_err(|error| crate::diagnostics::command_error("engine_start_vc", error))
}

#[tauri::command]
async fn engine_stop_vc(
    state: State<'_, Mutex<AppState>>,
    force: Option<bool>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let _operation = mobile::local_stop_operation();
    engine_stop_vc_impl(state, force).await
}

async fn engine_stop_vc_impl(
    state: State<'_, Mutex<AppState>>,
    force: Option<bool>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        mobile::stop_audio();
        let f = force.unwrap_or(false);
        tauri::async_runtime::spawn_blocking(move || {
            worker::stop_vc(&root, f)?;
            Ok(worker::status_for_ui(&root))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result
        .map(|value| {
            crate::diagnostics::status(value, crate::diagnostics::command_feature("engine_stop_vc"))
        })
        .map_err(|error| crate::diagnostics::command_error("engine_stop_vc", error))
}

#[tauri::command]
fn separate_status(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| Ok(separate::status(&root_clone(&state)?)))();
    result.map_err(|error| crate::diagnostics::command_error("separate_status", error))
}

/// 选音频文件 / 选输出目录。原生对话框要主线程，所以留在同步命令里 ——
/// 它本来就只阻塞到用户点完为止。
///
/// 挂在主窗口上（`shell_extras::dialog`）：不挂的话它是个无归属的顶层窗口，
/// 而事件循环这会儿被堵着，用户点主窗口关闭没反应、也弹不出任何提示解释原因
/// （提示要渲染，渲染线程正被这个对话框占着）。挂上之后 Windows 自己会用
/// 「标题栏变灰 + 点父窗口时对话框闪动」把这件事讲明白。
#[tauri::command]
fn separate_pick(
    window: tauri::WebviewWindow,
    dir: bool,
    input_folder: Option<bool>,
) -> Option<String> {
    let d = shell_extras::dialog_on(Some(&window));
    let folder = dir || input_folder.unwrap_or(false);
    let picked = if folder {
        d.set_title(crate::i18n::t("s.cb12ce77e7")).pick_folder()
    } else {
        d.add_filter(
            crate::i18n::t("s.461189f186"),
            &["wav", "mp3", "flac", "m4a", "ogg", "wma", "aac"],
        )
        .set_title(crate::i18n::t("s.7ba52d2bf3"))
        .pick_file()
    }
    .map(|p| p.to_string_lossy().into_owned());
    if let Some(ref p) = picked {
        asset_scope::grant_picked(window.app_handle(), p, folder);
    }
    picked
}

#[tauri::command]
async fn separate_start(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    input: String,
    output: String,
    model: String,
    format: Option<String>,
    aggression: Option<u32>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        let format = format.unwrap_or_else(|| "wav".into());
        let aggression = aggression.unwrap_or(10).min(20);
        // 一次分离是几十秒到几分钟，绝不能占着 IPC 线程 —— 那就是窗口全程卡死。
        tauri::async_runtime::spawn_blocking(move || {
            let separation = separate::Separation {
                input: &input,
                output: &output,
                model: &model,
                format: &format,
                aggression,
            };
            separate::run(&app, &root, separation)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("separate_start", error))
}

#[tauri::command]
fn separate_cancel() {
    separate::cancel();
}

#[tauri::command]
fn separate_reveal(path: String) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let p = std::path::PathBuf::from(path.trim());
        if p.is_file() {
            return crate::shell_extras::reveal(&p);
        }
        if p.is_dir() {
            return crate::shell_extras::reveal(&p.join("x"));
        }
        Ok(())
    })();
    result.map_err(|error| crate::diagnostics::command_error("separate_reveal", error))
}

// --- 离线语音转换 STS（音频 → 目标音色）------------------------------------

/// 工具窗口点「下载模型」：把主窗口叫到前面并跳到广场的下载区。
#[tauri::command]
fn tools_open_downloads(
    app: AppHandle,
    reason: Option<String>,
    filter: Option<String>,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = tool_window::focus_main_downloads(
        &app,
        reason.as_deref().unwrap_or(""),
        filter.as_deref().unwrap_or(""),
    );
    result.map_err(|error| crate::diagnostics::command_error("tools_open_downloads", error))
}

/// 工具窗口点「查看说明」：主窗口跳到说明页对应段。
#[tauri::command]
fn tools_open_help(
    app: AppHandle,
    section: Option<String>,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> =
        tool_window::focus_main_help(&app, section.as_deref().unwrap_or("train"));
    result.map_err(|error| crate::diagnostics::command_error("tools_open_help", error))
}

#[tauri::command]
fn tools_open_audio(app: AppHandle) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = tool_window::focus_main_audio(&app);
    result.map_err(|error| crate::diagnostics::command_error("tools_open_audio", error))
}

/// DSP 变声预设：内置 + 用户自存，同 id 用户覆盖内置。
#[tauri::command]
async fn dsp_activate(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    id: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let _operation = mobile::local_operation().await;
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // activate 里可能换 worker、派发 set 命令（带认领等待）—— 移出 IPC 线程。
        tauri::async_runtime::spawn_blocking(move || {
            let id = id.trim().to_string();
            let out = dsp::activate(&root, &id)?;
            let _ = app.emit(
                "config-changed",
                json!({
                    "config": out.get("config"),
                    "hot": {
                        "dsp_enabled": true,
                        "dsp_preset": id,
                        "function": "fx"
                    }
                }),
            );
            Ok(out)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("dsp_activate", error))
}

#[tauri::command]
async fn dsp_deactivate(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let _operation = mobile::local_operation().await;
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            let out = dsp::deactivate(&root)?;
            let hot = json!({ "dsp_enabled": false, "dsp_preset": "", "function": "vc" });
            let _ = app.emit(
                "config-changed",
                json!({ "config": out.get("config"), "hot": hot }),
            );
            Ok(out)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("dsp_deactivate", error))
}

#[tauri::command]
async fn dsp_presets(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || Ok(dsp::list(&root)))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("dsp_presets", error))
}

/// DSP 效果器规格。前端画滑条要用，范围只有引擎侧一份定义。
#[tauri::command]
async fn dsp_effects(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || Ok(dsp::effect_specs(&root)))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("dsp_effects", error))
}

#[tauri::command]
async fn dsp_preset_save(
    state: State<'_, Mutex<AppState>>,
    id: String,
    name: String,
    params: Value,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || dsp::save(&root, &id, &name, &params))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("dsp_preset_save", error))
}

#[tauri::command]
async fn dsp_preset_delete(
    state: State<'_, Mutex<AppState>>,
    id: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || dsp::delete(&root, &id))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("dsp_preset_delete", error))
}

#[tauri::command]
async fn sts_status(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || Ok(sts::status(&root)))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("sts_status", error))
}

#[tauri::command]
fn sts_pick_input(
    window: tauri::WebviewWindow,
    state: State<'_, Mutex<AppState>>,
    folder: bool,
) -> Option<String> {
    let p = sts::pick_input(Some(&window), folder)?;
    if let Ok(root) = root_clone(&state) {
        sts::remember_input(&root, &p);
    }
    Some(p)
}

#[tauri::command]
fn sts_pick_output(
    window: tauri::WebviewWindow,
    state: State<'_, Mutex<AppState>>,
) -> Option<String> {
    let p = sts::pick_output(Some(&window))?;
    if let Ok(root) = root_clone(&state) {
        sts::remember_output(&root, &p);
    }
    Some(p)
}

#[tauri::command]
async fn sts_list_input(
    state: State<'_, Mutex<AppState>>,
    input: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || Ok(sts::list_input(&root, &input)))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("sts_list_input", error))
}

#[tauri::command]
fn sts_delete_input(
    state: State<'_, Mutex<AppState>>,
    input: String,
    path: String,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> =
        (|| sts::delete_input_file(&root_clone(&state)?, &input, &path))();
    result.map_err(|error| crate::diagnostics::command_error("sts_delete_input", error))
}

#[tauri::command]
fn sts_rename_input(
    state: State<'_, Mutex<AppState>>,
    input: String,
    path: String,
    new_name: String,
) -> Result<String, crate::diagnostics::CommandError> {
    let result: Result<_, String> =
        (|| sts::rename_input_file(&root_clone(&state)?, &input, &path, &new_name))();
    result.map_err(|error| crate::diagnostics::command_error("sts_rename_input", error))
}

#[tauri::command]
fn sts_reveal_input(path: String) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = sts::reveal_path(&path);
    result.map_err(|error| crate::diagnostics::command_error("sts_reveal_input", error))
}

/// 安装位置是不是机械硬盘。底栏开启变声慢时据此提示。
#[tauri::command]
fn install_on_hdd(state: State<'_, Mutex<AppState>>) -> bool {
    root_clone(&state).is_ok_and(|r| disk_kind::install_on_hdd(&r))
}

#[tauri::command]
fn sts_pick_record_dir(
    window: tauri::WebviewWindow,
    state: State<'_, Mutex<AppState>>,
) -> Option<String> {
    let p = sts::pick_record_dir(Some(&window))?;
    if let Ok(root) = root_clone(&state) {
        sts::remember_record_dir(&root, &p);
    }
    Some(p)
}

#[tauri::command]
fn sts_default_input(
    state: State<'_, Mutex<AppState>>,
) -> Result<String, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        let dir = sts::record_dir(&root);
        std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
        sts::remember_input(&root, &dir.to_string_lossy());
        Ok(dir.to_string_lossy().into_owned())
    })();
    result.map_err(|error| crate::diagnostics::command_error("sts_default_input", error))
}

#[tauri::command]
async fn sts_record_start(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    input: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || sts::record(&app, &root, &input))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("sts_record_start", error))
}

#[tauri::command]
fn sts_record_stop() {
    sts::cancel_record();
}

/// 设置页「测试麦克风」：只开设备读电平，不起引擎、不写文件。
#[tauri::command]
async fn mic_test_start(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || mic::test(&app, &root))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("mic_test_start", error))
}

#[tauri::command]
fn mic_test_stop() {
    mic::stop();
}

#[tauri::command]
// Tauri commands take each argument by name from the frontend, so the list mirrors the IPC call.
#[allow(clippy::too_many_arguments)]
async fn sts_start(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    input: String,
    output: String,
    pitch: i32,
    f0method: String,
    index_rate: f64,
    // Optional override: offline conversion target voice (.pth). Empty = homepage current.
    model_path: Option<String>,
    // Optional .index for that voice. Empty = library binding / config.
    index_path: Option<String>,
    filter_radius: Option<u32>,
    resample_sr: Option<u32>,
    rms_mix_rate: Option<f64>,
    protect: Option<f64>,
    format: Option<String>,
    sid: Option<u32>,
    f0_file: Option<String>,
    // C-10 显式清单：冻结快照 [{src, rel}]。有它 worker 不再扫 input。
    manifest: Option<Vec<Value>>,
    // 本单归属凭证（面板每次发起一个新 token）：后端认领后事件/状态回显它，
    // 也只有拿同一个 token 的 sts_cancel 才取得动这一单。
    owner: Option<String>,
    // 冻结快照时的 excluded 计数，仅落运行日志 header，不参与执行。
    excluded: Option<u64>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        let model_path = model_path.unwrap_or_default();
        let index_path = index_path.unwrap_or_default();
        let mut opts = sts::ConvertOpts::from_raw(
            filter_radius,
            resample_sr,
            rms_mix_rate,
            protect,
            format,
            sid,
            f0_file,
        );
        opts.owner = owner;
        opts.excluded = excluded;
        tauri::async_runtime::spawn_blocking(move || {
            let conversion = sts::Conversion {
                input: &input,
                output: &output,
                pitch,
                f0method: &f0method,
                index_rate,
                model_path: &model_path,
                index_path: &index_path,
            };
            sts::run(&app, &root, conversion, opts, manifest)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("sts_start", error))
}

#[tauri::command]
fn sts_cancel(owner: Option<String>) {
    // 带凭证：只动凭证匹配的那一单（别窗/静默任务在跑时吞掉这次取消）。
    // 无凭证：内部调用方的老语义，无条件取消。
    sts::cancel_for(owner.as_deref());
}

#[tauri::command]
fn sts_reveal(
    state: State<'_, Mutex<AppState>>,
    path: Option<String>,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        sts::reveal_output(&root, path.as_deref().unwrap_or(""))
    })();
    result.map_err(|error| crate::diagnostics::command_error("sts_reveal", error))
}

#[tauri::command]
async fn sts_sources_scan(
    state: State<'_, Mutex<AppState>>,
    output: Option<String>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // 代次在调用线程领取：scan_with_gen 途中被 sts_sources_scan_cancel 作废
        // 时提前返回 {"cancelled": true}，前端据此丢弃过期结果。
        let gen = sts_sources::scan_begin();
        tauri::async_runtime::spawn_blocking(move || {
            Ok(sts_sources::scan_with_gen(
                &root,
                output.as_deref().unwrap_or(""),
                gen,
            ))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("sts_sources_scan", error))
}

#[tauri::command]
fn sts_sources_scan_cancel() {
    sts_sources::scan_cancel();
}

// 下面这些改的是真实目录/文件系统，磁盘慢的机器上会把 IPC 线程卡住——
// 统一 spawn_blocking。服务层内部已用 STATE 锁串行化，签名不变。
#[tauri::command]
async fn sts_sources_add(
    state: State<'_, Mutex<AppState>>,
    path: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || sts_sources::add(&root, &path))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("sts_sources_add", error))
}

#[tauri::command]
async fn sts_sources_remove(
    state: State<'_, Mutex<AppState>>,
    id: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || sts_sources::remove(&root, &id))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("sts_sources_remove", error))
}

#[tauri::command]
async fn sts_sources_set_recursive(
    state: State<'_, Mutex<AppState>>,
    id: String,
    recursive: bool,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            sts_sources::set_recursive(&root, &id, recursive)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("sts_sources_set_recursive", error))
}

#[tauri::command]
async fn sts_sources_exclude(
    state: State<'_, Mutex<AppState>>,
    path: String,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || sts_sources::exclude(&root, &path))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("sts_sources_exclude", error))
}

#[tauri::command]
async fn sts_sources_restore(
    state: State<'_, Mutex<AppState>>,
    path: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || sts_sources::restore(&root, &path))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("sts_sources_restore", error))
}

#[tauri::command]
async fn sts_sources_clear(
    state: State<'_, Mutex<AppState>>,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || sts_sources::clear(&root))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("sts_sources_clear", error))
}

#[tauri::command]
async fn sts_sources_delete(
    state: State<'_, Mutex<AppState>>,
    path: String,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || sts_sources::delete_file(&root, &path))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("sts_sources_delete", error))
}

#[tauri::command]
async fn sts_sources_rename(
    state: State<'_, Mutex<AppState>>,
    path: String,
    new_name: String,
) -> Result<String, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            sts_sources::rename_file(&root, &path, &new_name)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("sts_sources_rename", error))
}

#[tauri::command]
async fn sts_snapshot(
    state: State<'_, Mutex<AppState>>,
    output: Option<String>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            Ok(sts_sources::snapshot(
                &root,
                output.as_deref().unwrap_or(""),
            ))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("sts_snapshot", error))
}

// --- 文字合成 TTS（文字 → SAPI → 可选 RVC）--------------------------------

#[tauri::command]
async fn tts_status(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // 列系统嗓子要起一次 PowerShell，几百毫秒。放在 IPC 线程上就是开窗那一下
        // 界面先白半秒。
        tauri::async_runtime::spawn_blocking(move || Ok(tts::status(&root)))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("tts_status", error))
}

#[tauri::command]
async fn tts_speak(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    text: String,
    voice: String,
    rate: i32,
    pitch: i32,
    use_rvc: bool,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            let speech = tts::Speech {
                text: &text,
                voice: &voice,
                rate,
                pitch,
                use_rvc,
            };
            tts::run(&app, &root, speech)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("tts_speak", error))
}

/// 用指定音色念一句固定的话，用来当场听一下这个音色像不像。
///
/// 不额外附带样音：产品自带的 SAPI 朗读加上离线换声，本来就能凑出一段人声，
/// 省掉一份要考虑体积和授权的内置音频。念的那句话跟着界面语言走。
#[tauri::command]
async fn voice_audition(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    model_path: String,
    voice: Option<String>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            let text = crate::i18n::t("s.auditionText");
            let speech = tts::Speech {
                text: &text,
                voice: voice.as_deref().unwrap_or(""),
                rate: 0,
                pitch: 0,
                use_rvc: true,
            };
            tts::run_with_model(&app, &root, speech, &model_path)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("voice_audition", error))
}

#[tauri::command]
fn tts_cancel() {
    tts::cancel();
}

/// 在文件管理器里打开合成结果所在的目录。`use_rvc` 决定开哪一路。
#[tauri::command]
fn tts_reveal(
    state: State<'_, Mutex<AppState>>,
    use_rvc: bool,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let dir = tts::out_dir_for(&root_clone(&state)?, use_rvc);
        std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
        shell_extras::reveal(&dir.join("x"))
    })();
    result.map_err(|error| crate::diagnostics::command_error("tts_reveal", error))
}

/// 选朗读 / 变声的输出目录。`window` 是为了让选择框挂在调用它的那扇窗上 ——
/// 不传的话对话框会认错父窗口，把工具窗挤到后台去。
#[tauri::command]
fn tts_pick_output(
    window: tauri::WebviewWindow,
    state: State<'_, Mutex<AppState>>,
    use_rvc: bool,
) -> Result<Option<String>, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        let picked = tts::pick_output(&root, Some(&window), use_rvc);
        // 输出目录可以在任何盘上；试听播放的正是写进这里的文件。
        if let Some(ref p) = picked {
            asset_scope::grant_dir(window.app_handle(), std::path::Path::new(p));
        }
        Ok(picked)
    })();
    result.map_err(|error| crate::diagnostics::command_error("tts_pick_output", error))
}

/// 把某一路的输出目录恢复成默认。
#[tauri::command]
fn tts_reset_output(
    state: State<'_, Mutex<AppState>>,
    use_rvc: bool,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        tts::reset_output(&root_clone(&state)?, use_rvc);
        Ok(())
    })();
    result.map_err(|error| crate::diagnostics::command_error("tts_reset_output", error))
}

// --- 附加资源（分离模型 / 训练底模）-----------------------------------------

#[tauri::command]
async fn extra_list(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // 要拉线上清单，可能等十几秒。同步命令会把 IPC 线程堵死。
        tauri::async_runtime::spawn_blocking(move || extra_assets::list(&root))
            .await
            .map_err(|e| e.to_string())
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("extra_list", error))
}

#[tauri::command]
async fn extra_download(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    key: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        let guard = extra_assets::begin_download(&key)?;
        tauri::async_runtime::spawn_blocking(move || {
            extra_assets::download(&app, &root, &key, guard)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("extra_download", error))
}

#[tauri::command]
fn extra_cancel(key: Option<String>) {
    extra_assets::cancel(key.as_deref());
}

/// 卸载一条已下载的附加资源，把磁盘还给用户。
///
/// 先看有没有人正在用：分离在跑就别删分离模型，训练在跑就别删底模。
/// Windows 上占用中的文件根本删不掉（报一句看不懂的 os error 32），
/// Linux 上删得掉、但任务会在某个中途步骤炸 —— 两种都不如当场拦下来。
#[tauri::command]
async fn extra_remove(
    state: State<'_, Mutex<AppState>>,
    key: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // 哪一类归哪个任务管，由清单里的 group 说了算，所以判断放在 extra_assets
        // 里做 —— 这里只负责把「谁正在跑」这两件事实递进去。
        let (sep, train) = (separate::busy(), train::busy());
        tauri::async_runtime::spawn_blocking(move || extra_assets::remove(&root, &key, sep, train))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("extra_remove", error))
}

// --- 训练 -------------------------------------------------------------------

#[tauri::command]
fn train_status(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| Ok(train::status(&root_clone(&state)?)))();
    result.map_err(|error| crate::diagnostics::command_error("train_status", error))
}

/// 选数据集目录。原生对话框要主线程。
#[tauri::command]
fn train_pick_dataset(window: tauri::WebviewWindow) -> Option<String> {
    let picked = crate::shell_extras::dialog_on(Some(&window))
        .set_title(crate::i18n::t("s.612dddefc4"))
        .pick_folder()
        .map(|p| p.to_string_lossy().into_owned());
    if let Some(ref p) = picked {
        asset_scope::grant_dir(window.app_handle(), std::path::Path::new(p));
    }
    picked
}

/// 选训好的音色放哪。原生对话框要主线程。
#[tauri::command]
fn train_pick_output_dir(window: tauri::WebviewWindow) -> Option<String> {
    let picked = crate::shell_extras::dialog_on(Some(&window))
        .set_title(crate::i18n::t("s.trainOutPick"))
        .pick_folder()
        .map(|p| p.to_string_lossy().into_owned());
    // 训练输出目录在模型页之外：音色的封面要从那里读，得放行。
    if let Some(ref p) = picked {
        asset_scope::grant_dir(window.app_handle(), std::path::Path::new(p));
    }
    picked
}

/// 上次选的存放目录。空 = 默认的 `User_Data/models`。
#[tauri::command]
fn train_output_dir(
    state: State<'_, Mutex<AppState>>,
) -> Result<String, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| Ok(config::train_output_dir(&root_clone(&state)?)))();
    result.map_err(|error| crate::diagnostics::command_error("train_output_dir", error))
}

#[tauri::command]
async fn train_start(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    req: train::TrainReq,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // 训练动辄几小时。放 IPC 线程上等于窗口从此不动。
        tauri::async_runtime::spawn_blocking(move || train::run(&app, &root, req))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("train_start", error))
}

#[tauri::command]
async fn train_queue_list(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || train_queue::list(&root))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("train_queue_list", error))
}

#[tauri::command]
async fn train_queue_add(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    req: train::TrainReq,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || train_queue::enqueue(app, root, req))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("train_queue_add", error))
}

#[tauri::command]
async fn train_queue_action(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    id: String,
    action: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || train_queue::action(app, root, id, action))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("train_queue_action", error))
}

#[tauri::command]
fn train_cancel() {
    train::cancel();
}

#[tauri::command]
fn ckpt_pick(window: tauri::WebviewWindow, kind: Option<String>) -> Option<String> {
    ckpt::pick(Some(&window), kind.as_deref().unwrap_or("pth"))
}

#[tauri::command]
async fn ckpt_run(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    req: Value,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || ckpt::run(&app, &root, req))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("ckpt_run", error))
}

#[tauri::command]
fn ckpt_cancel() {
    ckpt::cancel();
}

#[tauri::command]
async fn engine_force_kill(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        mobile::stop_audio();
        tauri::async_runtime::spawn_blocking(move || {
            // 先把语音转换收掉。
            //
            // 用户报的是「其他页结束变声引擎，语音转换还在跑」。以前不动它是有意
            // 的 —— `kill_runtime_pythons(root, true)` 只收孤儿进程，怕误伤几小时
            // 的长任务。但这个按钮写的是「强制结束变声引擎 / 解决卡死」，用户按下去
            // 的预期就是全停；不停反而要他再去别处找开关。
            //
            // 走正常的取消路径而不是直接杀：转换那边收到取消会 kill 掉自己的子进程
            // 并把 BUSY 放掉，文件不会写到一半。收不掉才让后面的强杀兜底。
            //
            // 界面在按之前会问一句（App.tsx 的 killAsk），不闷声吃掉长任务。
            sts::cancel_and_wait(3);
            // 语音转换的常驻 python 是我们自己记着的，先按正常路子放掉再强杀。
            sts::release_resident();
            worker::kill_known_workers(&root);
            worker::kill_runtime_pythons(&root, true);
            // 杀完把「当前音色」重新写回引擎配置。
            //
            // 强杀是在引擎已经不正常的时候按的，它中途可能正在写 configs/inuse，
            // 也可能写了一半就没了。下一次「开启变声」读的就是那份配置，读到
            // 半截的 pth_path 就会用错模型或者干脆起不来 —— 用户的解法是「切到
            // 另一个音色再切回来」，因为那一下会把模型路径整个重写一遍。
            //
            // 那一下现在由强杀自己做。它本来就该是「恢复到已知good状态」的按钮，
            // 而不是只负责杀进程。
            if let Err(e) = voices::resync_selected_model(&root) {
                worker::append_log(&root, &crate::i18n::te("s.298dd55e6d", &(e)));
            }
            Ok(worker::status_for_ui(&root))
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("engine_force_kill", error))
}

#[tauri::command]
// Tauri commands take each argument by name from the frontend, so the list mirrors the IPC call.
#[allow(clippy::too_many_arguments)]
async fn engine_set_hot(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    pitch: Option<i32>,
    formant: Option<f64>,
    function: Option<String>,
    threhold: Option<f64>,
    index_rate: Option<f64>,
    rms_mix_rate: Option<f64>,
    f0_repair: Option<bool>,
    dsp_enabled: Option<bool>,
    dsp_preset: Option<String>,
    dsp_params: Option<Value>,
) -> Result<u64, crate::diagnostics::CommandError> {
    let _operation = mobile::local_operation().await;
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // 落盘 + set_hot 派发等待都要离开 IPC 线程（R01）。
        tauri::async_runtime::spawn_blocking(move || {
            engine_set_hot_inner(
                &app,
                &root,
                pitch,
                formant,
                function,
                threhold,
                index_rate,
                rms_mix_rate,
                f0_repair,
                dsp_enabled,
                dsp_preset,
                dsp_params,
            )
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("engine_set_hot", error))
}

#[allow(clippy::too_many_arguments)]
fn engine_set_hot_inner(
    app: &AppHandle,
    root: &Path,
    pitch: Option<i32>,
    formant: Option<f64>,
    function: Option<String>,
    threhold: Option<f64>,
    index_rate: Option<f64>,
    rms_mix_rate: Option<f64>,
    f0_repair: Option<bool>,
    dsp_enabled: Option<bool>,
    dsp_preset: Option<String>,
    dsp_params: Option<Value>,
) -> Result<u64, String> {
    let mut payload = Map::new();
    if let Some(v) = pitch {
        payload.insert("pitch".into(), json!(v));
    }
    if let Some(v) = formant {
        payload.insert("formant".into(), json!(v));
    }
    if let Some(v) = f0_repair {
        payload.insert("f0_repair".into(), json!(v));
    }
    if let Some(v) = function {
        // "fx" = 无模型 DSP 变声，整条 RVC 不走。以前这里只认 im/vc，
        // 别的一律折成 vc —— fx 传进来会被悄悄改成 vc，等于没生效。
        let f = match v.as_str() {
            "bypass" | "im" => "im",
            "fx" => "fx",
            _ => "vc",
        };
        payload.insert("function".into(), json!(f));
    }
    if let Some(v) = threhold {
        payload.insert("threhold".into(), json!(v));
    }
    if let Some(v) = index_rate {
        payload.insert("index_rate".into(), json!(v));
    }
    if let Some(v) = rms_mix_rate {
        payload.insert("rms_mix_rate".into(), json!(v));
    }
    // 无模型 DSP 变声。这三个键在 config::HOT_KEYS 里，但**命令签名里没有的
    // 参数 Tauri 是直接丢掉的** —— 加进 HOT_KEYS 只让它们能落盘，推不推得到
    // worker 是另一回事。少了这一段，模型页点预设是一点反应都没有的。
    if let Some(v) = dsp_enabled {
        payload.insert("dsp_enabled".into(), json!(v));
        if v {
            // 开 DSP 必须和清音色写在同一次落盘、同一条 worker 命令里。
            // 先 setHot 再 clearVoice：mailbox 是单槽，drop 会盖掉 dsp 那条
            // set，引擎内存里 dsp_enabled 仍是 false，start 就会拿空路径去建 RVC。
            payload.insert("function".into(), json!("fx"));
            payload.insert("drop_model".into(), json!(true));
            payload.insert("pth_path".into(), json!(""));
            payload.insert("index_path".into(), json!(""));
            // last_model 留下：关掉 DSP / 下次选音色还认得用户上次用的那个。
        } else {
            payload.insert("function".into(), json!("vc"));
            payload.insert("dsp_preset".into(), json!(""));
            payload.insert("dsp_params".into(), json!({}));
        }
    }
    if let Some(v) = dsp_preset {
        payload.insert("dsp_preset".into(), json!(v));
    }
    if let Some(v) = dsp_params {
        if v.is_object() {
            payload.insert("dsp_params".into(), v);
        }
    }
    if payload.is_empty() {
        return Err(crate::i18n::t("s.40018c2fe1"));
    }
    // 底栏拖音高/共鸣以前只 set_hot、不写盘：界面重启后仍显示旧数（来自
    // app_config），但 inuse 还是 0，引擎按默认起 —— 显示对、声音不对。
    // 这里顺手落盘并同步 inuse；worker 没起来时只落盘，不算失败。
    // 落盘失败要如实报错（R04）：以前 if-let-Ok 吞掉失败还照推 worker，
    // 界面显示成功、重启后参数却回到旧值。
    let out = config::update(root, payload.clone())?;
    if let Err(e) = voices::persist_profile_patch(root, &payload) {
        logging::shell_log!("persist profile: {e}");
    }
    let _ = app.emit("config-changed", &out);
    // 配置已经落盘。worker 没在跑时没什么可热推的：不算失败，下次开启自然
    // 生效。用存活性判断而不是比对错误文案 —— 「未运行」在 8 种语言里只有
    // 3 种恰好嵌套得上，文案比对等于有 5 种语言把「空闲」报成「失败」。
    if !worker::is_worker_alive(root) {
        return Ok(0);
    }
    // worker 活着进了派发：之后的失败（派发超时、途中死掉）都是真错误，
    // 如实上传 —— 不能用「事后死了」把它包装成空闲成功。
    worker::set_hot(root, payload)
}

/// 变声中换音色。不重开流，只把新模型推给引擎。
#[tauri::command]
async fn engine_swap_model(
    state: State<'_, Mutex<AppState>>,
) -> Result<u64, crate::diagnostics::CommandError> {
    let _operation = mobile::local_operation().await;
    engine_swap_model_impl(state).await
}

async fn engine_swap_model_impl(
    state: State<'_, Mutex<AppState>>,
) -> Result<u64, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // swap_model 走 set_hot，派发等待同样要离开 IPC 线程。
        tauri::async_runtime::spawn_blocking(move || worker::swap_model(&root))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("engine_swap_model", error))
}

#[tauri::command]
async fn engine_list_devices(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // Starts the worker if needed (up to 90s) and then polls for up to 20s.
        tauri::async_runtime::spawn_blocking(move || list_devices_blocking(root))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result
        .map(|value| {
            crate::diagnostics::status(
                value,
                crate::diagnostics::command_feature("engine_list_devices"),
            )
        })
        .map_err(|error| crate::diagnostics::command_error("engine_list_devices", error))
}

fn list_devices_blocking(root: std::path::PathBuf) -> Result<Value, String> {
    let root = &root;
    if !paths::runtime_ready(root) {
        return Ok(json!({
            "state": "error",
            "error": crate::i18n::t("s.9f39847f54"),
            "input_devices": [],
            "output_devices": [],
            "hostapis": []
        }));
    }
    if !worker::is_worker_alive(root) {
        worker::start_worker(root)?;
        let st = worker::wait_worker_ready(root, 90_000);
        if st.get("state").and_then(|v| v.as_str()) == Some("error") {
            return Ok(st);
        }
    }
    // 派发失败直接透出：不能把盘上那份旧设备列表当成「刷新成功」交回去。
    let seq = worker::send_command(root, "list_devices", Map::new())?;
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(20);
    while std::time::Instant::now() < deadline {
        let st = worker::status_for_ui(root);
        // 只认 devices_seq 对号：worker 在枚举收尾（成功或失败）时才写它。
        // last_cmd_seq 只证明认领了命令，那时盘上的列表还是上一次的旧数据。
        let done = st
            .get("devices_seq")
            .and_then(|v| v.as_u64().or_else(|| v.as_i64().map(|i| i as u64)))
            .unwrap_or(0)
            >= seq;
        if done {
            return Ok(st);
        }
        if !worker::is_worker_alive(root) {
            return Err(crate::i18n::t("s.wkDiedListDevices"));
        }
        std::thread::sleep(std::time::Duration::from_millis(200));
    }
    Err(crate::i18n::t("s.wkReadyTimeout"))
}

#[tauri::command]
async fn provision_status(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // Async + spawn_blocking because this resolves a runtime spec, which can
        // reach CNB. A sync command runs on the IPC thread, so an unreachable or
        // slow host froze the window on startup for as long as the request took.
        tauri::async_runtime::spawn_blocking(move || {
            let t = std::time::Instant::now();
            let v = provision::provision_status(&root);
            // This is the first thing a fresh install calls and the gate cannot
            // draw without it, so a slow answer looks exactly like a hang. Say so.
            let ms = t.elapsed().as_millis();
            if ms > 1500 {
                logging::shell_log!(crate::i18n::te("s.7fdbc694cb", &(ms.to_string())));
            }
            Ok(v)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("provision_status", error))
}

#[tauri::command]
async fn runtime_migration_status(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || Ok(runtime_migration::status(&root)))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("runtime_migration_status", error))
}

#[tauri::command]
async fn runtime_migration_start(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    variant: Option<String>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || runtime_migration::run(app, &root, variant))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("runtime_migration_start", error))
}

#[tauri::command]
async fn provision_start(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    variant: String,
    force: Option<bool>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        let f = force.unwrap_or(false);
        // This downloads and extracts several GB. Run inline it occupied the IPC
        // path for the whole transfer, which meant the 取消 button's own invoke
        // could not be delivered — the user could watch the progress bar but not
        // stop it.
        tauri::async_runtime::spawn_blocking(move || {
            provision::run_provision(app, root, variant, f)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("provision_start", error))
}

#[tauri::command]
fn provision_cancel() -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = {
        provision::cancel_provision();
        Ok(())
    };
    result.map_err(|error| crate::diagnostics::command_error("provision_cancel", error))
}

// ----- Stage 4: voices + store ------------------------------------------------

#[tauri::command]
async fn model_versions_list(
    state: State<'_, Mutex<AppState>>,
    target: String,
) -> Result<model_versions::ModelVersions, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || model_versions::list(&root, &target))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("model_versions_list", error))
}

#[tauri::command]
async fn model_version_apply(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    target: String,
    kind: String,
    file: String,
) -> Result<model_versions::ModelVersions, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            let result = model_versions::apply(&root, &target, &kind, &file)?;
            let _ = app.emit("voices-changed", json!({"dir": target}));
            Ok(result)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("model_version_apply", error))
}

#[tauri::command]
async fn voices_list(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // Walks the whole voice library; a large one is a visible stall on the IPC
        // thread.
        tauri::async_runtime::spawn_blocking(move || Ok(voices::list_voices(&root)))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("voices_list", error))
}

#[tauri::command]
async fn voices_select(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    path: Option<String>,
    dir: Option<String>,
    name: Option<String>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let _operation = mobile::local_operation().await;
    voices_select_impl(app, state, path, dir, name).await
}

async fn voices_select_impl(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    path: Option<String>,
    dir: Option<String>,
    name: Option<String>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // 目录扫描 + 配置落盘，移出 IPC 线程。
        tauri::async_runtime::spawn_blocking(move || {
            let out = voices::select_voice(
                &root,
                path.as_deref().unwrap_or(""),
                dir.as_deref().unwrap_or(""),
                name.as_deref().unwrap_or(""),
            )?;
            // 工具窗是独立 webview，不广播的话语音转换的目标音色会停在打开时的那个。
            let _ = app.emit("voices-changed", &out);
            // 音色档案里的音高/共鸣已经写进 app_config，设置页和底栏要一起跟上。
            let cfg = config::read(&root);
            let _ = app.emit("config-changed", json!({ "config": cfg }));
            Ok(out)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("voices_select", error))
}

#[tauri::command]
async fn voices_clear(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let _operation = mobile::local_operation().await;
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // clear_voice 会给在跑的 worker 发 drop_model（派发等待），移出 IPC 线程。
        tauri::async_runtime::spawn_blocking(move || {
            let out = voices::clear_voice(&root)?;
            let _ = app.emit("voices-changed", &out);
            let cfg = config::read(&root);
            let _ = app.emit("config-changed", json!({ "config": cfg }));
            Ok(out)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("voices_clear", error))
}

#[tauri::command]
async fn voices_current(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || Ok(voices::current_selection_summary(&root)))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("voices_current", error))
}

#[tauri::command]
fn voices_index_list(
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        voices::list_index_bindings(&root, &model_dir)
    })();
    result.map_err(|error| crate::diagnostics::command_error("voices_index_list", error))
}

#[tauri::command]
async fn voices_index_use(
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
    index_path: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let _operation = mobile::local_operation().await;
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        voices::set_active_index(&root, &model_dir, &index_path)
    })();
    result.map_err(|error| crate::diagnostics::command_error("voices_index_use", error))
}

#[tauri::command]
fn voices_index_bind(
    window: tauri::WebviewWindow,
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
    index_src: Option<String>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        let src = match index_src.filter(|s| !s.is_empty()) {
            Some(s) => s,
            None => voices::pick_index_file(Some(&window))
                .ok_or_else(|| crate::i18n::t("s.a5ffdc95ee"))?,
        };
        voices::bind_index_file(&root, &model_dir, &src)
    })();
    result.map_err(|error| crate::diagnostics::command_error("voices_index_bind", error))
}

#[tauri::command]
fn voices_index_unbind(
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
    index_path: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        voices::unbind_index(&root, &model_dir, &index_path)
    })();
    result.map_err(|error| crate::diagnostics::command_error("voices_index_unbind", error))
}

#[tauri::command]
fn voices_profiles_list(
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        voices::list_profiles(&root, &model_dir)
    })();
    result.map_err(|error| crate::diagnostics::command_error("voices_profiles_list", error))
}

#[tauri::command]
async fn voices_profile_use(
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
    profile_id: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let _operation = mobile::local_operation().await;
    voices_profile_use_impl(state, model_dir, profile_id)
}

fn voices_profile_use_impl(
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
    profile_id: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        voices::set_active_profile(&root, &model_dir, &profile_id)
    })();
    result.map_err(|error| crate::diagnostics::command_error("voices_profile_use", error))
}

#[tauri::command]
fn voices_profile_save(
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
    name: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        voices::save_current_as_profile(&root, &model_dir, &name)
    })();
    result.map_err(|error| crate::diagnostics::command_error("voices_profile_save", error))
}

#[tauri::command]
fn voices_profile_delete(
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
    profile_id: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        voices::delete_profile(&root, &model_dir, &profile_id)
    })();
    result.map_err(|error| crate::diagnostics::command_error("voices_profile_delete", error))
}

#[tauri::command]
fn voices_profile_import(
    window: tauri::WebviewWindow,
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        voices::import_profile(Some(&window), &root, &model_dir)
    })();
    result.map_err(|error| crate::diagnostics::command_error("voices_profile_import", error))
}

#[tauri::command]
fn voices_profile_export(
    window: tauri::WebviewWindow,
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        voices::export_active_profile(Some(&window), &root, &model_dir)
    })();
    result.map_err(|error| crate::diagnostics::command_error("voices_profile_export", error))
}

#[tauri::command]
async fn voices_import(
    window: tauri::WebviewWindow,
    state: State<'_, Mutex<AppState>>,
    paths: Option<Vec<String>>,
    current_model_dir: Option<String>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // The picker stays here (native dialogs want the main thread); only the
        // copying, which can be gigabytes, moves off.
        let files = match paths.filter(|p| !p.is_empty()) {
            Some(p) => p,
            None => {
                let picked = voices::pick_import_files(Some(&window));
                if picked.is_empty() {
                    return Err(crate::i18n::t("s.a5ffdc95ee"));
                }
                picked
            }
        };
        tauri::async_runtime::spawn_blocking(move || {
            voices::import_files(&root, &files, current_model_dir.as_deref())
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("voices_import", error))
}

#[tauri::command]
async fn voices_delete(
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || voices::delete_voice(&root, &model_dir))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("voices_delete", error))
}

#[tauri::command]
fn voices_rename(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
    new_name: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        let out = voices::rename_voice(&root, &model_dir, &new_name)?;
        let _ = app.emit("voices-changed", &out);
        Ok(out)
    })();
    result.map_err(|error| crate::diagnostics::command_error("voices_rename", error))
}

/// 选一张图给「更换封面」用。返回绝对路径或 null（取消）。
#[tauri::command]
fn voices_pick_cover(window: tauri::WebviewWindow) -> Option<String> {
    voices::pick_cover_image(Some(&window))
}

/// 本机路径或 http(s) 封面 → data URL。裁剪对话框必须走这条，不能把
/// convertFileSrc 画进 canvas（会 tainted，保存/预览全挂）。
#[tauri::command]
async fn voices_cover_data_url(src: String) -> Result<String, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        tauri::async_runtime::spawn_blocking(move || voices::cover_to_data_url(&src))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("voices_cover_data_url", error))
}

/// 写入界面裁好的封面（data URL，JPEG/PNG）。
#[tauri::command]
fn voices_set_cover(
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
    image: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        voices::set_cover(&root, &model_dir, &image)
    })();
    result.map_err(|error| crate::diagnostics::command_error("voices_set_cover", error))
}

/// 撤销自定义封面，回落到包内 / 清单封面。
#[tauri::command]
fn voices_reset_cover(
    state: State<'_, Mutex<AppState>>,
    model_dir: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        voices::reset_cover(&root, &model_dir)
    })();
    result.map_err(|error| crate::diagnostics::command_error("voices_reset_cover", error))
}

#[tauri::command]
async fn voices_promote(
    state: State<'_, Mutex<AppState>>,
    pth_path: String,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // Copies a multi-hundred-MB .pth.
        tauri::async_runtime::spawn_blocking(move || voices::promote_legacy(&root, &pth_path))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("voices_promote", error))
}

#[tauri::command]
fn voices_open_dir(
    state: State<'_, Mutex<AppState>>,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let root = root_clone(&state)?;
        voices::open_models_dir(&root)
    })();
    result.map_err(|error| crate::diagnostics::command_error("voices_open_dir", error))
}

#[tauri::command]
fn community_links() -> Value {
    community_catalog::links()
}

#[tauri::command]
async fn community_install_voice(
    state: State<'_, Mutex<AppState>>,
    asset_id: String,
    version_id: String,
    file_id: String,
    package_path: PathBuf,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        tauri::async_runtime::spawn_blocking(move || {
            store::install_community_voice(&root, &asset_id, &version_id, &file_id, &package_path)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("community_install_voice", error))
}

#[tauri::command]
async fn store_catalog(
    state: State<'_, Mutex<AppState>>,
    prefer_remote: Option<bool>,
    starter_only: Option<bool>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        let remote = prefer_remote.unwrap_or(true);
        tauri::async_runtime::spawn_blocking(move || {
            if starter_only.unwrap_or(false) {
                Ok(store::fetch_legacy_store_catalog(&root, remote))
            } else {
                store::fetch_store_catalog(&root, remote)
            }
        })
        .await
        .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("store_catalog", error))
}

#[tauri::command]
async fn store_install(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    entry: Value,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // Downloads and unpacks a voice pack. Same reason as provision_start: the
        // per-voice 取消 is its own invoke and has to be able to get through.
        tauri::async_runtime::spawn_blocking(move || store::install_voice_entry(app, root, entry))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("store_install", error))
}

#[tauri::command]
fn store_cancel(voice_id: Option<String>) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = {
        // Empty / omitted id cancels everything in flight.
        store::cancel_store_download(voice_id.as_deref().unwrap_or(""));
        Ok(())
    };
    result.map_err(|error| crate::diagnostics::command_error("store_cancel", error))
}

/// 已下载但还没装的第三方音色。商店据此把按钮换成「查看 / 安装」。
#[tauri::command]
fn store_staged(
    state: State<'_, Mutex<AppState>>,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| Ok(store::staged_status(&root_clone(&state)?)))();
    result.map_err(|error| crate::diagnostics::command_error("store_staged", error))
}

/// 在资源管理器里打开暂存目录，用户自己看文件、自己删。
#[tauri::command]
fn store_reveal_staged(
    state: State<'_, Mutex<AppState>>,
    voice_id: String,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| store::reveal_staged(&root_clone(&state)?, &voice_id))();
    result.map_err(|error| crate::diagnostics::command_error("store_reveal_staged", error))
}

#[tauri::command]
fn store_discard_staged(
    state: State<'_, Mutex<AppState>>,
    voice_id: String,
) -> Result<(), crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| store::discard_staged(&root_clone(&state)?, &voice_id))();
    result.map_err(|error| crate::diagnostics::command_error("store_discard_staged", error))
}

#[tauri::command]
async fn store_install_staged(
    app: AppHandle,
    state: State<'_, Mutex<AppState>>,
    entry: Value,
) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = root_clone(&state)?;
        // 解压几百 MB 的包，同样不能占 IPC 线程。
        tauri::async_runtime::spawn_blocking(move || store::install_staged(app, root, entry))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("store_install_staged", error))
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
/// WebView2 的启动参数只能在进程起来、窗口建出来之前给一次，之后改不了。
///
/// 26.8.18：混合显卡笔记本上训练把显存吃满，WebView2 的合成表面申请不到
/// 显存，两个窗口一起变纯黑。图形首选项（gpu_pref）是对症的那一手；这里
/// 是兜底 —— 驱动层面的问题不止显存一种，把合成交回 CPU 就一定能画出来。
///
/// 默认不开：软件合成会让换页和磨砂掉帧，不该让所有人替少数机器买单。
fn apply_webview_compat_flag(root: &std::path::Path) {
    let on = config::read(root)
        .get("ui_compat_render")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    if !on {
        return;
    }
    const VAR: &str = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS";
    const FLAG: &str = "--disable-gpu-compositing";
    // 用户自己在环境里设过就顺着他的，不覆盖。
    let merged = match std::env::var(VAR) {
        Ok(cur) if cur.contains(FLAG) => cur,
        Ok(cur) if !cur.trim().is_empty() => format!("{cur} {FLAG}"),
        _ => FLAG.to_string(),
    };
    std::env::set_var(VAR, &merged);
    logging::shell_log!("界面兼容渲染：已开启（{merged}）");
}

/// 背景图的字节 → data URL，给界面把它画进 canvas 读像素用。
///
/// 界面只有在直接采样被 canvas 的同源策略挡下来时才会调这条，多数机器上
/// 一次都不会走到。详见 `wallpaper` 模块的说明。
#[tauri::command]
async fn wallpaper_data_url(path: String) -> Result<String, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        tauri::async_runtime::spawn_blocking(move || wallpaper::data_url(&path))
            .await
            .map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("wallpaper_data_url", error))
}

/// Opens the asset protocol to the folders this app reads media from.
///
/// asset 协议白名单：tauri.conf.json 的静态 scope 为空，全部放行
/// 在这里按运行时解析出的路径来（见 asset_scope.rs）。封面缓存、
/// 音色库、转换输出都住在这两棵树下；壁纸等用户自选路径在选择
/// 命令里单放。
fn grant_saved_paths(app: &AppHandle, root: &Path) {
    asset_scope::grant_dir(app, root);
    asset_scope::grant_dir(app, &paths::user_data(root));
    let cfg = config::read(root);
    if let Some(wp) = cfg.get("wallpaper_path").and_then(|v| v.as_str()) {
        asset_scope::grant_file(app, wp);
    }
    // 上次会话自选的输入/输出目录也要续放行。选择命令里的放行只在
    // 当次会话活着 —— 不补这笔的话，重启后语音转换列表里上次录的
    // 音频一按播放就静默 404，用户只会看到「播放失败」。
    let saved_dirs = [
        sts::LAST_INPUT,
        sts::LAST_OUTPUT,
        tts::OUT_READ,
        tts::OUT_VOICE,
    ];
    for key in saved_dirs {
        let dir = cfg.get(key).and_then(|v| v.as_str()).map(str::trim);
        if let Some(dir) = dir.filter(|dir| !dir.is_empty()) {
            asset_scope::grant_dir(app, Path::new(dir));
        }
    }
    // 训练音色的存放目录也在音色库里，封面从那里读。
    let train_out = config::train_output_dir(root);
    if !train_out.is_empty() {
        asset_scope::grant_dir(app, Path::new(&train_out));
    }
}

/// Builds the frameless main window. Headless runs keep it hidden on a blank page.
fn create_main_window(app: &mut tauri::App) -> Result<(), tauri::Error> {
    // Window URL must use the custom scheme registered above (see local_api::main_url).
    let headless = local_api::headless();
    let url = local_api::main_url();
    logging::shell_log!("window url: {url}");
    let webview_url = if headless {
        tauri::WebviewUrl::External("about:blank".parse().unwrap())
    } else {
        tauri::WebviewUrl::CustomProtocol(url.parse().expect("fabric url"))
    };
    let main_window = tauri::WebviewWindowBuilder::new(app, "main", webview_url)
        .title("RVC Fabric")
        .visible(!headless)
        .inner_size(1180.0, 780.0)
        .min_inner_size(880.0, 640.0)
        .resizable(true)
        .decorations(false)
        // Windows 上投影不走 tao 的 shadow：它会带出 1px 系统白边，投影由
        // window_watch::round_corners 经 DWM 要回来。macOS 上 shadow 就是
        // 系统原生投影，直接开。
        .shadow(cfg!(target_os = "macos"))
        .center()
        .build()?;
    browser_keys::configure(&main_window);
    // `.center()` 只认主显示器。多显示器的人主屏未必是他正在看的那
    // 块，窗口连同任务栏按钮一起去了另一块屏，这头看起来就跟没启动
    // 一样。摆到光标所在的屏上。
    if !headless {
        window_watch::place_on_active_monitor(&main_window);
    }
    // 无边框窗口默认是直角的，Win11 上跟系统其他窗口格格不入。
    window_watch::round_corners(&main_window);
    if !headless {
        window_watch::report_and_rescue(&main_window, &crate::i18n::t("s.ad667e5e16"));
    }
    Ok(())
}

/// Runs once the Tauri app exists: permissions, the main window, background services and watchdogs.
fn setup_app(app: &mut tauri::App, root: PathBuf) -> Result<(), Box<dyn std::error::Error>> {
    // Only the owning process may clean temporary engine files.
    let stats = paths::clean_temps(&root);
    paths::log_clean_stats(&crate::i18n::t("s.ebd26da421"), &root, &stats);
    // 原生对话框要认父窗口，先把句柄存下来（见 shell_extras::dialog）。
    shell_extras::remember_app(app.handle());
    grant_saved_paths(app.handle(), &root);
    create_main_window(app)?;
    local_api::start(app.handle(), root.clone()).map_err(std::io::Error::other)?;
    if let Err(error) = mobile::initialize(app.handle().clone(), root.clone()) {
        logging::shell_log!("mobile initialization: {error}");
    }

    watch_blank_window(app.handle().clone());

    watch_event_loop(app.handle().clone());

    // Regenerate configs/inuse/config.json from app_config on every
    // start. Setup ships a clean template that overwrites the installed
    // one, so without this an upgrade looks like "my devices were
    // reset" — the real settings are in User_Data and just never got
    // written back down to the engine.
    {
        config::persist_perf_caps(&root);
        let cfg = config::read(&root);
        if let Err(e) = config::sync_inuse(&root, &cfg) {
            logging::shell_log!("inuse sync failed: {e}");
        }
    }

    // 混合显卡笔记本：把界面钉在集显上，独显整张留给推理和训练。
    // 不这么做的话训练一吃满显存，WebView2 拿不到合成表面，整个
    // 窗口会变纯黑 —— 用户看到的就是「打开就卡死」。
    gpu_pref::apply_once();
    // pythonw 没窗口，全屏游戏一开，Game Mode 会把我们当后台限速。
    win_realtime::boost_current();

    // setup 末尾再清一次：中间步骤若又写下临时文件，这里兜底。
    {
        let stats = paths::clean_temps(&root);
        paths::log_clean_stats("setup", &root, &stats);
    }

    shell_extras::install_close_handler(app.handle());
    // Tray always exists: closing to tray is what keeps conversion
    // running while the window is away.
    if let Err(e) = shell_extras::install_tray(app.handle()) {
        logging::shell_log!("tray unavailable: {e}");
    }
    // Restore the saved hotkey preference.
    let want_hotkeys = config::read(&root)
        .get("hotkeys_enabled")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let _ = shell_extras::apply_hotkeys(app.handle(), want_hotkeys);

    // 变声用的设备被拔掉时通知界面，见 device_watch
    device_watch::spawn(app.handle().clone(), root.clone());

    let root_bg = root.clone();
    std::thread::spawn(move || {
        if local_api::headless() {
            return;
        }
        if paths::runtime_migration_required(&root_bg) {
            logging::shell_log!("skip worker prewarm: Runtime migration required");
        } else if paths::runtime_ready(&root_bg) {
            // 预热之前先收孤儿：上次留下的多余 worker 还占着输出设备，
            // 不收掉的话这次认领的那个发不出声。
            worker::reap_orphan_workers(&root_bg);
            // 训练 / 分离 / 合成的 python 不在 worker 台账里。上次是
            // 被强杀的话它们还活着，还攥着显存 —— 界面这边却是「空
            // 闲」，用户再点一次就是两个进程抢同一张卡。
            worker::reap_orphan_tool_pythons(&root_bg);
            let _ = worker::ensure_worker_and_devices(&root_bg, 90_000);
            // 设置里开了「提前载入音色」就顺手把权重读进显存。
            //
            // 放在设备枚举**之后**：枚举是界面第一屏就要用的，
            // 而预热只影响「点开始之后要等多久」。让预热排在前面，
            // 用户会先看到一个一直转圈的设备列表。
            if config::read(&root_bg)
                .get("prewarm_on_start")
                .and_then(|v| v.as_bool())
                .unwrap_or(false)
            {
                match worker::send_command(&root_bg, "prewarm", Map::new()) {
                    Ok(_) => logging::shell_log!("已请求提前载入音色"),
                    // 预热是额外的便利，失败不该影响任何别的事。
                    Err(e) => logging::shell_log!("提前载入音色未能开始：{e}"),
                }
            }
        } else {
            logging::shell_log!("skip worker prewarm: Runtime not ready");
        }
    });
    Ok(())
}

// A blank window is the one failure the user cannot describe and we
// cannot see. If the UI never reports back, say so in the log with
// everything needed to tell "assets missing" from "script threw".
//
// The window state goes in unconditionally, not just on failure:
// "界面已挂载" plus "看不见窗口" is a real combination — the HWND
// exists and WebView2 is painting into it, it is just somewhere the
// user cannot see. Guessing between "no window" and "window off
// screen" from the outside is impossible, so let the window say.
fn watch_blank_window(h: AppHandle) {
    std::thread::spawn(move || {
        std::thread::sleep(std::time::Duration::from_secs(12));
        if !ui_assets::ui_reported_ready() {
            logging::shell_log!(
                "警告：12 秒内界面没有挂载（白屏）。UI 来源 {} · 已处理 {} 个资源请求 · 404 {} 次",
                ui_assets::source_label(),
                ui_assets::served_count(),
                ui_assets::not_found_count(),
            );
            let _ = h.emit("app://ui-stalled", ());
        }
        if let Some(w) = h.get_webview_window("main") {
            // 只记录，不动窗口 —— 除非界面根本没挂起来。
            //
            // 这条 12 秒后的体检本来是给白屏用的：窗口在、但用户
            // 看不见，救回来。可它以前无条件执行，而救援里含
            // `show()` —— 用户在这 12 秒里点 X 选了「最小化到托盘」，
            // 12 秒一到窗口自己又蹦出来。用户报的「已经最小化的主界面
            // 跳出」就是这个。
            //
            // 界面报到了就说明它活着、看得见，用户把它收哪儿是他的事。
            window_watch::report(&w, &crate::i18n::t("s.6c0434f6f2"));
            if !local_api::headless() && !ui_assets::ui_reported_ready() {
                window_watch::rescue(&w);
            }
        }
    });
}

// "打开就未响应" is the one report that carries no information: the
// window is frozen, so the UI cannot say anything and neither can
// any command it would have called. Ping the event loop from a
// plain thread instead. If these lines are absent from a log that
// ends mid-session, the loop stopped pumping and the cause is on
// the Rust side; if they keep appearing, the shell is alive and the
// webview is what wedged. Either way the next report starts from a
// fact instead of a guess.
fn watch_event_loop(h: AppHandle) {
    std::thread::spawn(move || {
        let mut stalled = false;
        loop {
            std::thread::sleep(std::time::Duration::from_secs(15));
            let (tx, rx) = std::sync::mpsc::channel();
            if h.run_on_main_thread(move || {
                let _ = tx.send(());
            })
            .is_err()
            {
                return; // app is shutting down
            }
            let ok = rx.recv_timeout(std::time::Duration::from_secs(10)).is_ok();
            if !ok && !stalled {
                logging::shell_log!(crate::i18n::t("s.03b08ed8b0"));
                stalled = true;
            } else if ok && stalled {
                logging::shell_log!(crate::i18n::t("s.4df93f64ef"));
                stalled = false;
            }
        }
    });
}

pub fn run() {
    let mut args = std::env::args();
    while let Some(arg) = args.next() {
        if arg == "--product-root" {
            if let Some(path) = args.next() {
                std::env::set_var("TM_VOICE_ROOT", path);
            }
        }
    }
    if std::env::args().any(|arg| arg == "--print-api-manifest") {
        println!(
            "{}",
            serde_json::to_string_pretty(&local_api::manifest()).expect("manifest")
        );
        return;
    }
    if std::env::args().any(|arg| arg == "--register-api") {
        let record = trm_app_protocol::discovery::Installation::new(
            local_api::manifest(),
            std::env::current_exe().expect("executable"),
            std::env::var("TM_VOICE_ROOT")
                .map(std::path::PathBuf::from)
                .unwrap_or_else(|_| paths::product_root()),
            ui_assets::external_dir(),
        );
        record.register().expect("register installation");
        return;
    }
    let mut context = tauri::generate_context!();
    let identity = trm_app_protocol::discovery::Installation::new(
        local_api::manifest(),
        std::env::current_exe().expect("executable"),
        paths::product_root(),
        None,
    );
    context.config_mut().identifier =
        format!("{}.{}", context.config().identifier, identity.install_id);
    let root = paths::product_root();
    // Before anything else: a release build has no console, so without this the
    // rest of these lines would go nowhere.
    logging::init(&root);
    i18n::init_from_config(&root);
    // pid 在横幅里，是因为 shell.log 是跨启动追加的：报告「进程还在但看不见
    // 窗口」时，得先能确认手上这段日志和任务管理器里那个进程是同一次运行。
    logging::shell_log!(
        "=== RVC Fabric {} 启动（pid {}）===",
        update::APP_VERSION,
        std::process::id()
    );
    logging::shell_log!("product root: {}", root.display());
    logging::shell_log!("runtime_ready={}", paths::runtime_ready(&root));
    logging::shell_log!(
        "exe: {}",
        std::env::current_exe()
            .map(|p| p.display().to_string())
            .unwrap_or_else(|e| format!("<unknown: {e}>"))
    );
    logging::shell_log!("UI source: {}", ui_assets::source_label());

    // 必须在建窗之前：WebView2 只在第一个 webview 创建时读这个环境变量。
    apply_webview_compat_flag(&root);

    tauri::Builder::default()
        // 必须是第一个：插件在第二个进程里做的事就是把命令行递给已经在跑的那个，
        // 然后自己 exit，越早越好，别让它先把窗口和 worker 建起来。
        //
        // 多开的代价不是「多占一份内存」：两个进程会抢同一块显卡、同一个输入
        // 设备，还会同时往 runtime_control/status.json 和 configs/inuse/config.json
        // 里写 —— 后者是共享状态，谁最后写谁赢，另一边的设置就这么没了。
        //
        // 第二个进程在插件里直接退出，它自己的日志只会留下一行启动横幅然后没有
        // 下文，看起来很像白屏。真正的说明在这里由第一个进程写出来。
        .plugin(tauri_plugin_single_instance::init(|app, argv, cwd| {
            if argv.iter().any(|arg| arg == "--headless") {
                return;
            }
            logging::shell_log!("检测到重复启动（argv={argv:?} cwd={cwd}），聚焦现有窗口");
            if app.get_webview_window("main").is_none() {
                return;
            }
            // rescue 的注释写着「只在有理由相信窗口不见了不是用户的意思时调用」。
            // 用户刚刚又点了一次图标，那就是他要看到这扇窗 —— 关到托盘里、最小化
            // 了、被拖到屏幕外，这里都该拉回来。
            local_api::show_window(app);
        }))
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .plugin(tauri_plugin_updater::Builder::new().build())
        // OTA strategy A: serve the UI through fabric:// so the frontend/ dir
        // next to the exe can replace the shipped UI without a new exe.
        .register_uri_scheme_protocol(ui_assets::SCHEME, |ctx, req| {
            ui_assets::serve(ctx.app_handle(), req)
        })
        .manage(Mutex::new(AppState { root: root.clone() }))
        .invoke_handler(tauri::generate_handler![
            diagnostic_navigate,
            diagnostic_system_settings,
            audio_edit::audio_trim,
            audio_edit::audio_cut,
            audio_library::audio_library_get,
            audio_library::audio_library_pick,
            audio_library::audio_library_pick_replacement,
            audio_library::audio_library_import,
            audio_library::audio_library_refresh,
            audio_library::audio_library_scan_cancel,
            audio_library::audio_library_relink_source,
            audio_library::audio_library_relink_asset,
            audio_library::audio_library_set_number,
            audio_library::audio_library_set_loop,
            audio_library::audio_library_rename_entry,
            audio_library::audio_library_add_clip,
            audio_library::audio_library_set_range,
            audio_library::audio_library_exclude,
            audio_library::audio_library_restore,
            audio_library::audio_library_remove_source,
            audio_library::audio_library_grant_asset,
            audio_library::audio_library_export,
            audio_library::audio_library_export_cancel,
            audio_preview::audio_preview_devices,
            audio_preview::audio_preview_start,
            audio_preview::audio_preview_status,
            audio_preview::audio_preview_pause,
            audio_preview::audio_preview_stop,
            audio_voice::audio_voice_start,
            audio_voice::audio_voice_status,
            audio_voice::audio_voice_instances,
            audio_voice::audio_voice_pause,
            audio_voice::audio_voice_replay,
            audio_voice::audio_voice_seek,
            audio_voice::audio_voice_loop,
            audio_voice::audio_voice_monitor_set,
            audio_voice::audio_voice_stop_instance,
            audio_voice::audio_voice_stop,
            audio_voice::audio_voice_volume_get,
            audio_voice::audio_voice_volume_adjust,
            audio_voice::audio_voice_volume_set,
            audio_voice::audio_voice_volume_toggle,
            audio_waveform::audio_waveform_get,
            audio_waveform::audio_waveform_cancel,
            audio_recovery::audio_recover,
            voices::voices_export_model,
            wallpaper_data_url,
            tools_open,
            overlay_audio_layout,
            tools_open_help,
            tools_open_audio,
            shell_version,
            ui_ready,
            ui_log,
            log_path,
            legacy_open_panel,
            legacy_open_webui,
            plaza_fetch,
            plaza_dismiss,
            plaza_mark_seen,
            open_external,
            config_get,
            config_describe,
            config_set,
            autostart_get,
            autostart_set,
            cover_resolve_many,
            i18n_set_locale,
            i18n_get_locale,
            pick_wallpaper,
            update_check,
            update_apply,
            update_app,
            hotkeys_apply,
            legacy_hotkey_set,
            legacy_hotkeys_status,
            audio_hotkeys_get,
            audio_hotkeys_status,
            audio_hotkeys_set,
            audio_hotkey_run,
            diagnostics_build,
            diagnostics_self_check,
            link_check,
            onboarding_status,
            open_sound_settings,
            known_issues_check,
            train_scan_dataset,
            train_reset_stages,
            train_inspect_dataset,
            train_cleanup_scan,
            train_cleanup_apply,
            storage_usage,
            diagnostics_preview,
            diagnostics_summary_text,
            api_mcp_path,
            cache_status,
            cache_clear,
            storage_clean,
            consult_build,
            consult_state,
            consult_record_start,
            consult_record_stop,
            voice_iso_state,
            voice_iso_record_start,
            voice_iso_record_stop,
            consult_clear,
            reveal_user_dir,
            telemetry_tick,
            close_finish,
            assets_status,
            assets_ensure_engine_core,
            assets_cancel_engine_core,
            assets_ensure_audio_tools,
            assets_ensure_vbcable,
            tearing_step,
            tearing_reset,
            vcredist_installed,
            assets_ensure_vcredist,
            vcredist_install,
            assets_install_vbcable,
            assets_uninstall_vbcable,
            product_root,
            engine_status,
            engine_ensure,
            engine_start_worker,
            engine_start_vc,
            mobile::mobile_status,
            mobile::mobile_pairing,
            mobile::mobile_action,
            engine_stop_vc,
            engine_force_kill,
            engine_set_hot,
            dsp_activate,
            dsp_deactivate,
            engine_swap_model,
            engine_list_devices,
            provision_status,
            runtime_migration_status,
            runtime_migration_start,
            provision_start,
            provision_cancel,
            voices_list,
            voices_select,
            model_versions_list,
            model_version_apply,
            voices_clear,
            voices_current,
            voices_index_list,
            voices_index_use,
            voices_index_bind,
            voices_index_unbind,
            voices_profiles_list,
            voices_profile_use,
            voices_profile_save,
            voices_profile_delete,
            voices_profile_import,
            voices_profile_export,
            voices_import,
            voices_delete,
            voices_rename,
            voices_pick_cover,
            voices_cover_data_url,
            voices_set_cover,
            voices_reset_cover,
            voices_promote,
            voices_open_dir,
            store_catalog,
            community_links,
            community_install_voice,
            community_account::community_account_status,
            community_account::community_account_author_profile,
            community_account::community_account_sign_in,
            community_account::community_account_sign_out,
            community_publish::community_publication,
            publication_packs::publication_read_packs,
            publication_packs::publication_read_manifest,
            publication_packs::publication_export_packs,
            store_install,
            store_cancel,
            store_staged,
            store_reveal_staged,
            store_discard_staged,
            store_install_staged,
            separate_status,
            separate_pick,
            separate_start,
            separate_cancel,
            separate_reveal,
            tools_open_downloads,
            dsp_presets,
            dsp_effects,
            dsp_preset_save,
            dsp_preset_delete,
            sts_status,
            sts_pick_input,
            sts_pick_output,
            tts_pick_output,
            tts_reset_output,
            sts_list_input,
            sts_delete_input,
            sts_rename_input,
            sts_sources_scan,
            sts_sources_scan_cancel,
            sts_sources_add,
            sts_sources_remove,
            sts_sources_set_recursive,
            sts_sources_exclude,
            sts_sources_restore,
            sts_sources_clear,
            sts_sources_delete,
            sts_sources_rename,
            sts_snapshot,
            sts_reveal_input,
            sts_default_input,
            sts_pick_record_dir,
            install_on_hdd,
            sts_record_start,
            sts_record_stop,
            mic_test_start,
            mic_test_stop,
            sts_start,
            sts_cancel,
            sts_reveal,
            tts_status,
            tts_speak,
            voice_audition,
            tts_cancel,
            tts_reveal,
            extra_list,
            extra_download,
            extra_cancel,
            extra_remove,
            train_status,
            train_pick_dataset,
            train_start,
            train_queue_list,
            train_queue_add,
            train_queue_action,
            train_pick_output_dir,
            train_output_dir,
            train_cancel,
            ckpt_pick,
            ckpt_run,
            ckpt_cancel,
        ])
        .setup(move |app| setup_app(app, root))
        .build(context)
        .expect("error while running RVC Fabric")
        .run(|app, event| {
            // 退出时再清一遍，把本会话分离/下载留下的中间文件收掉。
            if let tauri::RunEvent::Exit = event {
                mobile::shutdown();
                if let Some(api) = app.try_state::<std::sync::Arc<trm_app_protocol::Service>>() {
                    api.remove_running_record();
                }
                audio_preview::audio_preview_stop();
                audio_voice::audio_voice_stop();
                audio_waveform::cancel_all();
                audio_library::stop_scan_on_exit();
                audio_library::stop_export_on_exit();
                if let Ok(g) = app.state::<Mutex<AppState>>().lock() {
                    sts::release_resident();
                    worker::kill_known_workers(&g.root);
                    worker::kill_runtime_pythons(&g.root, false);
                    let stats = paths::clean_temps(&g.root);
                    paths::log_clean_stats(&crate::i18n::t("s.feecb1e6ad"), &g.root, &stats);
                }
            }
        });
}

#[tauri::command]
fn diagnostic_navigate(
    app: AppHandle,
    destination: String,
) -> Result<(), diagnostics::CommandError> {
    let result = (|| -> Result<(), String> {
        if !matches!(destination.as_str(), "runtime" | "devices" | "community") {
            return Err(i18n::t("s.unsupportedDiagDest"));
        }
        let main = app
            .get_webview_window("main")
            .ok_or_else(|| i18n::t("s.toolMainWindowGone"))?;
        main.unminimize().map_err(|e| e.to_string())?;
        main.show().map_err(|e| e.to_string())?;
        main.set_focus().map_err(|e| e.to_string())?;
        main.emit("diagnostic-navigate", json!({"destination": destination}))
            .map_err(|e| e.to_string())
    })();
    result.map_err(|e| diagnostics::command_error("diagnostic_navigate", e))
}

#[tauri::command]
fn diagnostic_system_settings(kind: String) -> Result<(), diagnostics::CommandError> {
    let result = (|| -> Result<(), String> {
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            let system = std::env::var_os("SystemRoot").ok_or("SystemRoot missing")?;
            let system = PathBuf::from(system).join("System32");
            let mut command = match kind.as_str() {
                "performance" => {
                    std::process::Command::new(system.join("SystemPropertiesPerformance.exe"))
                }
                "storage" => {
                    let mut command = std::process::Command::new(system.join("cmd.exe"));
                    command.args(["/c", "start", "", "ms-settings:storagesense"]);
                    command
                }
                _ => return Err(i18n::t("s.unsupportedSystemAction")),
            };
            command
                .creation_flags(0x0800_0000)
                .spawn()
                .map(|_| ())
                .map_err(|e| e.to_string())
        }
        #[cfg(not(windows))]
        {
            let _ = kind;
            Err(i18n::t("s.vcrWindowsOnly"))
        }
    })();
    result.map_err(|e| diagnostics::command_error("diagnostic_system_settings", e))
}
