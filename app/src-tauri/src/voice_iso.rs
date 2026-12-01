//! 仅本人声音：录制本人的声音样本，供引擎只把本人的声音送进变声。
//!
//! 样本固定存放在 `<用户数据>/voice_isolation/sample.wav`，引擎从同一位置读取。
//! 模型文件在 `assets/voice_isolation/`。录音借用语音转换的录音器，使用设置里的
//! 输入设备，因此样本和实时变声听到的是同一支麦克风。

use std::path::{Path, PathBuf};

use serde_json::{json, Map, Value};
use tauri::AppHandle;

use crate::paths;

/// 样本最长录制时长，到时自动停止。
pub const SAMPLE_MAX_SEC: u64 = 8;
/// 样本最短有效时长。模型取样本中最响的 3 秒，留出余量。
pub const SAMPLE_MIN_SEC: f64 = 4.0;
/// 引擎需要的模型文件。
pub const MODEL_FILES: &[&str] = &["enroll.onnx", "chunk_int8.onnx", "speaker.onnx"];

pub fn dir(root: &Path) -> PathBuf {
    paths::user_data(root).join("voice_isolation")
}

pub fn sample_path(root: &Path) -> PathBuf {
    dir(root).join("sample.wav")
}

pub fn model_dir(root: &Path) -> PathBuf {
    root.join("assets").join("voice_isolation")
}

pub fn models_ready(root: &Path) -> bool {
    let d = model_dir(root);
    MODEL_FILES.iter().all(|f| d.join(f).is_file())
}

/// 界面需要知道的状态：样本是否已录、模型是否就绪。
pub fn state(root: &Path) -> Value {
    json!({
        "recorded": sample_path(root).is_file(),
        "models": models_ready(root),
    })
}

/// 录制样本。阻塞到自动停止或用户停止。成功后替换旧样本，并通知正在运行的引擎重新读取。
pub fn record(app: &AppHandle, root: &Path) -> Result<Value, String> {
    let raw = dir(root).join("raw");
    let _ = std::fs::remove_dir_all(&raw);
    std::fs::create_dir_all(&raw).map_err(|e| e.to_string())?;
    let opts = crate::sts::RecordOpts {
        max_sec: SAMPLE_MAX_SEC,
        remember: false,
    };
    let out = crate::sts::record_with(app, root, &raw.to_string_lossy(), opts);
    let result = out.and_then(|v| keep_sample(root, &v));
    let _ = std::fs::remove_dir_all(&raw);
    result?;
    reload_engine(root);
    Ok(state(root))
}

/// 录音结果合格时替换旧样本；太短或被取消时保留旧样本。
fn keep_sample(root: &Path, rec: &Value) -> Result<(), String> {
    let file = rec.get("file").and_then(|x| x.as_str()).unwrap_or("");
    if file.is_empty() {
        return Ok(());
    }
    let sec = rec.get("sec").and_then(|x| x.as_f64()).unwrap_or(0.0);
    if sec < SAMPLE_MIN_SEC {
        return Err(crate::i18n::t("voiceIso.tooShort"));
    }
    let dest = sample_path(root);
    let _ = std::fs::remove_file(&dest);
    std::fs::rename(file, &dest)
        .or_else(|_| std::fs::copy(file, &dest).map(|_| ()))
        .map_err(|e| e.to_string())
}

/// 引擎在运行时，让它重新读取样本。引擎没在运行时，下次开启自然读到新样本。
fn reload_engine(root: &Path) {
    let mut payload = Map::new();
    payload.insert("voice_iso_reload".into(), json!(true));
    let _ = crate::worker::set_hot(root, payload);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmp_root() -> PathBuf {
        let p = std::env::temp_dir().join(format!(
            "tm_voice_iso_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(p.join("User_Data")).unwrap();
        p
    }

    #[test]
    fn state_reports_missing_sample_and_models() {
        let root = tmp_root();
        let s = state(&root);
        assert_eq!(s["recorded"], json!(false));
        assert_eq!(s["models"], json!(false));
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn short_recording_keeps_old_sample() {
        let root = tmp_root();
        std::fs::create_dir_all(dir(&root)).unwrap();
        std::fs::write(sample_path(&root), b"old").unwrap();
        let rec = dir(&root).join("rec.wav");
        std::fs::write(&rec, b"new").unwrap();
        let v = json!({ "file": rec.to_string_lossy(), "sec": 2.0 });
        assert!(keep_sample(&root, &v).is_err());
        assert_eq!(std::fs::read(sample_path(&root)).unwrap(), b"old");
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn valid_recording_replaces_sample() {
        let root = tmp_root();
        std::fs::create_dir_all(dir(&root)).unwrap();
        std::fs::write(sample_path(&root), b"old").unwrap();
        let rec = dir(&root).join("rec.wav");
        std::fs::write(&rec, b"new").unwrap();
        let v = json!({ "file": rec.to_string_lossy(), "sec": 6.0 });
        keep_sample(&root, &v).unwrap();
        assert_eq!(std::fs::read(sample_path(&root)).unwrap(), b"new");
        assert!(!rec.exists());
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn cancelled_recording_changes_nothing() {
        let root = tmp_root();
        let v = json!({ "file": "", "sec": 0, "cancelled": true });
        keep_sample(&root, &v).unwrap();
        assert!(!sample_path(&root).exists());
        let _ = std::fs::remove_dir_all(root);
    }
}
