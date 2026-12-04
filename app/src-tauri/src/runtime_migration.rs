//! One-time migration from the pre-1.6 root `Runtime/` tree.
//!
//! Migration is deliberately a move, not a download. The old tree stays in
//! place until the destination is ready, and the operation is idempotent so a
//! later version can recover from a process stopping between the move and the
//! config write.

use std::fs;
use std::path::Path;
use std::time::Duration;

use serde_json::{json, Value};
use tauri::AppHandle;

use crate::{config, paths, provision, worker};

fn package_meta(root: &Path) -> Value {
    let mut candidates = vec![paths::package_meta_path(root)];
    if let Some(path) = paths::development_package_meta_path(root) {
        candidates.push(path);
    }
    candidates
        .into_iter()
        .find_map(|path| {
            fs::read_to_string(path)
                .ok()
                .and_then(|text| serde_json::from_str(&text).ok())
        })
        .unwrap_or_else(|| json!({}))
}

fn metadata_variant(root: &Path) -> Option<String> {
    let meta = package_meta(root);
    meta.get("variant")
        .or_else(|| meta.get("runtime_variant"))
        .or_else(|| meta.get("label"))
        .and_then(|value| value.as_str())
        .and_then(paths::normalize_runtime_variant)
        .map(str::to_string)
}

fn metadata_label(root: &Path) -> String {
    let meta = package_meta(root);
    if let Some(label) = meta
        .get("label")
        .and_then(|value| value.as_str())
        .filter(|value| !value.trim().is_empty())
    {
        return label.to_string();
    }
    metadata_variant(root).unwrap_or_else(|| "nvidia".to_string())
}

fn metadata_version(root: &Path) -> String {
    package_meta(root)
        .get("runtime_version")
        .and_then(|value| value.as_str())
        .unwrap_or("")
        .trim()
        .to_string()
}

fn variant_options() -> Vec<Value> {
    [
        ("nvidia", crate::i18n::t("runtimeMigration.nvidia")),
        ("nvidia50", crate::i18n::t("runtimeMigration.nvidia50")),
        ("amd", crate::i18n::t("runtimeMigration.amd")),
    ]
    .into_iter()
    .map(|(id, label)| json!({ "id": id, "label": label }))
    .collect()
}

pub fn status(root: &Path) -> Value {
    let required = paths::runtime_migration_required(root);
    let legacy = paths::legacy_runtime_dir(root).is_some();
    let managed = paths::managed_runtime_variants(root);
    let variant = metadata_variant(root);
    let needs_variant = required
        && if legacy {
            variant.is_none()
        } else {
            managed.len() != 1
        };

    json!({
        "required": required,
        "needs_variant": needs_variant,
        "variant": variant,
        "version": metadata_version(root),
        "active_variant": paths::active_runtime_variant(root),
        "managed_variants": managed,
        "options": variant_options(),
    })
}

fn emit(app: &AppHandle, phase: &str, message: String, percent: u8) {
    let _ = crate::diagnostics::emit(
        &app,
        "runtime-migration-progress",
        json!({
            "phase": phase,
            "percent": percent,
            "message": message,
        }),
    );
}

/// Move the old Runtime tree into the selected managed variant directory.
pub fn run(
    app: AppHandle,
    root: &Path,
    requested_variant: Option<String>,
) -> Result<Value, String> {
    if !paths::runtime_migration_required(root) {
        emit(&app, "done", crate::i18n::t("runtimeMigration.done"), 100);
        return Ok(json!({ "ok": true, "migrated": false }));
    }

    // 迁移和运行时下载都会搬动 Runtimes/ 下的目录树，同一时刻只能有一个
    // 在动 —— 共用 provision 的忙位，重叠时后者直接报错而不是互相覆盖。
    let _op_guard = provision::try_begin()?;

    let legacy = paths::legacy_runtime_dir(root);
    let known_variant = metadata_variant(root);
    let managed = paths::managed_runtime_variants(root);
    let requested = requested_variant
        .as_deref()
        .and_then(paths::normalize_runtime_variant)
        .map(str::to_string);
    let selected = requested
        .or(known_variant)
        .or_else(|| (managed.len() == 1).then(|| managed[0].clone()))
        .ok_or_else(|| crate::i18n::t("runtimeMigration.selectVariant"))?;

    if worker::is_worker_alive(root) {
        // 迁移窗盖住整页，用户没法先去停引擎。这里自己停，再等句柄放开，
        // 否则 rename Runtime 会「文件正在使用」，窗口就卡在报错上。
        let _ = worker::stop_vc(root, true);
        std::thread::sleep(Duration::from_millis(400));
        if worker::is_worker_alive(root) {
            return Err(crate::i18n::t("runtimeMigration.stopEngine"));
        }
    }

    let target = paths::runtime_variant_dir(root, &selected);
    if target.exists() {
        if !paths::runtime_variant_ready(root, &selected) {
            return Err(crate::i18n::te(
                "runtimeMigration.targetExists",
                &(target.display()),
            ));
        }
        provision::activate_runtime(root, &selected)?;
        emit(&app, "done", crate::i18n::t("runtimeMigration.done"), 100);
        return Ok(json!({
            "ok": true,
            "migrated": false,
            "variant": selected,
        }));
    }

    let source = legacy.ok_or_else(|| crate::i18n::t("runtimeMigration.notFound"))?;
    emit(
        &app,
        "prepare",
        crate::i18n::t("runtimeMigration.prepare"),
        10,
    );
    fs::create_dir_all(paths::runtimes_dir(root)).map_err(|e| e.to_string())?;
    emit(&app, "move", crate::i18n::t("runtimeMigration.moving"), 45);
    fs::rename(&source, &target).map_err(|e| {
        crate::i18n::tn(
            "s.90e6bba99d",
            &[&format!(
                "{} -> {}: {e}",
                source.display(),
                target.display()
            )],
        )
    })?;

    emit(
        &app,
        "verify",
        crate::i18n::t("runtimeMigration.verifying"),
        75,
    );
    if !paths::runtime_tree_ready(&target) {
        let _ = fs::rename(&target, &source);
        return Err(crate::i18n::t("runtimeMigration.verifyFailed"));
    }

    let label = metadata_label(root);
    let version = metadata_version(root);
    if let Err(error) = provision::write_runtime_meta_at(&target, &selected, &label, &version) {
        let _ = fs::rename(&target, &source);
        return Err(error);
    }
    config::set_runtime_variant(root, &selected)?;
    // Keep the existing root metadata as a compatibility mirror. It is not
    // used to choose the active tree once runtime_variant has been written.
    provision::write_package_meta(root, &selected, &label, &version)?;

    emit(&app, "done", crate::i18n::t("runtimeMigration.done"), 100);
    Ok(json!({
        "ok": true,
        "migrated": true,
        "variant": selected,
        "version": version,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_the_runtime_variant_from_package_metadata() {
        let root = crate::testutil::scratch("runtime-migration-meta");
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        fs::write(paths::package_meta_path(&root), r#"{"variant":"nvidia"}"#).unwrap();
        assert_eq!(metadata_variant(&root).as_deref(), Some("nvidia"));
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn falls_back_to_a_plain_variant_label() {
        let root = crate::testutil::scratch("runtime-migration-label");
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        fs::write(paths::package_meta_path(&root), r#"{"label":"amd"}"#).unwrap();
        assert_eq!(metadata_variant(&root).as_deref(), Some("amd"));
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn reads_source_metadata_for_a_tauri_dev_staging_root() {
        let base = crate::testutil::scratch("runtime-migration-dev-meta");
        let _ = fs::remove_dir_all(&base);
        let repo = base.join("repo");
        let root = repo
            .join("app")
            .join("src-tauri")
            .join("target")
            .join("debug");
        fs::create_dir_all(&root).unwrap();
        fs::create_dir_all(repo.join(".git")).unwrap();
        fs::write(
            repo.join("app").join("src-tauri").join("Cargo.toml"),
            b"[package]",
        )
        .unwrap();
        fs::write(repo.join("package_meta.json"), r#"{"variant":"nvidia50"}"#).unwrap();

        assert_eq!(metadata_variant(&root).as_deref(), Some("nvidia50"));
        let _ = fs::remove_dir_all(&base);
    }
}
