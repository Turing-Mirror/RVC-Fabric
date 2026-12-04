use crate::voices;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::Path;

pub fn id(path: &str) -> String {
    hex::encode(Sha256::digest(path.as_bytes()))[..24].into()
}
/// Installed voices the phone can pick, each with a stable id and its presets.
pub fn models(root: &Path) -> Vec<Value> {
    let models = voices::list_voices(root)["models"]
        .as_array()
        .cloned()
        .unwrap_or_default();
    models
        .into_iter()
        .filter(|v| !v["missing"].as_bool().unwrap_or(false) && v["path"].as_str().is_some())
        .map(|mut v| {
            v["id"] = json!(id(v["path"].as_str().unwrap()));
            v["profiles"] = profiles(root, v["dir"].as_str().unwrap_or(""));
            v
        })
        .collect()
}

/// A voice's presets. The unnamed default preset is listed as `__default__`.
fn profiles(root: &Path, dir: &str) -> Value {
    let listed = voices::list_profiles(root, dir).unwrap_or_else(|_| json!({}));
    let Some(rows) = listed["items"].as_array() else {
        return json!([{ "id": "__default__", "name": "Default" }]);
    };
    let profiles: Vec<Value> = rows
        .iter()
        .map(|p| {
            let id = match p["id"].as_str() {
                Some("") => "__default__",
                other => other.unwrap_or(""),
            };
            json!({ "id": id, "name": p["name"] })
        })
        .collect();
    json!(profiles)
}
pub fn public(models: &[Value]) -> Value {
    json!(models
        .iter()
        .map(|m| json!({"id":m["id"],"name":m["name"],"profiles":m["profiles"]}))
        .collect::<Vec<_>>())
}
