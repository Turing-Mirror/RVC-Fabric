//! Software announcements published through the Community service.
//!
//! The service returns every live announcement of this product; the version
//! range is checked here, so the public list stays one cache entry per product.

use std::path::Path;

use serde_json::{json, Value};

use crate::update::compare_versions;

fn in_range(item: &Value, version: &str) -> bool {
    let bound = |key: &str| item[key].as_str().filter(|v| !v.is_empty());
    let above_min = bound("minVersion").is_none_or(|min| compare_versions(version, min) >= 0);
    let below_max = bound("maxVersion").is_none_or(|max| compare_versions(version, max) <= 0);
    above_min && below_max
}

fn visible(list: &Value, version: &str) -> Vec<Value> {
    list["items"]
        .as_array()
        .map(|items| items.iter().filter(|item| in_range(item, version)).cloned().collect())
        .unwrap_or_default()
}

pub fn fetch(root: &Path) -> Result<Value, String> {
    let list = crate::community_catalog::public_list("announcements")?;
    Ok(json!({
        "items": visible(&list, &crate::update::effective_version()),
        "seen": crate::config::seen_announcements(root),
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ids(list: &Value, version: &str) -> Vec<String> {
        visible(list, version)
            .iter()
            .map(|item| item["id"].as_str().unwrap_or_default().to_string())
            .collect()
    }

    #[test]
    fn version_range_is_inclusive_and_either_end_is_optional() {
        let list = json!({"items": [
            {"id": "all", "minVersion": null, "maxVersion": null},
            {"id": "old", "maxVersion": "1.9.3"},
            {"id": "new", "minVersion": "1.9.4"},
            {"id": "band", "minVersion": "1.9.0", "maxVersion": "1.9.3"},
        ]});
        assert_eq!(ids(&list, "1.8.9"), ["all", "old"]);
        assert_eq!(ids(&list, "1.9.3"), ["all", "old", "band"]);
        assert_eq!(ids(&list, "1.9.4"), ["all", "new"]);
    }

    #[test]
    fn a_malformed_list_shows_nothing() {
        assert!(visible(&json!({"items": "x"}), "1.9.4").is_empty());
        assert!(visible(&json!({}), "1.9.4").is_empty());
    }
}
