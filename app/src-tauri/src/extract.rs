//! Path-safe Runtime tar extract (mirrors launcher.runtime_provision._extract_tar).

use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use flate2::read::GzDecoder;
use tar::Archive;

/// Counts bytes pulled off the archive so the caller can show progress.
///
/// The Runtime tar is several GB and the gate used to sit on a single
/// 「解压 Runtime…」 line for minutes with a bar that never moved — from the
/// user's side indistinguishable from a hang. Counting the *archive* bytes is
/// the right measure: it is exact for a plain tar and still monotonic for a
/// gzip one, where it tracks how far into the file we have read.
struct CountingReader<R> {
    inner: R,
    read: Arc<AtomicU64>,
}

impl<R: Read> Read for CountingReader<R> {
    fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
        let n = self.inner.read(buf)?;
        self.read.fetch_add(n as u64, Ordering::Relaxed);
        Ok(n)
    }
}

/// Reject a member whose path would land outside `dest_root`.
///
/// Traversal safety only — it says nothing about whether the entry is *wanted*.
/// Those two questions used to be one function, and the answer for "not wanted"
/// (`Ok(false)`) was read by `extract_zip` as "unsafe", so every zip whose paths
/// did not mention `runtime/` was refused outright. That broke the engine-core
/// pack, the VB-Cable pack and every UI patch — three unrelated features, one
/// overloaded return value.
fn check_path_safety(name: &str) -> Result<(), String> {
    let name = name.replace('\\', "/");
    let name = name.trim_start_matches('/');
    if name.is_empty() {
        return Err(crate::i18n::t("s.70f6a74f68").into());
    }
    if name.len() > 1 && name.as_bytes().get(1) == Some(&b':') {
        return Err(crate::i18n::te("s.099b711760", &(name)));
    }
    for c in Path::new(name).components() {
        use std::path::Component;
        match c {
            Component::Normal(_) | Component::CurDir => {}
            Component::ParentDir => return Err(crate::i18n::te("s.7801d82550", &(name))),
            _ => return Err(crate::i18n::te("s.38ad9afc9b", &(name))),
        }
    }
    Ok(())
}

/// Is this tar member part of the Runtime tree we actually want?
///
/// The Runtime tarballs carry build scratch alongside `Runtime/`; anything
/// outside it is skipped rather than treated as an error.
fn is_runtime_member(name: &str) -> bool {
    let name = name.replace('\\', "/");
    let name = name.trim_start_matches('/');
    let lower = name.to_ascii_lowercase();
    let top = lower.split('/').next().unwrap_or("");
    if top == "runtime" || top == "." {
        return true;
    }
    // A single wrapper folder, or a loose top-level file, may hold the tree.
    if !name.contains('/') {
        return true;
    }
    lower.split('/').any(|p| p == "runtime")
}

fn open_archive(
    path: &Path,
    counter: Arc<AtomicU64>,
) -> Result<Archive<Box<dyn Read + Send>>, String> {
    let f = fs::File::open(path).map_err(|e| crate::i18n::te("s.9f44b201ee", &(e)))?;
    let f = CountingReader {
        inner: f,
        read: counter,
    };
    let name = path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    if name.ends_with(".tar.gz") || name.ends_with(".tgz") {
        let dec = GzDecoder::new(f);
        Ok(Archive::new(Box::new(dec) as Box<dyn Read + Send>))
    } else {
        Ok(Archive::new(Box::new(f) as Box<dyn Read + Send>))
    }
}

fn find_python_exe(dir: &Path) -> Option<PathBuf> {
    fn walk(d: &Path, depth: u32) -> Option<PathBuf> {
        if depth > 6 {
            return None;
        }
        let rd = fs::read_dir(d).ok()?;
        for ent in rd.flatten() {
            let p = ent.path();
            if p.is_file() {
                if p.file_name().and_then(|s| s.to_str()) == Some("python.exe") {
                    return Some(p);
                }
            } else if p.is_dir() {
                if let Some(f) = walk(&p, depth + 1) {
                    return Some(f);
                }
            }
        }
        None
    }
    walk(dir, 0)
}

/// Extract a runtime into a new target directory without replacing anything
/// that is already there. The caller can validate this target, then atomically
/// swap it into the managed runtime location.
pub fn extract_runtime_tar_into(
    archive: &Path,
    target: &Path,
    staging: &Path,
    on_progress: &dyn Fn(u64, u64),
) -> Result<(), String> {
    let total = fs::metadata(archive).map(|m| m.len()).unwrap_or(0);
    let counter = Arc::new(AtomicU64::new(0));
    let mut last_emit = std::time::Instant::now();

    if target.exists() {
        return Err(crate::i18n::te(
            "runtimeMigration.targetExists",
            &(target.display()),
        ));
    }
    if staging.exists() {
        let _ = fs::remove_dir_all(staging);
    }
    fs::create_dir_all(staging).map_err(|e| e.to_string())?;

    let mut archive = open_archive(archive, counter.clone())?;
    let entries = archive
        .entries()
        .map_err(|e| crate::i18n::te("s.79a3d2ebab", &(e)))?;

    for entry in entries {
        let mut entry = entry.map_err(|e| crate::i18n::te("s.f456299616", &(e)))?;
        let path = entry
            .path()
            .map_err(|e| e.to_string())?
            .to_string_lossy()
            .to_string();
        check_path_safety(&path).map_err(|e| format!("tar {e}"))?;
        if !is_runtime_member(&path) {
            continue;
        }
        entry
            .unpack_in(staging)
            .map_err(|e| crate::i18n::t2("s.646bbce5a0", &path, &e))?;
        if last_emit.elapsed() >= std::time::Duration::from_millis(200) {
            last_emit = std::time::Instant::now();
            on_progress(counter.load(Ordering::Relaxed).min(total), total);
        }
    }
    on_progress(total, total);

    let mut candidate = staging.join("Runtime");
    if !(candidate.join("python.exe")).is_file() {
        if let Some(py) = find_python_exe(staging) {
            if let Some(parent) = py.parent().map(|p| p.to_path_buf()) {
                if parent
                    .file_name()
                    .and_then(|s| s.to_str())
                    .map(|s| s.eq_ignore_ascii_case("runtime"))
                    .unwrap_or(false)
                    || parent.join("Lib").join("site-packages").is_dir()
                {
                    candidate = parent;
                }
            }
        }
    }
    if !(candidate.join("python.exe")).is_file() {
        let _ = fs::remove_dir_all(staging);
        return Err(crate::i18n::t("s.b4817b7fdf").into());
    }

    if let Some(parent) = target.parent() {
        fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    fs::rename(&candidate, target).map_err(|e| {
        let _ = fs::remove_dir_all(staging);
        crate::i18n::te("s.90e6bba99d", &(e))
    })?;
    let _ = fs::remove_dir_all(staging);

    if !target.join("python.exe").is_file() {
        let _ = fs::remove_dir_all(target);
        return Err(crate::i18n::t("s.101fd24d34").into());
    }
    Ok(())
}

/// Limits apply to actual bytes read, independently of archive header declarations.
#[derive(Clone, Copy, Debug)]
pub struct ArchiveLimits {
    pub total_bytes: u64,
    pub entry_bytes: u64,
    pub entries: usize,
}
impl Default for ArchiveLimits {
    fn default() -> Self {
        fn configured(name: &str, default: u64) -> u64 {
            std::env::var(name)
                .ok()
                .and_then(|v| v.parse().ok())
                .filter(|v| *v > 0)
                .unwrap_or(default)
        }
        Self {
            total_bytes: configured("TM_ARCHIVE_MAX_TOTAL_BYTES", 8 * 1024 * 1024 * 1024),
            entry_bytes: configured("TM_ARCHIVE_MAX_ENTRY_BYTES", 4 * 1024 * 1024 * 1024),
            entries: configured("TM_ARCHIVE_MAX_ENTRIES", 10_000).min(usize::MAX as u64) as usize,
        }
    }
}

/// Voice import only consumes weights, indexes, config, covers and profiles.
pub fn voice_member(path: &Path) -> bool {
    let name = path
        .file_name()
        .and_then(|v| v.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let ext = path
        .extension()
        .and_then(|v| v.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    matches!(ext.as_str(), "pth" | "index" | "tmvp")
        || name == "config.json"
        || matches!(
            name.as_str(),
            "cover.png" | "cover.jpg" | "cover.jpeg" | "cover.webp"
        )
}

pub fn extract_zip(archive: &Path, dest_root: &Path) -> Result<(), String> {
    extract_zip_selected(archive, dest_root, ArchiveLimits::default(), |_| true)
}

/// Always unpack to our own staging folder. Invalid archives never modify the
/// live destination (engine-core may extract over an existing installation).
pub fn extract_zip_selected(
    archive: &Path,
    dest_root: &Path,
    limits: ArchiveLimits,
    keep: impl Fn(&Path) -> bool,
) -> Result<(), String> {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    let parent = dest_root
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    let stage = parent.join(format!(
        ".extract-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    fs::create_dir(&stage).map_err(|e| e.to_string())?;
    let result = (|| {
        let file = fs::File::open(archive).map_err(|e| crate::i18n::te("s.e32a4f9295", &e))?;
        let mut zip =
            zip::ZipArchive::new(file).map_err(|e| crate::i18n::te("s.c9aafa74d7", &e))?;
        if zip.len() > limits.entries {
            return Err(crate::i18n::t("s.archiveEntryCountLimit"));
        }
        let mut total = 0u64;
        for i in 0..zip.len() {
            let mut entry = zip.by_index(i).map_err(|e| e.to_string())?;
            let name = entry.name().replace('\\', "/");
            check_path_safety(&name).map_err(|e| crate::i18n::te("s.242a3a8640", &e))?;
            let rel = entry
                .enclosed_name()
                .ok_or_else(|| crate::i18n::te("s.4a02ebe151", &name))?;
            // No symlink is meaningful in a voice/UI package.
            if entry
                .unix_mode()
                .map_or(false, |mode| mode & 0o170000 == 0o120000)
            {
                return Err(crate::i18n::te("s.4a02ebe151", &name));
            }
            if entry.is_dir() || name.ends_with('/') || !keep(&rel) {
                continue;
            }
            if entry.size() > limits.entry_bytes {
                return Err(crate::i18n::t("s.archiveEntrySizeLimit"));
            }
            if entry.size() > limits.total_bytes.saturating_sub(total) {
                return Err(crate::i18n::t("s.archiveTotalSizeLimit"));
            }
            let out = stage.join(&rel);
            if let Some(parent) = out.parent() {
                fs::create_dir_all(parent).map_err(|e| e.to_string())?;
            }
            let mut dst = fs::File::create(&out)
                .map_err(|e| crate::i18n::t2("s.a4462e4266", &out.display(), &e))?;
            copy_bounded(&mut entry, &mut dst, &mut total, limits)?;
        }
        merge_extracted(&stage, dest_root).map_err(|e| e.to_string())
    })();
    let cleanup = fs::remove_dir_all(&stage);
    match result {
        Err(error) => Err(error),
        Ok(()) => cleanup.map_err(|e| e.to_string()),
    }
}

fn copy_bounded(
    reader: &mut impl Read,
    writer: &mut impl std::io::Write,
    total: &mut u64,
    limits: ArchiveLimits,
) -> Result<(), String> {
    let remaining = limits
        .entry_bytes
        .min(limits.total_bytes.saturating_sub(*total));
    let mut reader = reader.take(remaining.saturating_add(1));
    let mut bytes = 0u64;
    let mut buffer = [0u8; 64 * 1024];
    loop {
        let n = reader.read(&mut buffer).map_err(|e| e.to_string())?;
        if n == 0 {
            return Ok(());
        }
        bytes = bytes
            .checked_add(n as u64)
            .ok_or_else(|| crate::i18n::t("s.archiveEntrySizeLimit"))?;
        if bytes > limits.entry_bytes {
            return Err(crate::i18n::t("s.archiveEntrySizeLimit"));
        }
        *total = total
            .checked_add(n as u64)
            .ok_or_else(|| crate::i18n::t("s.archiveTotalSizeLimit"))?;
        if *total > limits.total_bytes {
            return Err(crate::i18n::t("s.archiveTotalSizeLimit"));
        }
        writer.write_all(&buffer[..n]).map_err(|e| e.to_string())?;
    }
}

fn merge_extracted(source: &Path, dest: &Path) -> std::io::Result<()> {
    fs::create_dir_all(dest)?;
    for entry in fs::read_dir(source)? {
        let entry = entry?;
        let target = dest.join(entry.file_name());
        if entry.file_type()?.is_dir() {
            merge_extracted(&entry.path(), &target)?;
        } else {
            if target.exists() {
                fs::remove_file(&target)?;
            }
            fs::rename(entry.path(), target)?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    #[test]
    fn traversal_and_absolute_are_refused() {
        for bad in [
            "../etc/passwd",
            "a/../../b",
            "C:/windows/system32/x.dll",
            "",
        ] {
            assert!(check_path_safety(bad).is_err(), "should refuse {bad:?}");
        }
    }

    #[test]
    fn ordinary_nested_paths_are_allowed() {
        // The regression: these are exactly the shapes a gui_patch, the
        // engine-core pack and the VB-Cable pack are made of, and the old
        // combined check reported every one of them as "unsafe".
        for ok in [
            "index.html",
            "assets/index-Bs5dQX0_.js",
            "assets/rmvpe/rmvpe.pt",
            "VBCABLE/VBCABLE_Setup_x64.exe",
            "./assets/a.css",
        ] {
            assert!(check_path_safety(ok).is_ok(), "should allow {ok:?}");
        }
    }

    #[test]
    fn runtime_filter_keeps_the_tree_and_drops_the_rest() {
        assert!(is_runtime_member("Runtime/python.exe"));
        assert!(is_runtime_member("wrapper/Runtime/python.exe"));
        assert!(is_runtime_member("readme.txt")); // loose top-level
        assert!(!is_runtime_member("build_scratch/obj/foo.o"));
    }

    #[test]
    fn a_normal_zip_round_trips() {
        let dir = crate::testutil::scratch("extract-zip-test");
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let zip_path = dir.join("ui.zip");

        {
            let f = fs::File::create(&zip_path).unwrap();
            let mut z = zip::ZipWriter::new(f);
            let opts: zip::write::FileOptions<'_, ()> = zip::write::FileOptions::default();
            z.start_file("index.html", opts).unwrap();
            z.write_all(b"<!doctype html>").unwrap();
            z.start_file("assets/app.js", opts).unwrap();
            z.write_all(b"console.log(1)").unwrap();
            z.finish().unwrap();
        }

        let out = dir.join("out");
        extract_zip(&zip_path, &out).expect("a plain UI zip must extract");
        assert!(out.join("index.html").is_file());
        assert!(out.join("assets").join("app.js").is_file());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn zip_budgets_reject_high_ratio_counts_and_preserve_destination() {
        let dir = crate::testutil::scratch("zip-budgets");
        fs::create_dir_all(&dir).unwrap();
        let archive = dir.join("bomb.zip");
        let file = fs::File::create(&archive).unwrap();
        let mut zip = zip::ZipWriter::new(file);
        let options: zip::write::FileOptions<'_, ()> =
            zip::write::FileOptions::default().compression_method(zip::CompressionMethod::Deflated);
        for name in ["one.pth", "two.index"] {
            zip.start_file(name, options).unwrap();
            zip.write_all(&vec![0; 8192]).unwrap();
        }
        zip.finish().unwrap();
        assert!(fs::metadata(&archive).unwrap().len() < 1024);
        let out = dir.join("out");
        fs::create_dir_all(&out).unwrap();
        fs::write(out.join("keep"), b"existing").unwrap();
        for limits in [
            ArchiveLimits {
                total_bytes: 16384,
                entry_bytes: 4096,
                entries: 10,
            },
            ArchiveLimits {
                total_bytes: 10000,
                entry_bytes: 8192,
                entries: 10,
            },
            ArchiveLimits {
                total_bytes: 16384,
                entry_bytes: 8192,
                entries: 1,
            },
        ] {
            assert!(extract_zip_selected(&archive, &out, limits, |_| true).is_err());
            assert_eq!(fs::read(out.join("keep")).unwrap(), b"existing");
            assert!(!out.join("one.pth").exists());
            assert!(!fs::read_dir(&dir).unwrap().any(|e| e
                .unwrap()
                .file_name()
                .to_string_lossy()
                .starts_with(".extract-")));
        }
        // Unsupported content consumes no expanded bytes and is not written.
        extract_zip_selected(
            &archive,
            &out,
            ArchiveLimits {
                total_bytes: 1,
                entry_bytes: 1,
                entries: 10,
            },
            |_| false,
        )
        .unwrap();
        assert!(!out.join("one.pth").exists());
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn copy_counts_actual_bytes_and_cleans_failed_archives() {
        let mut source = std::io::Cursor::new(vec![0; 2048]);
        let mut output = Vec::new();
        let mut total = 0;
        assert!(copy_bounded(
            &mut source,
            &mut output,
            &mut total,
            ArchiveLimits {
                total_bytes: 4096,
                entry_bytes: 1024,
                entries: 10
            }
        )
        .is_err());
        assert!(output.is_empty());
        let mut source = std::io::Cursor::new(vec![0; 2048]);
        let mut total = 0;
        assert!(copy_bounded(
            &mut source,
            &mut output,
            &mut total,
            ArchiveLimits {
                total_bytes: 1024,
                entry_bytes: 4096,
                entries: 10
            }
        )
        .is_err());
        assert!(output.is_empty());
        assert!(voice_member(Path::new("voice/MODEL.PTH")));
        assert!(voice_member(Path::new("voice/profiles/default.tmvp")));
        assert!(!voice_member(Path::new("voice/unused.exe")));
        let dir = crate::testutil::scratch("invalid-zip-cleanup");
        fs::create_dir_all(&dir).unwrap();
        let archive = dir.join("bad.zip");
        fs::write(&archive, b"invalid").unwrap();
        assert!(extract_zip(&archive, &dir.join("out")).is_err());
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 1);
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn a_late_bad_path_removes_already_expanded_staging_files() {
        let dir = crate::testutil::scratch("late-zip-failure");
        fs::create_dir_all(&dir).unwrap();
        let archive = dir.join("bad.zip");
        let mut zip = zip::ZipWriter::new(fs::File::create(&archive).unwrap());
        let options: zip::write::FileOptions<'_, ()> = zip::write::FileOptions::default();
        zip.start_file("good.pth", options).unwrap();
        zip.write_all(b"valid first entry").unwrap();
        zip.start_file("../escape.pth", options).unwrap();
        zip.write_all(b"unsafe second entry").unwrap();
        zip.finish().unwrap();
        assert!(extract_zip(&archive, &dir.join("out")).is_err());
        assert!(!dir.join("out").exists());
        assert!(!dir.join("escape.pth").exists());
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 1);
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn streaming_reader_never_consumes_more_than_the_budget_plus_one() {
        struct Infinite {
            read: u64,
        }
        impl Read for Infinite {
            fn read(&mut self, buffer: &mut [u8]) -> std::io::Result<usize> {
                buffer.fill(0);
                self.read += buffer.len() as u64;
                Ok(buffer.len())
            }
        }
        for (total_limit, entry_limit, already_read) in [(100, 10, 0), (20, 100, 15)] {
            let mut source = Infinite { read: 0 };
            let mut total = already_read;
            let mut output = Vec::new();
            assert!(copy_bounded(
                &mut source,
                &mut output,
                &mut total,
                ArchiveLimits {
                    total_bytes: total_limit,
                    entry_bytes: entry_limit,
                    entries: 1
                }
            )
            .is_err());
            let budget = entry_limit.min(total_limit - already_read);
            assert_eq!(source.read, budget + 1);
            assert!(output.len() as u64 <= budget);
        }
    }

    #[test]
    fn a_forged_uncompressed_header_does_not_bypass_streaming_limits() {
        let dir = crate::testutil::scratch("zip-forged-size");
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("forged.zip");
        let mut zip = zip::ZipWriter::new(fs::File::create(&path).unwrap());
        let options: zip::write::FileOptions<'_, ()> =
            zip::write::FileOptions::default().compression_method(zip::CompressionMethod::Deflated);
        zip.start_file("voice.pth", options).unwrap();
        zip.write_all(&vec![0; 8192]).unwrap();
        zip.finish().unwrap();
        let mut bytes = fs::read(&path).unwrap();
        let central = bytes.windows(4).position(|w| w == b"PK\x01\x02").unwrap();
        bytes[central + 24..central + 28].copy_from_slice(&1u32.to_le_bytes());
        bytes[22..26].copy_from_slice(&1u32.to_le_bytes());
        fs::write(&path, bytes).unwrap();
        let out = dir.join("out");
        assert!(extract_zip_selected(
            &path,
            &out,
            ArchiveLimits {
                total_bytes: 2048,
                entry_bytes: 1024,
                entries: 10
            },
            |_| true
        )
        .is_err());
        assert!(!out.exists());
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 1);
        let _ = fs::remove_dir_all(dir);
    }
}
