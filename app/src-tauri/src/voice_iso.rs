//! 仅本人声音：检查近场模型是否就绪。
//!
//! 模型文件位于 `assets/voice_isolation/nearfield_v5.onnx`。

use std::path::{Path, PathBuf};

use serde_json::{json, Value};

/// 引擎需要的模型文件。
pub const MODEL_FILES: &[&str] = &["nearfield_v5.onnx"];

pub fn model_dir(root: &Path) -> PathBuf {
    root.join("assets").join("voice_isolation")
}

pub fn models_ready(root: &Path) -> bool {
    let d = model_dir(root);
    MODEL_FILES.iter().all(|f| d.join(f).is_file())
}

/// 界面需要知道的状态：模型是否就绪。
pub fn state(root: &Path) -> Value {
    json!({
        "models": models_ready(root),
    })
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
        std::fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn state_reports_model_readiness() {
        let root = tmp_root();
        assert_eq!(state(&root)["models"], json!(false));
        let d = model_dir(&root);
        std::fs::create_dir_all(&d).unwrap();
        std::fs::write(d.join("nearfield_v5.onnx"), b"onnx").unwrap();
        assert_eq!(state(&root)["models"], json!(true));
        let _ = std::fs::remove_dir_all(root);
    }
}
