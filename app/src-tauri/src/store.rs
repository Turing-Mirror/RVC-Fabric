//! Community voice store: catalog fetch + zip/files install.
//! Mirrors launcher/online/catalog.py + voice_install.py (subset for stage 4).

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;

use serde_json::{json, Map, Value};
use sha2::Digest;
use tauri::{AppHandle, Emitter};

use crate::community_catalog::{self, Package};
use crate::download::{self, DownloadKind, DownloadRequest};
use crate::paths;
use crate::voices::safe_model_dir_name;

const CNB_RAW_MAIN: &str = "https://cnb.cool/Turing-Mirror/RVC-Fabric-Releases/-/git/raw/main";
const MIN_PTH_BYTES: u64 = 50_000;

fn progress_message(phase: &str) -> String {
    download::parse_retry_attempt(phase)
        .map(|n| crate::i18n::te("s.dlReconnect", &n))
        .unwrap_or_else(|| phase.to_string())
}

fn store_progress_payload(id: &str, phase: &str, done: u64, total: u64, message: &str) -> Value {
    let total = total.max(1);
    json!({
        "voice_id": id,
        "phase": phase,
        "done": done,
        "total": total,
        "percent": download::progress_percent(done, total),
        "message": message,
    })
}

/// Expand a catalog URL to the download list. HF links become the domestic
/// mirror chain. Official CNB packs get the same attachment path on every
/// known repo base (official first, catalog mirrors after), so a hanging
/// cnb.cool endpoint can fail over without waiting for an app release.
///
/// **不给音色包挂 `/-/lfs/<sha>` 兜底。** 那条按 sha 寻址的路只对 git-lfs
/// 时代的老制品有效（engine-core / vbcable，见 `engine_assets::lfs_urls` 的
/// 实测记录）；音色包全是 Release 附件，永远不进那个命名空间。挂上去的
/// 结果是每次失败都多一轮必 404 的尝试，而且它的「404 拒绝」会盖掉主源的
/// 真实错误 —— 26.8.26/1 的 Kei 明明是首字节超时，用户看到的却是
/// 「服务器拒绝提供该文件，清单中的地址可能已过期」。
fn voice_download_urls(root: &Path, url: &str) -> Vec<String> {
    let mut urls = crate::hf::download_urls_with(url, &crate::mirrors::hf_endpoints(root));
    if let Some(suffix) = url.strip_prefix(crate::engine_assets::CNB_REPO) {
        // 同一个附件路径搬到每个镜像基址上。官方仓库自己不用重排 —— 它
        // 已经是 urls[0]；只追加清单里配置的备份基址。
        for base in crate::mirrors::lfs_bases(root) {
            if base == crate::engine_assets::CNB_REPO {
                continue;
            }
            let mirrored = format!("{base}{suffix}");
            if !urls.iter().any(|u| u == &mirrored) {
                urls.push(mirrored);
            }
        }
    }
    urls
}

/// .index 没有 sha（清单里常常缺），所以只做镜像展开。
fn index_urls(root: &Path, url: &str) -> Vec<String> {
    crate::hf::download_urls_with(url, &crate::mirrors::hf_endpoints(root))
}

/// Per-voice cancel flags. A single global flag meant that cancelling one
/// download killed every other in-flight one, and that starting a second
/// install reset the first one's cancel state — so concurrent installs were
/// unsafe and the UI had to serialise them.
static STORE_CANCELS: std::sync::Mutex<Option<HashMap<String, Arc<AtomicBool>>>> =
    std::sync::Mutex::new(None);

fn cancel_flag_for(id: &str) -> Arc<AtomicBool> {
    let mut g = STORE_CANCELS.lock().unwrap_or_else(|e| e.into_inner());
    let map = g.get_or_insert_with(HashMap::new);
    let flag = map
        .entry(id.to_string())
        .or_insert_with(|| Arc::new(AtomicBool::new(false)))
        .clone();
    flag.store(false, Ordering::SeqCst);
    flag
}

struct CommunityJob<'a> {
    id: &'a str,
    cancel: Arc<AtomicBool>,
}

impl<'a> CommunityJob<'a> {
    fn start(id: &'a str) -> Result<Self, String> {
        let mut jobs = STORE_CANCELS.lock().unwrap_or_else(|e| e.into_inner());
        let jobs = jobs.get_or_insert_with(HashMap::new);
        let std::collections::hash_map::Entry::Vacant(job) = jobs.entry(id.to_owned()) else {
            return Err(crate::i18n::t("s.communityPkgBusy"));
        };
        let cancel = job.insert(Arc::new(AtomicBool::new(false))).clone();
        Ok(Self { id, cancel })
    }
}

impl Drop for CommunityJob<'_> {
    fn drop(&mut self) {
        drop_cancel_flag(self.id);
    }
}

fn drop_cancel_flag(id: &str) {
    let mut g = STORE_CANCELS.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(map) = g.as_mut() {
        map.remove(id);
    }
}

pub(crate) fn bundled_catalog_path(root: &Path) -> PathBuf {
    root.join("configs").join("online_catalog.json")
}

pub(crate) fn cache_catalog_path(root: &Path) -> PathBuf {
    paths::user_data(root).join("catalog_cache.json")
}

fn parse_voice_entry(d: &Value, force_official: Option<bool>) -> Option<Value> {
    if !d.is_object() {
        return None;
    }
    let id = d
        .get("id")
        .or_else(|| d.get("name"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    if id.is_empty() {
        return None;
    }
    let mut cover = d
        .get("cover_url")
        .or_else(|| d.get("cover"))
        .or_else(|| d.get("banner"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    if !cover.is_empty()
        && !cover.to_ascii_lowercase().starts_with("http://")
        && !cover.to_ascii_lowercase().starts_with("https://")
    {
        cover = format!(
            "{CNB_RAW_MAIN}/{}",
            cover.replace('\\', "/").trim_start_matches('/')
        );
    }
    let pack_url = d
        .get("pack_url")
        .or_else(|| d.get("zip_url"))
        .or_else(|| d.get("pack"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let pth_url = d
        .get("pth_url")
        .or_else(|| d.get("pth"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    if pack_url.is_empty() && pth_url.is_empty() {
        return None;
    }
    let mut official = true;
    if let Some(f) = force_official {
        official = f;
    } else if let Some(v) = d.get("official").or_else(|| d.get("fabric_official")) {
        if let Some(b) = v.as_bool() {
            official = b;
        } else if let Some(s) = v.as_str() {
            official = !matches!(
                s.to_ascii_lowercase().as_str(),
                "0" | "false" | "no" | "n" | ""
            );
        }
    }
    let author = d
        .get("author")
        .or_else(|| d.get("creator"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let size = d
        .get("size_bytes")
        .or_else(|| d.get("size"))
        .and_then(|v| v.as_u64())
        .unwrap_or(0);
    // Multilingual labels (optional). Frontend picks by ui_locale; English UI
    // shows "name_ja name_en" when both exist.
    let name_ja = d
        .get("name_ja")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let name_en = d
        .get("name_en")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let name_zh_hant = d
        .get("name_zh_Hant")
        .or_else(|| d.get("name_zh_hant"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let series = d
        .get("series")
        .or_else(|| d.get("series_name"))
        .or_else(|| d.get("collection"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let series_ja = d
        .get("series_ja")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let series_en = d
        .get("series_en")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let series_zh_hant = d
        .get("series_zh_Hant")
        .or_else(|| d.get("series_zh_hant"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let mut out = json!({
        "id": id,
        "name": d.get("name").and_then(|v| v.as_str()).unwrap_or(&id),
        "name_ja": name_ja,
        "name_en": name_en,
        "name_zh_Hant": name_zh_hant,

        "version": d.get("version").and_then(|v| v.as_str()).unwrap_or("1"),
        "package_type": d.get("package_type").or_else(|| d.get("type")).and_then(|v| v.as_str()).unwrap_or(""),
        "pack_url": pack_url,
        "pth_url": pth_url,
        "index_url": d.get("index_url").and_then(|v| v.as_str()).unwrap_or(""),
        "index_sha256": d.get("index_sha256").and_then(|v| v.as_str()).unwrap_or(""),
        "cover_url": cover,
        "size_bytes": size,
        "sha256": d.get("sha256").and_then(|v| v.as_str()).unwrap_or(""),
        "description": d.get("description").or_else(|| d.get("desc")).and_then(|v| v.as_str()).unwrap_or(""),
        "author": author,
        "author_url": d.get("author_url").or_else(|| d.get("author_link")).and_then(|v| v.as_str()).unwrap_or(""),
        "date": json_text(d.get("date").or_else(|| d.get("released"))),
        "series": series,
        "series_ja": series_ja,
        "series_en": series_en,
        "series_zh_Hant": series_zh_hant,
        "group": d.get("group").and_then(|v| v.as_str()).unwrap_or(""),
        "origin": d.get("origin").and_then(|v| v.as_str()).unwrap_or(""),
        "source_url": d.get("source_url").or_else(|| d.get("repo_url")).and_then(|v| v.as_str()).unwrap_or(""),
        "official": official,
    });
    // 多作者写法（`authors: [{name, url}]`）：数组原样透传，前端在「作者主页」
    // 一处展开让用户挑。没有这个字段就不加键，保持老清单的输出形状不变。
    if let Some(obj) = out.as_object_mut() {
        if let Some(a) = d.get("authors").filter(|v| v.is_array()) {
            obj.insert("authors".into(), a.clone());
        }
    }
    // 上面那张表是**白名单**：没列的字段一律丢掉。清单里的 `name_i18n` /
    // `tag_i18n` / `description_i18n` 就是这么被吃掉的 —— 广场页拿不到译名，
    // 装到本地的 config.json 里更没有，于是英文界面下载 Chihaya Anon，
    // 模型页显示的还是「千早爱音」。
    //
    // ko / es / fr / ru 也一样：上面只单挑了 ja / en / zh_Hant 三个扁平别名，
    // 剩下四种语言压根没往下传。
    //
    // 这里把所有多语言字段整段搬过去，不再一个个列。
    if let Some(obj) = out.as_object_mut() {
        let mut extra = Map::new();
        copy_i18n_fields(d, &mut extra);
        for (k, v) in extra {
            obj.entry(k).or_insert(v);
        }
    }
    Some(out)
}

fn parse_voice_list(raw: &Value, force_official: Option<bool>) -> Vec<Value> {
    let Some(arr) = raw.as_array() else {
        return Vec::new();
    };
    arr.iter()
        .filter_map(|item| parse_voice_entry(item, force_official))
        .collect()
}

fn catalog_section<'a>(value: &'a Value, primary: &str, alternate: &str) -> &'a [Value] {
    value
        .get(primary)
        .and_then(Value::as_array)
        .or_else(|| value.get(alternate).and_then(Value::as_array))
        .map(Vec::as_slice)
        .unwrap_or(&[])
}

fn catalog_entry_id(value: &Value) -> Option<String> {
    value
        .get("id")
        .or_else(|| value.get("name"))
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|id| !id.is_empty())
        .map(ToOwned::to_owned)
}

/// Fill missing translations in an online or cached entry from the catalog
/// shipped with the current app. Remote metadata remains authoritative when
/// it already contains a non-empty locale value.
fn merge_i18n_map(
    destination: &mut Map<String, Value>,
    fallback: &Map<String, Value>,
    field: &str,
) {
    let key = format!("{field}_i18n");
    let Some(source) = fallback.get(&key).and_then(Value::as_object) else {
        return;
    };
    if source.is_empty() {
        return;
    }
    if let Some(Value::Object(target)) = destination.get_mut(&key) {
        for (locale, value) in source {
            if target
                .get(locale)
                .map(|current| !value_is_filled(current))
                .unwrap_or(true)
            {
                target.insert(locale.clone(), value.clone());
            }
        }
        return;
    }
    destination.insert(key, Value::Object(source.clone()));
}

fn merge_catalog_i18n(data: &mut Value, bundled: &Value) {
    const FIELDS: [&str; 5] = ["name", "series", "author", "description", "group"];
    for (section, alternate) in [
        ("voices", "models"),
        ("thirdparty_voices", "third_party_voices"),
    ] {
        let fallback_by_id: HashMap<String, &Map<String, Value>> =
            catalog_section(bundled, section, alternate)
                .iter()
                .filter_map(|entry| Some((catalog_entry_id(entry)?, entry.as_object()?)))
                .collect();
        if fallback_by_id.is_empty() {
            continue;
        }

        let data_key = if data.get(section).and_then(Value::as_array).is_some() {
            section
        } else {
            alternate
        };
        let Some(entries) = data.get_mut(data_key).and_then(Value::as_array_mut) else {
            continue;
        };
        for entry in entries {
            let Some(id) = catalog_entry_id(entry) else {
                continue;
            };
            let Some(fallback) = fallback_by_id.get(&id) else {
                continue;
            };
            let Some(destination) = entry.as_object_mut() else {
                continue;
            };
            for field in FIELDS {
                merge_i18n_map(destination, fallback, field);
            }
        }
    }
}

fn catalog_from_data(data: &Value, source: &str) -> Value {
    let voices = parse_voice_list(
        data.get("voices")
            .or_else(|| data.get("models"))
            .unwrap_or(&json!([])),
        None,
    );
    let thirdparty = parse_voice_list(
        data.get("thirdparty_voices")
            .or_else(|| data.get("third_party_voices"))
            .unwrap_or(&json!([])),
        Some(false),
    );
    json!({
        "source": source,
        "voices": voices,
        "thirdparty_voices": thirdparty,
        "fetch_error": "",
    })
}

fn is_voice_installed(root: &Path, voice_id: &str) -> bool {
    let Ok(name) = safe_model_dir_name(voice_id) else {
        return false;
    };
    let dir = paths::models_dir(root).join(name);
    if !dir.is_dir() {
        return false;
    }
    // has any .pth
    if let Ok(rd) = fs::read_dir(&dir) {
        for e in rd.flatten() {
            if e.path()
                .extension()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .eq_ignore_ascii_case("pth")
            {
                return true;
            }
        }
    }
    false
}

/// 后台清单再验证：缓存新鲜（<1 天）不动；过期/缺失才拉远端重写缓存。
/// 并发去重——同一时刻最多一个在跑，重复调用直接返回。
static CATALOG_REFRESHING: std::sync::atomic::AtomicBool =
    std::sync::atomic::AtomicBool::new(false);
const CATALOG_FRESH_SECS: u64 = 24 * 3600;

fn schedule_catalog_refresh(cache_p: PathBuf) {
    use std::sync::atomic::Ordering;
    if CATALOG_REFRESHING.swap(true, Ordering::SeqCst) {
        return;
    }
    std::thread::spawn(move || {
        struct Reset;
        impl Drop for Reset {
            fn drop(&mut self) {
                CATALOG_REFRESHING.store(false, Ordering::SeqCst);
            }
        }
        let _reset = Reset;
        let fresh = cache_p
            .metadata()
            .and_then(|m| m.modified())
            .ok()
            .and_then(|t| t.elapsed().ok())
            .map(|d| d.as_secs() < CATALOG_FRESH_SECS)
            .unwrap_or(false);
        if fresh {
            return;
        }
        if let Ok(remote) = crate::catalog::fetch_remote_catalog(25) {
            if let Ok(text) = serde_json::to_string_pretty(&remote) {
                let tmp = cache_p.with_extension("tmp");
                if std::fs::write(&tmp, &text).is_ok() {
                    let _ = std::fs::rename(&tmp, &cache_p);
                }
            }
        }
    });
}

pub(crate) fn fetch_store_catalog(root: &Path, prefer_remote: bool) -> Result<Value, String> {
    // Keep each source's cache and failure handling independent, and fetch both
    // concurrently so their network timeouts do not add up.
    std::thread::scope(|scope| {
        let legacy = scope.spawn(|| fetch_legacy_store_catalog(root, prefer_remote));
        let community = community_catalog::catalog(root, prefer_remote);
        let legacy = legacy
            .join()
            .map_err(|_| crate::i18n::t("community.catalogUnavailable"))?;
        Ok(merge_store_catalogs(community, legacy))
    })
}

fn merge_store_catalogs(mut community: Value, legacy: Value) -> Value {
    let entries = community["thirdparty_voices"].as_array_mut().unwrap();
    let mut identities: HashSet<String> = entries
        .iter()
        .flat_map(|entry| [entry["id"].as_str(), entry["legacy_catalog_id"].as_str()])
        .flatten()
        .filter(|id| !id.is_empty())
        .map(str::to_owned)
        .collect();
    if let Some(thirdparty) = legacy["thirdparty_voices"].as_array() {
        entries.extend(
            thirdparty
                .iter()
                .filter(|entry| {
                    entry["id"]
                        .as_str()
                        .is_some_and(|id| identities.insert(id.to_owned()))
                })
                .cloned(),
        );
    }
    // Legacy official packs remain in the starter catalog. Community versions
    // take precedence over their former manifest entries.
    community["fetch_error"] = json!([&community, &legacy]
        .into_iter()
        .filter_map(|catalog| catalog["fetch_error"].as_str())
        .filter(|error| !error.is_empty())
        .collect::<Vec<_>>()
        .join("\n"));
    community
}

pub(crate) fn fetch_legacy_store_catalog(root: &Path, prefer_remote: bool) -> Value {
    let _ = paths::ensure_user_dirs(root);
    let mut data = json!({});
    let mut source = "empty";
    let mut fetch_error = String::new();

    // bundled
    let bundled = bundled_catalog_path(root);
    if bundled.is_file() {
        if let Ok(s) = fs::read_to_string(&bundled) {
            if let Ok(v) = serde_json::from_str::<Value>(&s) {
                data = v;
                source = "bundled";
            }
        }
    }
    // Last successful remote snapshot. Prefer it over the catalog baked into
    // the exe: that one is frozen at build time, so a later store publish
    // would never show up after install (refresh(false) used to reload
    // bundled and wipe the just-fetched list).
    let cache_p = cache_catalog_path(root);
    let cached = if cache_p.is_file() {
        fs::read_to_string(&cache_p)
            .ok()
            .and_then(|s| serde_json::from_str::<Value>(&s).ok())
    } else {
        None
    };
    if let Some(v) = cached.clone() {
        data = v;
        source = "cache";
    }

    if prefer_remote {
        // 用户点了刷新：必须走不带 5 分钟内存缓存、并绕过 CDN 的那条。
        // 以前用 fetch_remote_catalog_cached，启动时 provision 先拉一次旧清单，
        // 五分钟内再点刷新还是那份，新上架的音色出不来。
        match crate::catalog::fetch_remote_catalog(25) {
            Ok(remote) => {
                data = remote;
                source = "remote";
                if let Ok(text) = serde_json::to_string_pretty(&data) {
                    let _ = fs::write(&cache_p, text);
                }
            }
            Err(e) => {
                fetch_error = e;
                if let Some(v) = cached {
                    data = v;
                    source = "cache";
                } else if source == "empty" {
                    source = "error";
                }
            }
        }
    } else {
        // 先把本地清单（缓存 > 内置）还给界面，再后台核对远端：缓存超过
        // 一天就当过期——「仅凭 URL 永久有效」不是策略。失败不动旧缓存。
        schedule_catalog_refresh(cache_p);
    }

    // A previously fetched remote snapshot may predate the current catalog.
    // Keep its package metadata, but never let it hide translations shipped
    // with this build.
    if let Ok(s) = fs::read_to_string(&bundled) {
        if let Ok(v) = serde_json::from_str::<Value>(&s) {
            merge_catalog_i18n(&mut data, &v);
        }
    }

    let mut cat = catalog_from_data(&data, source);
    if let Some(obj) = cat.as_object_mut() {
        obj.insert("fetch_error".into(), json!(fetch_error));
    }

    // annotate installed
    for key in ["voices", "thirdparty_voices"] {
        if let Some(arr) = cat.get_mut(key).and_then(|v| v.as_array_mut()) {
            for v in arr.iter_mut() {
                if let Some(obj) = v.as_object_mut() {
                    let id = obj
                        .get("id")
                        .and_then(|x| x.as_str())
                        .unwrap_or("")
                        .to_string();
                    obj.insert("installed".into(), json!(is_voice_installed(root, &id)));
                    let origin = obj
                        .get("origin")
                        .and_then(|x| x.as_str())
                        .unwrap_or("")
                        .to_string();
                    let official = obj
                        .get("official")
                        .and_then(|x| x.as_bool())
                        .unwrap_or(true);
                    let origin_label = origin_label_for(&origin, official);
                    obj.insert("origin_label".into(), json!(origin_label));
                    let size = obj.get("size_bytes").and_then(|x| x.as_u64()).unwrap_or(0);
                    obj.insert("size_label".into(), json!(format_size(size)));
                    let cover_hint = obj
                        .get("cover_url")
                        .and_then(|x| x.as_str())
                        .or_else(|| obj.get("cover").and_then(|x| x.as_str()))
                        .unwrap_or("");
                    if let Some(local) = local_banner_for_hint(root, cover_hint) {
                        obj.insert("cover_local".into(), json!(local));
                    }
                }
            }
        }
    }
    cat
}

/// 清单 `origin` 是站点代号（huggingface），不能直接给人看。
/// `te()` 只替换 `{e}`/`{a0}`/`{}`，旧代码拿它填 `{origin}`，卡片上就印着
/// 「第三方 · {origin}」。
fn origin_display_name(origin: &str) -> String {
    let trimmed = origin.trim();
    match trimmed.to_ascii_lowercase().as_str() {
        "huggingface" | "hf" | "hugging-face" => "Hugging Face".into(),
        "cnb" => "CNB".into(),
        other if !other.is_empty() => trimmed.to_string(),
        _ => String::new(),
    }
}

fn origin_label_for(origin: &str, official: bool) -> String {
    if official {
        return if origin.trim().is_empty() {
            crate::i18n::t("s.7c134b6e64")
        } else {
            origin_display_name(origin)
        };
    }
    let shown = origin_display_name(origin);
    if shown.is_empty() {
        return crate::i18n::t("s.4500b5dfc7");
    }
    let mut vars = std::collections::HashMap::new();
    vars.insert("origin".into(), shown);
    crate::i18n::t_vars("s.d03c6cb553", &vars)
}

/// 封面本地化缓存：批量把远程封面 URL 下载到 `User_Data/cover_cache/`，
/// 键 = URL 的 sha256 前缀。一次成功永久可用 —— WebView 不再每次打开商店
/// 全量重拉远程封面，国内访问 CNB 间歇失败导致的随机缺图在这里根治。
/// 返回 url → 本地缓存路径；下载失败的条目是空串，前端回退远程直连。
pub fn resolve_covers(root: &Path, urls: &[String]) -> Map<String, Value> {
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::Mutex;
    // 同一 URL 跨条目重复很常见（系列共用封面）：先合并再下发，不重复下载。
    let mut seen = HashSet::new();
    let urls: Vec<String> = urls
        .iter()
        .filter(|u| !u.is_empty() && seen.insert((*u).clone()))
        .cloned()
        .collect();
    let out: Mutex<Map<String, Value>> = Mutex::new(Map::new());
    let next = AtomicUsize::new(0);
    // 连接复用：每个 URL 各建一个 Client 等于每张封面都重握手一次。
    let client = reqwest::blocking::Client::builder()
        .connect_timeout(std::time::Duration::from_secs(10))
        .timeout(std::time::Duration::from_secs(30))
        .build()
        .ok();
    let lanes = urls.len().clamp(1, 8); // 封面是小图，8 路并行加快批次返回，少拖后腿
    std::thread::scope(|s| {
        for _ in 0..lanes {
            s.spawn(|| loop {
                let i = next.fetch_add(1, Ordering::Relaxed);
                if i >= urls.len() {
                    break;
                }
                let r = resolve_cover_url(root, &urls[i], client.as_ref());
                out.lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .insert(urls[i].clone(), json!(r.unwrap_or_default()));
            });
        }
    });
    out.into_inner().unwrap_or_default()
}

/// 封面缓存的再验证窗口：一周内的直接用；更老的先回本地图（不阻塞
/// 界面），同时重拉远端——「仅凭 URL 永久有效」不是有效策略。
const COVER_FRESH_SECS: u64 = 7 * 24 * 3600;

fn resolve_cover_url(
    root: &Path,
    url: &str,
    client: Option<&reqwest::blocking::Client>,
) -> Result<String, String> {
    if !url.starts_with("http://") && !url.starts_with("https://") {
        return Ok(url.to_string()); // 非 http（如 asset://）原样返回
    }
    // 本机有图就先用：远程 404 / 国内访问 CNB 挂掉时，优香这类条目不再空白。
    if let Some(local) = local_banner_for_hint(root, url) {
        return Ok(local);
    }
    let dir = paths::user_data(root).join("cover_cache");
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let key = hex::encode(sha2::Sha256::digest(url.as_bytes()));
    let dest = dir.join(format!("{}.jpg", &key[..24]));
    if dest.is_file() && dest.metadata().map(|m| m.len()).unwrap_or(0) > 100 {
        let fresh = dest
            .metadata()
            .and_then(|m| m.modified())
            .ok()
            .and_then(|t| t.elapsed().ok())
            .map(|d| d.as_secs() < COVER_FRESH_SECS)
            .unwrap_or(true);
        if fresh {
            return Ok(dest.to_string_lossy().into_owned());
        }
        // 过期缓存：照常先返回旧图，后台线程负责重拉验证；拉取成功覆盖，
        // 失败保留旧图——不拿「可能更新了」的猜测挡住现在的显示。
        let (root_c, url_c, dest_c) = (root.to_path_buf(), url.to_string(), dest.clone());
        let cl = client.cloned();
        std::thread::spawn(move || {
            let owned;
            let c = match (&cl, cl.is_none()) {
                (Some(c), _) => c,
                (None, true) => {
                    owned = reqwest::blocking::Client::builder()
                        .connect_timeout(std::time::Duration::from_secs(10))
                        .timeout(std::time::Duration::from_secs(30))
                        .build()
                        .ok();
                    match &owned {
                        Some(c) => c,
                        None => return,
                    }
                }
                (None, false) => unreachable!(),
            };
            let _ = download_cover(&root_c, &url_c, &dest_c, c);
        });
        return Ok(dest.to_string_lossy().into_owned());
    }
    let Some(client) = client else {
        return local_banner_for_hint(root, url)
            .ok_or_else(|| "cover client unavailable".to_string());
    };
    let mut last_err = String::new();
    for cand in cover_download_candidates(url) {
        match fetch_cover_bytes(client, &cand) {
            Ok(bytes) => {
                write_cover_atomic(&dir, &dest, &bytes)?;
                return Ok(dest.to_string_lossy().into_owned());
            }
            Err(e) => last_err = e,
        }
    }
    local_banner_for_hint(root, url).ok_or(last_err)
}

/// 临时文件名带线程身份：同一目录下并发下载互不踩踏，崩溃留下的
/// 半成品 tmp 也不会被当成成品。
fn write_cover_atomic(dir: &Path, dest: &Path, bytes: &[u8]) -> Result<(), String> {
    let tmp = dir.join(format!(
        "{}.{}.tmp",
        dest.file_stem().and_then(|s| s.to_str()).unwrap_or("cover"),
        std::process::id()
    ));
    fs::write(&tmp, bytes).map_err(|e| e.to_string())?;
    fs::rename(&tmp, dest).map_err(|e| e.to_string())
}

fn download_cover(
    root: &Path,
    url: &str,
    dest: &Path,
    client: &reqwest::blocking::Client,
) -> Result<(), String> {
    for cand in cover_download_candidates(url) {
        if let Ok(bytes) = fetch_cover_bytes(client, &cand) {
            return write_cover_atomic(dest.parent().unwrap_or(dest), dest, &bytes).map(|_| ());
        }
    }
    let _ = root;
    Err("revalidate failed".into())
}

fn fetch_cover_bytes(client: &reqwest::blocking::Client, url: &str) -> Result<Vec<u8>, String> {
    let resp = client.get(url).send().map_err(|e| e.to_string())?;
    if !resp.status().is_success() {
        return Err(format!("HTTP {}", resp.status()));
    }
    let bytes = resp.bytes().map_err(|e| e.to_string())?;
    // 封面是几十 KB 的 jpg；小于 100B 不像图，大于 8MB 不像封面。
    if bytes.len() < 100 || bytes.len() > 8 * 1024 * 1024 {
        return Err(format!("unexpected size {}", bytes.len()));
    }
    Ok(bytes.to_vec())
}

/// 发布附件 404 时再试 git-raw（ch-banner 进仓、covers 标签可能漏传）。
fn cover_download_candidates(url: &str) -> Vec<String> {
    let mut out = vec![url.to_string()];
    if let Some(name) = banner_file_name(url) {
        let raw = format!("{CNB_RAW_MAIN}/ch-banner/{name}");
        if raw != url {
            out.push(raw);
        }
    }
    out
}

fn banner_file_name(hint: &str) -> Option<String> {
    let name = hint.rsplit(['/', '\\']).next()?.split('?').next()?.trim();
    if name.is_empty() || name.contains("..") {
        return None;
    }
    Some(name.to_string())
}

/// 远程封面挂了时，用文件名去本机 ch-banner 里找（开发仓 / 已缓存的封面）。
#[cfg(test)]
fn local_banner_for_url(root: &Path, url: &str) -> Option<String> {
    local_banner_for_hint(root, url)
}

fn local_banner_for_hint(root: &Path, hint: &str) -> Option<String> {
    let name = banner_file_name(hint)?;
    let dirs = [
        paths::ch_banner_dir(root),
        root.join("ch-banner"),
        root.join("CNB-GIT-RELEASE").join("ch-banner"),
    ];
    for base in dirs {
        let p = base.join(&name);
        if p.is_file() && p.metadata().map(|m| m.len()).unwrap_or(0) > 100 {
            return Some(p.to_string_lossy().into_owned());
        }
    }
    None
}

pub(crate) fn format_size(n: u64) -> String {
    if n == 0 {
        return String::new();
    }
    if n >= 1024 * 1024 * 1024 {
        return format!("{:.1} GB", n as f64 / (1024.0 * 1024.0 * 1024.0));
    }
    if n >= 1024 * 1024 {
        return format!("{:.0} MB", n as f64 / (1024.0 * 1024.0));
    }
    if n >= 1024 {
        return format!("{:.0} KB", n as f64 / 1024.0);
    }
    format!("{n} B")
}

// ---------------------------------------------------------------------------
// safe zip extract
// ---------------------------------------------------------------------------

/// Voice packs go through the same extractor as every other archive.
///
/// This used to be a second, near-identical implementation. Two copies of a
/// path-safety check is one copy too many — the one in `extract` is the one
/// with tests.
fn safe_extract_zip(zip_path: &Path, dest: &Path) -> Result<(), String> {
    crate::extract::extract_zip_selected(
        zip_path,
        dest,
        crate::extract::ArchiveLimits::default(),
        crate::extract::voice_member,
    )
    .map_err(|e| crate::i18n::te("s.007e8f085e", &(e)))
}

fn find_content_root(tmp: &Path) -> PathBuf {
    // If single top-level dir containing .pth, use it
    let Ok(rd) = fs::read_dir(tmp) else {
        return tmp.to_path_buf();
    };
    let entries: Vec<_> = rd.flatten().map(|e| e.path()).collect();
    if entries.len() == 1 && entries[0].is_dir() {
        return entries[0].clone();
    }
    // find dir that has pth
    if find_first(tmp, "pth").is_some() {
        return tmp.to_path_buf();
    }
    for e in &entries {
        if e.is_dir() && find_first(e, "pth").is_some() {
            return e.clone();
        }
    }
    tmp.to_path_buf()
}

fn find_first(dir: &Path, ext: &str) -> Option<PathBuf> {
    fn walk(d: &Path, ext: &str, depth: u32) -> Option<PathBuf> {
        if depth > 4 {
            return None;
        }
        let rd = fs::read_dir(d).ok()?;
        let mut files = Vec::new();
        let mut dirs = Vec::new();
        for e in rd.flatten() {
            let p = e.path();
            if p.is_file() {
                if p.extension()
                    .and_then(|s| s.to_str())
                    .unwrap_or("")
                    .eq_ignore_ascii_case(ext)
                {
                    files.push(p);
                }
            } else if p.is_dir() {
                dirs.push(p);
            }
        }
        files.sort();
        if let Some(f) = files.into_iter().next() {
            return Some(f);
        }
        for d in dirs {
            if let Some(f) = walk(&d, ext, depth + 1) {
                return Some(f);
            }
        }
        None
    }
    walk(dir, ext, 0)
}

/// 清单条目里所有多语言字段，原样搬进本地音色的 `config.json`。
///
/// 清单里 `name` 是中文主名（千早爱音），`name_i18n` 才是各语言的写法。装的时候
/// 只留下 `name`，模型页就只能显示中文 —— 用户在英文环境下下载 Chihaya Anon，
/// 装完看到的是「千早爱音」。
///
/// 存整张表而不是「按下载时的语言挑一个存下来」：用户之后换语言，模型页要跟着
/// 变。挑一个存等于把当时的语言焊死在磁盘上。
///
/// `pick_str` 除了 `x_i18n` 这种表，还认 `name_en` / `name_zh_Hant` 这类扁平写法
/// （第三方源手写 YAML 常用），所以这里两种都搬。
/// 清单封面（`cover_url` / `cover`）—— 第三方包自己不带封面文件，封面
/// URL 只在清单里。装进 sidecar 的 `cover` 字段后，`voices` 列表的
/// `resolve_cover` 对 http(s) 直通，模型页/首页直接 `<img src>` 拉远程。
fn entry_cover(entry: &Value) -> Option<Value> {
    let v = entry.get("cover_url").or_else(|| entry.get("cover"))?;
    let s = v.as_str().unwrap_or("").trim();
    if s.is_empty() {
        return None;
    }
    Some(v.clone())
}

/// sidecar 里跟「这是谁做的、哪一版、从哪来」有关的键。装包时从清单抄到
/// 本地 config.json；空串 / 空数组 / 空对象都算「没写」，不能挡住清单兜底。
const VOICE_META_KEYS: [&str; 7] = [
    "author",
    "author_url",
    "authors",
    "source_url",
    "date",
    "series",
    "group",
];

fn value_is_filled(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::String(s) => !s.trim().is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
        _ => true,
    }
}

/// 清单 `date` 经常是未加引号的 YYMMDD，serde_yaml 会收成数字。
fn json_text(v: Option<&Value>) -> String {
    match v {
        Some(Value::String(s)) => s.trim().to_string(),
        Some(Value::Number(n)) => n.to_string(),
        _ => String::new(),
    }
}

/// 把 `src` 里有内容的元数据补进 `extra`。已有非空值不覆盖。
fn merge_voice_meta(extra: &mut Map<String, Value>, src: &Value) {
    let Some(obj) = src.as_object() else {
        return;
    };
    for k in VOICE_META_KEYS {
        if extra.get(k).map(value_is_filled).unwrap_or(false) {
            continue;
        }
        if let Some(v) = obj.get(k).filter(|v| value_is_filled(v)) {
            extra.insert(k.to_string(), v.clone());
        }
    }
}

fn copy_i18n_fields(entry: &Value, extra: &mut Map<String, Value>) {
    let Some(obj) = entry.as_object() else { return };
    const FIELDS: [&str; 5] = ["name", "series", "author", "description", "group"];
    for (k, v) in obj {
        let Some((field, rest)) = k.split_once('_') else {
            continue;
        };
        if rest.is_empty() || !FIELDS.contains(&field) {
            continue;
        }
        // `author_url` 是地址不是译名，上面那个循环已经单独搬过了。
        if k == "author_url" {
            continue;
        }
        extra.entry(k.clone()).or_insert_with(|| v.clone());
    }
}

/// The sidecar fields written next to an installed voice.
struct VoiceConfig<'a> {
    name: &'a str,
    online_id: &'a str,
    index_path: &'a str,
    source: &'a str,
    official: bool,
    extra: &'a Map<String, Value>,
}

fn write_voice_config(
    dest_dir: &Path,
    dest_pth: &Path,
    config: VoiceConfig,
) -> Result<Value, String> {
    let VoiceConfig {
        name,
        online_id,
        index_path,
        source,
        official,
        extra,
    } = config;
    let mut side = Map::new();
    side.insert("name".into(), json!(name));
    side.insert(
        "file".into(),
        json!(dest_pth.file_name().and_then(|s| s.to_str()).unwrap_or("")),
    );
    side.insert("source".into(), json!(source));
    side.insert("online_id".into(), json!(online_id));
    side.insert("fabric_official".into(), json!(official));
    if !index_path.is_empty() {
        side.insert("index".into(), json!(index_path));
        if !extra.contains_key("index_files") {
            side.insert("index_files".into(), json!([index_path]));
        }
    }
    for (k, v) in extra {
        if !side.contains_key(k) {
            side.insert(k.clone(), v.clone());
        }
    }
    trm_app_protocol::discovery::write_json(&dest_dir.join("config.json"), &side)
        .map_err(|e| e.message)?;
    Ok(json!({
        "name": name,
        "path": dest_pth.to_string_lossy(),
        "file": dest_pth.file_name().and_then(|s| s.to_str()).unwrap_or(""),
        "dir": dest_pth.parent().unwrap_or(dest_dir).to_string_lossy(),
        "index": index_path,
        "source": "user_data",
        "online_id": online_id,
    }))
}

/// 每次安装一份独立的解压目录，并发装两个音色才不会互相踩。
fn unique_voice_extract_dir(root: &Path, voice_id: &str) -> PathBuf {
    static SEQ: AtomicU64 = AtomicU64::new(1);
    let seq = SEQ.fetch_add(1, Ordering::Relaxed);
    let safe: String = voice_id
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '-' || c == '_' {
                c
            } else {
                '_'
            }
        })
        .take(48)
        .collect();
    let safe = if safe.is_empty() {
        "voice".to_string()
    } else {
        safe
    };
    paths::update_cache(root).join(format!("voice_extract_{safe}_{}_{seq}", std::process::id()))
}

fn retain_voice_files(
    old: &Path,
    new: &Path,
    excluded: &[&std::ffi::OsStr],
) -> std::io::Result<()> {
    fs::create_dir_all(new)?;
    for entry in fs::read_dir(old)? {
        let entry = entry?;
        let name = entry.file_name();
        if excluded.contains(&name.as_os_str()) {
            continue;
        }
        let kind = entry.file_type()?;
        let destination = new.join(name);
        if kind.is_dir() {
            retain_voice_files(&entry.path(), &destination, &[])?;
        } else if kind.is_file() {
            fs::hard_link(entry.path(), &destination)
                .or_else(|_| fs::copy(entry.path(), &destination).map(|_| ()))?;
        } else {
            return Err(std::io::Error::other(
                "Could not retain the existing voice files.",
            ));
        }
    }
    Ok(())
}

fn commit_community_voice(
    dest: &Path,
    incoming: &Path,
    backup: &Path,
    replacing: bool,
) -> Result<(), String> {
    if !replacing {
        if dest.exists() {
            return Err(crate::i18n::t("s.communityVoiceOccupied"));
        }
        return fs::rename(incoming, dest).map_err(|e| e.to_string());
    }
    fs::rename(dest, backup).map_err(|e| e.to_string())?;
    if let Err(error) = fs::rename(incoming, dest) {
        if let Err(restore) = fs::rename(backup, dest) {
            return Err(format!(
                "Could not install the update. The original voice is at {}. {restore}",
                backup.display()
            ));
        }
        return Err(error.to_string());
    }
    let _ = fs::remove_dir_all(backup);
    Ok(())
}

/// Install a local voice_pack zip into User_Data/models/<id>/.
/// `entry` 是清单里那条（广场下载时有，本地导入 zip 时没有）。它带着
/// `name_i18n` 之类的多语言字段，装进本地 `config.json` 才能让模型页按当前
/// 语言显示名字。
#[allow(clippy::too_many_arguments)]
pub fn install_voice_pack_zip(
    root: &Path,
    zip_path: &Path,
    voice_id: &str,
    display_name: &str,
    official: bool,
    entry: Option<&Value>,
) -> Result<Value, String> {
    if !zip_path.is_file() {
        return Err(crate::i18n::te("s.760364197e", &(zip_path.display())));
    }
    // 以前按壳进程 pid 共用一个解压目录。广场允许同时下多个音色（26.8.24
    // 一秒内点了 Serika-JP 和 Serika-ZH），两个 zip 解到同一处、一个装完
    // remove_dir_all 另一个还在写，Windows 就报目录被占用。
    let tmp = unique_voice_extract_dir(root, voice_id);
    let _ = fs::remove_dir_all(&tmp);
    fs::create_dir_all(&tmp).map_err(|e| e.to_string())?;
    let result = (|| {
        let unpacked = tmp.join("unpacked");
        safe_extract_zip(zip_path, &unpacked)?;
        let content = find_content_root(&unpacked);
        let package = entry.map(Package::from_entry).transpose()?.flatten();
        let known_voices = package
            .as_ref()
            .map(|_| community_catalog::installed_voices(root));
        let installed = package
            .as_ref()
            .zip(known_voices.as_deref())
            .and_then(|(package, known)| package.installed(known));
        let pth = find_first(&content, "pth").ok_or_else(|| crate::i18n::t("s.41e7454584"))?;
        let size = pth.metadata().map(|m| m.len()).unwrap_or(0);
        if size < MIN_PTH_BYTES {
            return Err(crate::i18n::t("s.713173a2d7"));
        }
        // optional pack config
        let pack_cfg = {
            let cfg = content.join("config.json");
            if cfg.is_file() {
                fs::read_to_string(cfg)
                    .ok()
                    .and_then(|s| serde_json::from_str::<Value>(&s).ok())
                    .and_then(|v| v.as_object().cloned())
                    .unwrap_or_default()
            } else {
                Map::new()
            }
        };
        let vid = if let Some(installed) = installed {
            installed.id.clone()
        } else if let Some(package) = &package {
            package.model_id()
        } else {
            safe_model_dir_name(if !voice_id.is_empty() {
                voice_id
            } else if let Some(s) = pack_cfg
                .get("voice_id")
                .or_else(|| pack_cfg.get("id"))
                .and_then(|v| v.as_str())
            {
                s
            } else if !display_name.is_empty() {
                display_name
            } else {
                zip_path
                    .file_stem()
                    .and_then(|s| s.to_str())
                    .unwrap_or("voice")
            })?
        };
        let online_id = installed
            .map(|voice| voice.config_text("online_id"))
            .filter(|id| !id.is_empty())
            .unwrap_or_else(|| {
                package
                    .as_ref()
                    .map_or(vid.as_str(), |package| package.asset_id)
            });
        let name = if let Some(previous_name) = installed
            .map(|voice| voice.config_text("name"))
            .filter(|name| !name.is_empty())
        {
            previous_name.to_owned()
        } else if !display_name.is_empty() {
            display_name.to_string()
        } else {
            pack_cfg
                .get("name")
                .and_then(|v| v.as_str())
                .unwrap_or(&vid)
                .to_string()
        };
        let dest_dir = paths::models_dir(root).join(&vid);
        let work_dir = if package.is_some() {
            tmp.join("ready")
        } else {
            dest_dir.clone()
        };
        if work_dir.is_dir() {
            // clear previous
            for e in fs::read_dir(&work_dir).map_err(|e| e.to_string())? {
                let p = e.map_err(|e| e.to_string())?.path();
                if p.is_file() {
                    let _ = fs::remove_file(&p);
                } else if p.is_dir() {
                    let _ = fs::remove_dir_all(&p);
                }
            }
        }
        fs::create_dir_all(&work_dir).map_err(|e| e.to_string())?;
        let zip_model_file = pth.file_name().unwrap_or_default();
        let lower_extension = Path::new(zip_model_file).with_extension("pth");
        let model_file = if let Some(voice) = installed {
            voice.pth.file_name().unwrap_or_default()
        } else if package.is_some() {
            lower_extension.as_os_str()
        } else {
            zip_model_file
        };
        let dest_pth = dest_dir.join(model_file);
        let mut extra = Map::new();
        if let Some(previous) = installed {
            retain_voice_files(
                &dest_dir,
                &work_dir,
                &[model_file, std::ffi::OsStr::new("config.json")],
            )
            .map_err(|e| e.to_string())?;
            extra = previous.config.clone();
        }
        let work_pth = work_dir.join(model_file);
        if package.is_some() {
            fs::rename(&pth, &work_pth)
        } else {
            fs::copy(&pth, &work_pth).map(|_| ())
        }
        .map_err(|e| crate::i18n::te("s.8c8dade1e1", &e))?;

        let previous_index = extra
            .get("index")
            .and_then(Value::as_str)
            .map(str::to_owned);
        let mut index_path = previous_index.clone().unwrap_or_default();
        if let Some(idx) = find_first(&content, "index") {
            if idx.metadata().map(|m| m.len()).unwrap_or(0) > 1000 {
                let name = idx.file_name().unwrap_or_default();
                let mut work_idx = work_dir.join(name);
                if let Some(package) = &package {
                    if work_idx.exists() {
                        work_idx = work_dir.join(format!("{}.index", package.staging_id()));
                    }
                    if !work_idx.exists() {
                        fs::rename(&idx, &work_idx).map_err(|e| e.to_string())?;
                    }
                    let file = dest_dir.join(work_idx.file_name().unwrap_or_default());
                    let binding = file.to_string_lossy().into_owned();
                    if previous_index.is_none() {
                        index_path = binding.clone();
                    }
                    let files = extra.entry("index_files").or_insert_with(|| json!([]));
                    if let Some(files) = files.as_array_mut() {
                        if !files.iter().any(|path| path.as_str() == Some(&binding)) {
                            files.push(json!(binding));
                        }
                    }
                } else {
                    fs::copy(&idx, &work_idx).map_err(|e| e.to_string())?;
                    index_path = work_idx
                        .canonicalize()
                        .unwrap_or(work_idx)
                        .to_string_lossy()
                        .into_owned();
                }
            }
        }
        // cover
        for name in ["cover.png", "cover.jpg", "cover.jpeg", "cover.webp"] {
            let c = content.join(name);
            if c.is_file() {
                let target = work_dir.join(name);
                if !target.exists() {
                    let _ = fs::copy(&c, target);
                }
                break;
            }
        }
        // copy profiles if present
        let prof_src = content.join("profiles");
        if prof_src.is_dir() {
            let prof_dst = work_dir.join("profiles");
            let _ = fs::create_dir_all(&prof_dst);
            if let Ok(rd) = fs::read_dir(&prof_src) {
                for e in rd.flatten() {
                    let p = e.path();
                    if p.is_file() {
                        let target = prof_dst.join(p.file_name().unwrap_or_default());
                        if !target.exists() {
                            let _ = fs::copy(&p, target);
                        }
                    }
                }
            }
        }

        // 包内 config.json 先抄：官方包自己带作者。空串不能当「已有」——
        // 第三方 zip 经常写 `"author": ""`，以前 contains_key 为真就把清单
        // 里的真作者挡掉，模型页变成「作者 : —」。
        merge_voice_meta(&mut extra, &Value::Object(pack_cfg.clone()));
        if let Some(c) = pack_cfg.get("cover").filter(|v| value_is_filled(v)) {
            extra.entry("cover").or_insert_with(|| c.clone());
        }
        // 作者 / 主页 / 来源 / 日期 / 多作者数组多半只写在清单里。
        if let Some(e) = entry {
            merge_voice_meta(&mut extra, e);
        }
        // 第三方 zip 里没有 cover，封面 URL 只在清单 —— 不补上，安装后的
        // 模型页/首页就永远没有封面（官方包自带 cover 已优先，不受影响）。
        if !extra.contains_key("cover") {
            if let Some(v) = entry.and_then(entry_cover) {
                extra.insert("cover".into(), v);
            }
        }
        // 多语言字段：清单里那条优先（广场下载走这条），包里自带的兜底
        // （第三方 zip 自己写的 config.json）。
        if let Some(e) = entry {
            copy_i18n_fields(e, &mut extra);
        }
        copy_i18n_fields(&Value::Object(pack_cfg.clone()), &mut extra);
        let source = if official {
            "online_pack"
        } else {
            "thirdparty_pack"
        };
        if let Some(package) = &package {
            extra.insert("community_asset_id".into(), json!(package.asset_id));
            extra.insert("community_version_id".into(), json!(package.version_id));
            if let Some(license) = entry.and_then(|entry| entry.get("license")) {
                extra.insert("license".into(), license.clone());
            }
        }
        let info = write_voice_config(
            &work_dir,
            &dest_pth,
            VoiceConfig {
                name: &name,
                online_id,
                index_path: &index_path,
                source,
                official,
                extra: &extra,
            },
        )?;
        if package.is_some() {
            let backup = tmp.with_extension("previous");
            commit_community_voice(&dest_dir, &work_dir, &backup, installed.is_some())?;
        }
        Ok(info)
    })();
    let _ = fs::remove_dir_all(&tmp);
    result
}

pub(crate) fn install_community_voice(
    root: &Path,
    asset_id: &str,
    version_id: &str,
    file_id: &str,
    package_path: &Path,
) -> Result<Value, String> {
    if !package_path.is_file() {
        return Err(crate::i18n::t("s.communityNeedZip"));
    }
    let _job = CommunityJob::start(asset_id)?;
    let entry = community_catalog::release_entry(asset_id, version_id, file_id)?;
    let package = Package::from_entry(&entry)?.ok_or_else(community_catalog::refresh_required)?;
    package.verify_file(package_path)?;
    let name = entry["name"].as_str().unwrap_or_default();
    install_voice_pack_zip(root, package_path, asset_id, name, false, Some(&entry))
}

/// Download + install one catalog voice entry.
pub fn install_voice_entry(app: AppHandle, root: PathBuf, entry: Value) -> Result<Value, String> {
    let id = entry
        .get("id")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let name = entry
        .get("name")
        .and_then(|v| v.as_str())
        .unwrap_or(&id)
        .to_string();
    let package = Package::from_entry(&entry)?;
    let official = package.is_none() && entry["official"].as_bool().unwrap_or(true);
    let community_job = package
        .as_ref()
        .map(|_| CommunityJob::start(&id))
        .transpose()?;
    let pack_url = if let Some(package) = &package {
        package
            .download_url()
            .inspect_err(|_| package.report_failure())?
    } else {
        entry["pack_url"].as_str().unwrap_or_default().to_owned()
    };
    let pth_url = entry
        .get("pth_url")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let sha = entry
        .get("sha256")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let size = entry
        .get("size_bytes")
        .and_then(|v| v.as_u64())
        .unwrap_or(0);

    // download_request skips verification when the expected hash is empty.
    // A .pth is an untrusted pickle — it must never be installed unverified,
    // whatever the catalog happens to contain.
    if sha.chars().filter(|c| c.is_ascii_hexdigit()).count() != 64 {
        crate::logging::shell_log!(format!("store install reject id={id}: missing sha256"));
        return Err(crate::i18n::te("s.40dc667415", &(id)));
    }

    crate::logging::shell_log!(format!(
        "store install start id={id} official={official} form={} size={size}",
        if !pack_url.is_empty() {
            "pack"
        } else {
            "files"
        }
    ));

    let emit = |phase: &str, done: u64, total: u64, message: &str| {
        let _ = crate::diagnostics::emit(
            &app,
            "store-progress",
            store_progress_payload(&id, phase, done, total, message),
        );
    };

    emit(
        "start",
        0,
        size.max(1),
        &crate::i18n::te("s.1cf582864a", &(name)),
    );

    // 第三方一律先落暂存区，下完不装 —— .pth 是 pickle，加载即执行代码，
    // 而它来自社区站点不是我们的仓库。哈希只能证明「下到的就是清单里那个」，
    // 证明不了那个文件本身干净。让用户自己先看一眼。
    let stage_only = !official;

    // HF 清单写规范域；下载时扩成镜像列表 —— 见 `voice_download_urls`。
    if !pack_url.is_empty() {
        let stage_id = package
            .as_ref()
            .map(Package::staging_id)
            .map(Ok)
            .unwrap_or_else(|| safe_model_dir_name(if id.is_empty() { &name } else { &id }))?;
        let cache = if stage_only {
            staged_dir(&root, &stage_id)?
        } else {
            paths::update_cache(&root).join("voice_packs")
        };
        fs::create_dir_all(&cache).map_err(|e| e.to_string())?;
        let zpath = cache.join(format!("{stage_id}.zip"));
        // This download's own flag — cancelling another voice must not touch it.
        let cancel_flag = community_job
            .as_ref()
            .map(|job| job.cancel.clone())
            .unwrap_or_else(|| cancel_flag_for(&id));

        let app2 = app.clone();
        let id2 = id.clone();
        let progress: download::ProgressFn = Arc::new(move |done, total, msg| {
            let _ = app2.emit(
                "store-progress",
                store_progress_payload(&id2, "download", done, total, &progress_message(msg)),
            );
        });

        let urls = voice_download_urls(&root, &pack_url);
        let cancelled = cancel_flag.clone();
        let res = download::download_request(
            DownloadRequest {
                urls,
                root: Some(root.clone()),
                dest: zpath.clone(),
                expected_sha256: sha,
                size_hint: size,
                connections: None,
                kind: DownloadKind::VoicePack,
            },
            cancel_flag,
            Some(progress),
        );
        if community_job.is_none() {
            drop_cancel_flag(&id);
        }
        if let Some(package) = &package {
            if res.is_err() && !cancelled.load(std::sync::atomic::Ordering::Relaxed) {
                package.report_failure();
            }
        }
        res?;
        if let Some(package) = &package {
            if let Err(error) = package.verify_size(&zpath) {
                let _ = fs::remove_file(&zpath);
                package.report_failure();
                return Err(error);
            }
        }
        if stage_only {
            emit("staged", 1, 1, &crate::i18n::t("s.1245a7db42"));
            return Ok(json!({
                "staged": true,
                "voice_id": id,
                "dir": cache.to_string_lossy(),
                "file": zpath.file_name().and_then(|s| s.to_str()).unwrap_or(""),
            }));
        }
        emit("extract", 0, 1, &crate::i18n::t("s.6b42cff431"));
        let info = install_voice_pack_zip(&root, &zpath, &id, &name, official, Some(&entry))?;
        emit("done", 1, 1, &crate::i18n::t("s.f423573349"));
        return Ok(info);
    }

    if pth_url.is_empty() {
        return Err(crate::i18n::t("s.5ca65185f2"));
    }
    // multi-file install
    let vid = safe_model_dir_name(if id.is_empty() { &name } else { &id })?;
    let cache = if stage_only {
        staged_dir(&root, if id.is_empty() { &name } else { &id })?
    } else {
        paths::update_cache(&root).join("voices").join(&vid)
    };
    fs::create_dir_all(&cache).map_err(|e| e.to_string())?;
    let pth_tmp = cache.join(format!("{vid}.pth"));
    // 暂存模式下先不建音色目录 —— 用户可能看完就删，不该留一个空目录在
    // 音色库里让人以为装过。
    let dest_dir = paths::models_dir(&root).join(&vid);
    if !stage_only {
        fs::create_dir_all(&dest_dir).map_err(|e| e.to_string())?;
    }

    let cancel = cancel_flag_for(&id);
    let app2 = app.clone();
    let id2 = id.clone();
    let progress: download::ProgressFn = Arc::new(move |done, total, msg| {
        let _ = app2.emit(
            "store-progress",
            store_progress_payload(&id2, "pth", done, total, &progress_message(msg)),
        );
    });
    if let Err(e) = download::download_request(
        DownloadRequest {
            urls: voice_download_urls(&root, &pth_url),
            root: Some(root.clone()),
            dest: pth_tmp.clone(),
            expected_sha256: sha,
            // 0 而不是 size：voice_files 的 size_bytes 是 pth + index 的合计
            // （商店要显示用户实际下载的总量），拿它当单个 pth 的进度分母，
            // 进度会一直卡在一成左右然后突然跳完。Content-Length 有，够用。
            size_hint: 0,
            connections: None,
            kind: DownloadKind::VoicePack,
        },
        cancel.clone(),
        Some(progress),
    ) {
        drop_cancel_flag(&id);
        return Err(e);
    }
    if pth_tmp.metadata().map(|m| m.len()).unwrap_or(0) < MIN_PTH_BYTES {
        drop_cancel_flag(&id);
        return Err(crate::i18n::t("s.281cb87781"));
    }

    if stage_only {
        // index 也一并拉到暂存区，用户要看就一次看全，装的时候也不用再联网。
        if let Some(iu) = entry.get("index_url").and_then(|v| v.as_str()) {
            if !iu.is_empty() {
                let idx_sha = entry
                    .get("index_sha256")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                let _ = download::download_request(
                    DownloadRequest {
                        urls: index_urls(&root, iu),
                        root: Some(root.clone()),
                        dest: cache.join(format!("{vid}.index")),
                        expected_sha256: idx_sha,
                        size_hint: 0,
                        connections: Some(1),
                        kind: DownloadKind::Generic,
                    },
                    cancel.clone(),
                    None,
                );
            }
        }
        emit("staged", 1, 1, &crate::i18n::t("s.1245a7db42"));
        drop_cancel_flag(&id);
        return Ok(json!({
            "staged": true,
            "voice_id": id,
            "dir": cache.to_string_lossy(),
            "file": pth_tmp.file_name().and_then(|s| s.to_str()).unwrap_or(""),
        }));
    }

    // clear old pths
    if let Ok(rd) = fs::read_dir(&dest_dir) {
        for e in rd.flatten() {
            let p = e.path();
            if p.extension()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .eq_ignore_ascii_case("pth")
            {
                let _ = fs::remove_file(p);
            }
        }
    }
    let dest_pth = dest_dir.join(format!("{vid}.pth"));
    if let Err(e) = fs::copy(&pth_tmp, &dest_pth) {
        drop_cancel_flag(&id);
        return Err(e.to_string());
    }

    let mut index_path = String::new();
    if let Some(iu) = entry.get("index_url").and_then(|v| v.as_str()) {
        if !iu.is_empty() {
            let idx_tmp = cache.join(format!("{vid}.index"));
            // 清单带了 index 的哈希就校验。index 不是 pickle，风险比 pth 低，
            // 所以缺哈希时不像 pth 那样硬拒；但既然发布前验证过、值也记下来了，
            // 就没有理由不比对。
            let idx_sha = entry
                .get("index_sha256")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let _ = download::download_request(
                DownloadRequest {
                    urls: index_urls(&root, iu),
                    root: Some(root.clone()),
                    dest: idx_tmp.clone(),
                    expected_sha256: idx_sha,
                    size_hint: 0,
                    connections: Some(1),
                    kind: DownloadKind::Generic,
                },
                cancel.clone(),
                None,
            );
            if idx_tmp.is_file() && idx_tmp.metadata().map(|m| m.len()).unwrap_or(0) > 1000 {
                let dest_idx = dest_dir.join(format!("{vid}.index"));
                let _ = fs::copy(&idx_tmp, &dest_idx);
                index_path = dest_idx.to_string_lossy().into_owned();
            }
        }
    }

    let mut extra = Map::new();
    merge_voice_meta(&mut extra, &entry);
    copy_i18n_fields(&entry, &mut extra);
    // 清单封面（voice_files 形态的第三方也没有包内 cover，全靠这一行）。
    if let Some(v) = entry_cover(&entry) {
        extra.insert("cover".into(), v);
    }
    let source = if official {
        "online_files"
    } else {
        "thirdparty_files"
    };
    let info = write_voice_config(
        &dest_dir,
        &dest_pth,
        VoiceConfig {
            name: &name,
            online_id: &vid,
            index_path: &index_path,
            source,
            official,
            extra: &extra,
        },
    );
    drop_cancel_flag(&id);
    let info = info?;
    emit("done", 1, 1, &crate::i18n::t("s.f423573349"));
    Ok(info)
}

// ---------------------------------------------------------------------------
// 第三方音色：下载完不自动装
// ---------------------------------------------------------------------------
//
// 第三方 .pth 是 pickle，加载即执行代码。哈希校验只能保证「你下到的就是清单
// 里那个文件」，不能保证那个文件本身安全 —— 清单里的地址指向社区站点，不是
// 我们的仓库。所以第三方一律先落到暂存区，用户自己看过再决定装不装。
//
// 官方源不走这条路：那些包是我们自己传的、自己签的哈希，没有中间环节。

/// 暂存区：`User_Data/downloads/<voice_id>/`。
///
/// 放在 User_Data 而不是缓存目录，因为用户要能用资源管理器找到它、能自己删。
/// 缓存目录是我们随时会清的地方，把用户要审查的东西放那儿是不负责任的。
pub fn staged_dir(root: &Path, voice_id: &str) -> Result<PathBuf, String> {
    let vid = safe_model_dir_name(voice_id)?;
    Ok(paths::user_data(root).join("downloads").join(vid))
}

/// 暂存区里有没有可安装的东西。zip 或 pth 有一个就算。
fn staged_payload(dir: &Path) -> Option<PathBuf> {
    let rd = fs::read_dir(dir).ok()?;
    let mut zip = None;
    let mut pth = None;
    for e in rd.flatten() {
        let p = e.path();
        match p
            .extension()
            .and_then(|s| s.to_str())
            .map(str::to_ascii_lowercase)
        {
            Some(ref x) if x == "zip" => zip = Some(p),
            Some(ref x) if x == "pth" => pth = Some(p),
            _ => {}
        }
    }
    zip.or(pth)
}

/// 每个音色的暂存状态，给商店界面决定按钮显示什么。
pub fn staged_status(root: &Path) -> Value {
    let base = paths::user_data(root).join("downloads");
    let mut out = Map::new();
    if let Ok(rd) = fs::read_dir(&base) {
        for e in rd.flatten() {
            let p = e.path();
            if !p.is_dir() {
                continue;
            }
            let Some(id) = p.file_name().and_then(|s| s.to_str()) else {
                continue;
            };
            if let Some(f) = staged_payload(&p) {
                let size = f.metadata().map(|m| m.len()).unwrap_or(0);
                out.insert(
                    id.to_string(),
                    json!({
                        "dir": p.to_string_lossy(),
                        "file": f.file_name().and_then(|s| s.to_str()).unwrap_or(""),
                        "size_bytes": size,
                    }),
                );
            }
        }
    }
    Value::Object(out)
}

/// 在资源管理器里打开某个音色的暂存目录。
pub fn reveal_staged(root: &Path, voice_id: &str) -> Result<(), String> {
    let dir = staged_dir(root, voice_id)?;
    if !dir.is_dir() {
        return Err(crate::i18n::t("s.0c6c58c683"));
    }
    crate::shell_extras::reveal(&dir.join("x"))
}

/// 丢掉暂存的文件（用户看完决定不装）。
pub fn discard_staged(root: &Path, voice_id: &str) -> Result<(), String> {
    let dir = staged_dir(root, voice_id)?;
    if dir.is_dir() {
        fs::remove_dir_all(&dir).map_err(|e| crate::i18n::te("s.80b25fdbcd", &(e)))?;
    }
    Ok(())
}

/// 把暂存的文件真正装进音色库。
///
/// `entry` 还是清单里那一条 —— 名字、标签、index 地址都在里面，装的时候要用。
pub fn install_staged(app: AppHandle, root: PathBuf, entry: Value) -> Result<Value, String> {
    let id = entry
        .get("id")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let name = entry
        .get("name")
        .and_then(|v| v.as_str())
        .unwrap_or(&id)
        .to_string();

    let package = Package::from_entry(&entry)?;
    let official = package.is_none() && entry["official"].as_bool().unwrap_or(false);
    let _community_job = package
        .as_ref()
        .map(|_| CommunityJob::start(&id))
        .transpose()?;
    let (dir, payload) = if let Some(package) = &package {
        let stage_id = package.staging_id();
        let dir = staged_dir(&root, &stage_id)?;
        let payload = dir.join(format!("{stage_id}.zip"));
        if !payload.is_file() {
            return Err(crate::i18n::t("s.361cb27e7b"));
        }
        package.verify_file(&payload)?;
        (dir, payload)
    } else {
        let dir = staged_dir(&root, if id.is_empty() { &name } else { &id })?;
        let payload = staged_payload(&dir).ok_or_else(|| crate::i18n::t("s.361cb27e7b"))?;
        (dir, payload)
    };

    let emit = |phase: &str, message: &str| {
        let _ = crate::diagnostics::emit(
            &app,
            "store-progress",
            json!({ "voice_id": id, "phase": phase, "done": 1, "total": 1,
                    "percent": 100, "message": message }),
        );
    };
    emit("extract", &crate::i18n::t("s.e0ce99ef5b"));

    let is_zip = payload
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| s.eq_ignore_ascii_case("zip"))
        .unwrap_or(false);

    let info = if is_zip {
        install_voice_pack_zip(&root, &payload, &id, &name, official, Some(&entry))?
    } else {
        install_staged_files(&root, &dir, &payload, &id, &name, official, &entry)?
    };
    // 装完就把暂存清掉，不然用户的 User_Data 会慢慢堆满几百 MB 的重复文件。
    let _ = fs::remove_dir_all(&dir);
    emit("done", &crate::i18n::t("s.f423573349"));
    Ok(info)
}

/// 多文件形态（pth + 可选 index）的暂存安装。
#[allow(clippy::too_many_arguments)]
fn install_staged_files(
    root: &Path,
    dir: &Path,
    pth: &Path,
    id: &str,
    name: &str,
    official: bool,
    entry: &Value,
) -> Result<Value, String> {
    let vid = safe_model_dir_name(if id.is_empty() { name } else { id })?;
    let dest_dir = paths::models_dir(root).join(&vid);
    fs::create_dir_all(&dest_dir).map_err(|e| e.to_string())?;

    // 换音色前先清掉旧的 pth，否则目录里会同时躺着两个模型。
    if let Ok(rd) = fs::read_dir(&dest_dir) {
        for e in rd.flatten() {
            let p = e.path();
            if p.extension()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .eq_ignore_ascii_case("pth")
            {
                let _ = fs::remove_file(p);
            }
        }
    }
    let dest_pth = dest_dir.join(format!("{vid}.pth"));
    fs::copy(pth, &dest_pth).map_err(|e| crate::i18n::te("s.afcf23635f", &(e)))?;

    let mut index_path = String::new();
    if let Ok(rd) = fs::read_dir(dir) {
        for e in rd.flatten() {
            let p = e.path();
            if p.extension()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .eq_ignore_ascii_case("index")
            {
                let dest_idx = dest_dir.join(format!("{vid}.index"));
                if fs::copy(&p, &dest_idx).is_ok() {
                    index_path = dest_idx.to_string_lossy().into_owned();
                }
                break;
            }
        }
    }

    let mut extra = Map::new();
    for k in [
        "author",
        "author_url",
        "authors",
        "source_url",
        "date",
        "series",
        "group",
    ] {
        if let Some(v) = entry.get(k) {
            extra.insert(k.to_string(), v.clone());
        }
    }
    copy_i18n_fields(entry, &mut extra);
    // 暂存安装走的也是清单 entry —— 封面同样要补，否则装完没封面。
    if let Some(v) = entry_cover(entry) {
        extra.insert("cover".into(), v);
    }
    let source = if official {
        "online_files"
    } else {
        "thirdparty_files"
    };
    write_voice_config(
        &dest_dir,
        &dest_pth,
        VoiceConfig {
            name,
            online_id: &vid,
            index_path: &index_path,
            source,
            official,
            extra: &extra,
        },
    )
}

/// Cancel one voice's download, or every in-flight one when `id` is empty.
pub fn cancel_store_download(id: &str) {
    let g = STORE_CANCELS.lock().unwrap_or_else(|e| e.into_inner());
    let Some(map) = g.as_ref() else { return };
    if id.is_empty() {
        for f in map.values() {
            f.store(true, Ordering::SeqCst);
        }
    } else if let Some(f) = map.get(id) {
        f.store(true, Ordering::SeqCst);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn community_zip_updates_preserve_the_existing_model_path_and_local_settings() {
        use std::io::Write;

        let root = crate::testutil::scratch("community-voice-update");
        let model_dir = paths::models_dir(&root).join("legacy-voice");
        fs::create_dir_all(model_dir.join("profiles")).unwrap();
        let original = model_dir.join("original.pth");
        fs::write(&original, b"old weights").unwrap();
        let profile = model_dir.join("profiles/user.tmvp");
        fs::write(&profile, b"user settings").unwrap();
        let index = model_dir.join("custom.index");
        fs::write(&index, b"user index").unwrap();
        let config = model_dir.join("config.json");
        fs::write(
            &config,
            json!({
                "name": "My voice",
                "online_id": "legacy-voice",
                "active_profile": "user",
                "index": index,
                "index_files": [index],
                "pitch": 3
            })
            .to_string(),
        )
        .unwrap();

        let archive = root.join("incoming.zip");
        let bytes = vec![3u8; 210_000];
        let mut zip = zip::ZipWriter::new(fs::File::create(&archive).unwrap());
        let options = zip::write::SimpleFileOptions::default();
        zip.start_file("different-filename.PTH", options).unwrap();
        zip.write_all(&bytes).unwrap();
        zip.start_file("pack.index", options).unwrap();
        zip.write_all(&[2u8; 1024]).unwrap();
        zip.finish().unwrap();
        let mut entry = json!({
            "id": "public-asset",
            "community_version_id": "release-v2",
            "community_file_id": "zip-file",
            "community_package_path": "models/model.zip",
            "legacy_catalog_id": "legacy-voice",
            "size_bytes": fs::metadata(&archive).unwrap().len(),
            "sha256": format!("{:x}", sha2::Sha256::digest(fs::read(&archive).unwrap())),
        });
        let info = install_voice_pack_zip(
            &root,
            &archive,
            "public-asset",
            "Catalog name",
            false,
            Some(&entry),
        )
        .unwrap();
        assert_eq!(info["path"], original.to_string_lossy().as_ref());
        assert_eq!(fs::read(&original).unwrap(), bytes);
        assert_eq!(fs::read(profile).unwrap(), b"user settings");
        assert_eq!(fs::read(&index).unwrap(), b"user index");
        assert!(model_dir.join("pack.index").is_file());
        let side = crate::voices::read_sidecar(&model_dir);
        assert_eq!(side["name"], "My voice");
        assert_eq!(side["active_profile"], "user");
        assert_eq!(side["pitch"], 3);
        assert_eq!(side["online_id"], "legacy-voice");
        assert_eq!(side["community_asset_id"], "public-asset");
        assert_eq!(side["community_version_id"], "release-v2");
        assert_eq!(side["index"], index.to_string_lossy().as_ref());
        assert_eq!(side["index_files"].as_array().unwrap().len(), 2);

        let mut entries = vec![entry.clone()];
        community_catalog::annotate_installed(&root, &mut entries);
        assert_eq!(entries[0]["installed"], true);
        assert_eq!(entries[0]["update_available"], false);
        assert_eq!(entries[0]["installed_voice_id"], "legacy-voice");

        entry["community_version_id"] = json!("release-v3");
        fs::write(&archive, b"invalid ZIP").unwrap();
        assert!(install_voice_pack_zip(
            &root,
            &archive,
            "public-asset",
            "Catalog name",
            false,
            Some(&entry),
        )
        .is_err());
        assert_eq!(fs::read(&original).unwrap(), bytes);
        assert_eq!(
            crate::voices::read_sidecar(&model_dir)["community_version_id"],
            "release-v2"
        );
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn community_keeps_an_empty_snapshot_separate_from_the_legacy_lists() {
        let root = crate::testutil::scratch("community-legacy-catalog");
        paths::ensure_user_dirs(&root).unwrap();
        fs::write(
            cache_catalog_path(&root),
            json!({
                "voices": [{"id": "official-voice", "pack_url": "https://example.org/one.zip"}],
                "thirdparty_voices": [{"id": "other-voice", "pth_url": "https://example.org/two.pth"}]
            })
            .to_string(),
        )
        .unwrap();
        trm_app_protocol::discovery::write_json(
            &paths::user_data(&root).join("community_catalog_cache.json"),
            &json!({ "url": "https://api.turingmirror.com/v1/community", "entries": [] }),
        )
        .unwrap();

        let community = community_catalog::catalog(&root, false);
        assert_eq!(community["source"], "cache");
        assert_eq!(community["voices"], json!([]));
        assert_eq!(community["thirdparty_voices"], json!([]));

        let legacy = fetch_legacy_store_catalog(&root, false);
        assert_eq!(legacy["voices"][0]["id"], "official-voice");
        assert_eq!(legacy["thirdparty_voices"][0]["id"], "other-voice");

        let combined = fetch_store_catalog(&root, false).unwrap();
        assert_eq!(combined["voices"], json!([]));
        assert_eq!(combined["thirdparty_voices"][0]["id"], "other-voice");
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn combined_catalog_prefers_community_versions_over_migrated_thirdparty_entries() {
        let community_entry = json!({
            "id": "community-voice", "legacy_catalog_id": "tp-migrated",
            "community_version_id": "release-v2", "installed": true,
            "update_available": true
        });
        let thirdparty_entry = json!({
            "id": "tp-external", "official": false,
            "pack_url": "https://example.org/voice.zip", "installed": true
        });
        let combined = merge_store_catalogs(
            json!({ "voices": [], "thirdparty_voices": [community_entry], "fetch_error": "" }),
            json!({
                "voices": [{ "id": "starter-voice" }],
                "thirdparty_voices": [
                    { "id": "tp-migrated" }, { "id": "community-voice" },
                    thirdparty_entry, thirdparty_entry
                ],
                "fetch_error": ""
            }),
        );
        assert_eq!(combined["voices"], json!([]));
        assert_eq!(
            combined["thirdparty_voices"],
            json!([community_entry, thirdparty_entry])
        );
        assert_eq!(combined["fetch_error"], "");
    }

    #[test]
    fn combined_catalog_keeps_available_thirdparty_entries_and_both_source_errors() {
        let combined = merge_store_catalogs(
            json!({ "voices": [], "thirdparty_voices": [], "fetch_error": "Community unavailable" }),
            json!({
                "thirdparty_voices": [{ "id": "tp-cached", "installed": false }],
                "fetch_error": "Third-party catalog could not refresh"
            }),
        );
        assert_eq!(combined["thirdparty_voices"][0]["id"], "tp-cached");
        assert_eq!(
            combined["fetch_error"],
            "Community unavailable\nThird-party catalog could not refresh"
        );
    }

    #[test]
    fn stale_catalog_inherits_bundled_translations_without_overwriting_remote() {
        let mut stale = json!({
            "thirdparty_voices": [
                {
                    "id": "tp-yuuka",
                    "name": "早濑优香",
                    "series": "蔚蓝档案",
                    "group": "研讨会",
                    "name_i18n": { "en-US": "Remote Yuuka" }
                }
            ]
        });
        let bundled = json!({
            "thirdparty_voices": [
                {
                    "id": "tp-yuuka",
                    "name_i18n": {
                        "en-US": "Hayase Yuuka",
                        "ja-JP": "早瀬ユウカ"
                    },
                    "series_i18n": {
                        "en-US": "Blue Archive",
                        "ja-JP": "ブルーアーカイブ"
                    },
                    "group_i18n": {
                        "en-US": "Seminar",
                        "ja-JP": "セミナー"
                    }
                }
            ]
        });

        merge_catalog_i18n(&mut stale, &bundled);
        let entry = &stale["thirdparty_voices"][0];
        assert_eq!(entry["name_i18n"]["en-US"], "Remote Yuuka");
        assert_eq!(entry["name_i18n"]["ja-JP"], "早瀬ユウカ");
        assert_eq!(entry["series_i18n"]["en-US"], "Blue Archive");
        assert_eq!(entry["group_i18n"]["ja-JP"], "セミナー");
    }

    /// 清单条目里的多语言字段必须一路走到本地 `config.json`。
    ///
    /// 英文环境下载 Chihaya Anon，模型页显示「千早爱音」就是因为这里断了。
    #[test]
    fn install_keeps_every_translated_name() {
        let entry = json!({
            "id": "Anon",
            "name": "千早爱音",
            "name_i18n": { "en-US": "Chihaya Anon", "ko-KR": "치하야 아논" },
            "name_en": "Chihaya Anon",
            "series_i18n": { "en-US": "MyGO!!!!!" },
            "author": "望月星逸",
            "author_url": "https://example.invalid/u",
            "sha256": "deadbeef",
        });
        let mut extra = Map::new();
        copy_i18n_fields(&entry, &mut extra);

        assert!(extra.contains_key("name_i18n"), "少了 name_i18n：{extra:?}");
        assert!(extra.contains_key("name_en"));
        assert!(extra.contains_key("series_i18n"));
        // 地址不是译名，`author_url` 不该被当成 author 的一个语言变体带走。
        assert!(!extra.contains_key("author_url"));
        // 白名单外的字段一个都不许混进来。
        assert!(!extra.contains_key("sha256"));
    }

    /// 作者主页和来源仓库都要从清单原样传下来。
    ///
    /// 第三方音色是别人的东西：装完之后「这是谁做的、从哪来的」必须还查得到，
    /// 否则用户想去提个 issue、想看看作者别的作品，一条路都没有。清单解析那张
    /// json! 表是白名单，少列一个字段这两条链接就永远到不了界面上。
    #[test]
    fn a_thirdparty_entry_keeps_both_of_its_links() {
        let v = parse_voice_entry(
            &json!({
                "id": "tp-x",
                "name": "某某",
                "pth_url": "https://example.invalid/a.pth",
                "author_url": "https://example.invalid/u/someone",
                "repo_url": "https://example.invalid/someone/voices",
            }),
            Some(false),
        )
        .expect("entry should parse");
        assert_eq!(
            v.get("author_url").and_then(|x| x.as_str()),
            Some("https://example.invalid/u/someone"),
        );
        // `repo_url` 是第三方手写 YAML 里的常见叫法，得认成 source_url。
        assert_eq!(
            v.get("source_url").and_then(|x| x.as_str()),
            Some("https://example.invalid/someone/voices"),
        );
    }

    /// 清单里只写了 `author`（没有 author_i18n 变体）时，装进 sidecar 的
    /// 也必须有作者 —— 以前 entry 兜底那张白名单只有 URL 两个字段，第三方
    /// zip 的包内 config.json 又几乎从不带 author，装完的「作者」一栏就是
    /// 空的。这条锁住兜底循环必须覆盖 author 本名。
    #[test]
    fn plain_author_from_entry_reaches_the_extra_map() {
        let entry = json!({
            "id": "tp-furina",
            "author": "ArkanDash",
            "date": "260731",
        });
        let mut extra = Map::new();
        merge_voice_meta(&mut extra, &entry);
        assert_eq!(
            extra.get("author").and_then(|v| v.as_str()),
            Some("ArkanDash"),
        );
        assert_eq!(extra.get("date").and_then(|v| v.as_str()), Some("260731"));
    }

    /// 第三方 zip 的包内 config.json 经常带 `"author": ""`。空串不能挡住清单。
    #[test]
    fn empty_pack_author_does_not_block_catalog_author() {
        let pack = json!({"author": "", "authors": [], "date": "   "});
        let catalog = json!({
            "author": "ArkanDash",
            "author_url": "https://huggingface.co/ArkanDash",
            "authors": [{"name": "A", "url": "https://example.invalid/a"}],
            "date": "260731",
        });
        let mut extra = Map::new();
        merge_voice_meta(&mut extra, &pack);
        merge_voice_meta(&mut extra, &catalog);
        assert_eq!(
            extra.get("author").and_then(|v| v.as_str()),
            Some("ArkanDash"),
        );
        assert_eq!(
            extra.get("author_url").and_then(|v| v.as_str()),
            Some("https://huggingface.co/ArkanDash"),
        );
        assert_eq!(extra.get("date").and_then(|v| v.as_str()), Some("260731"));
        let arr = extra
            .get("authors")
            .and_then(|v| v.as_array())
            .expect("authors");
        assert_eq!(arr.len(), 1);
    }

    #[test]
    fn unquoted_yaml_date_numbers_become_text() {
        assert_eq!(json_text(Some(&json!(260731))), "260731");
        assert_eq!(json_text(Some(&json!("260731"))), "260731");
        assert_eq!(json_text(None), "");
        let v = parse_voice_entry(
            &json!({
                "id": "tp-x",
                "pth_url": "https://example.invalid/a.pth",
                "date": 260731,
            }),
            Some(false),
        )
        .expect("entry");
        assert_eq!(v.get("date").and_then(|x| x.as_str()), Some("260731"));
    }

    /// `authors` 数组不是字符串，as_str 过滤会把它丢掉。
    #[test]
    fn authors_array_survives_meta_merge() {
        let catalog = json!({
            "authors": [
                {"name": "A", "url": "https://example.invalid/a"},
                {"name": "B"},
            ],
        });
        let mut extra = Map::new();
        merge_voice_meta(&mut extra, &catalog);
        let arr = extra
            .get("authors")
            .and_then(|v| v.as_array())
            .expect("authors");
        assert_eq!(arr.len(), 2);
    }

    /// 多作者的 `authors` 数组要原样透传到商店条目上 —— 前端在「作者主页」
    /// 一处展开让用户挑。数组缺失时不加键，保持老清单输出形状不变。
    #[test]
    fn authors_array_passes_through_when_present() {
        let with = parse_voice_entry(
            &json!({
                "id": "tp-duo",
                "pth_url": "https://example.invalid/a.pth",
                "authors": [
                    {"name": "A", "url": "https://example.invalid/a"},
                    {"name": "B"},
                ],
            }),
            None,
        )
        .expect("entry should parse");
        let arr = with
            .get("authors")
            .and_then(|v| v.as_array())
            .expect("authors kept");
        assert_eq!(arr.len(), 2);
        assert_eq!(
            arr[0].get("url").and_then(|x| x.as_str()),
            Some("https://example.invalid/a")
        );

        let without = parse_voice_entry(
            &json!({
                "id": "tp-solo",
                "pth_url": "https://example.invalid/b.pth",
            }),
            None,
        )
        .expect("entry should parse");
        assert!(!without.as_object().unwrap().contains_key("authors"));
    }

    /// 第三方条目的封面 URL 必须落进 sidecar 的 `cover` —— 漏掉这条，
    /// 装完的模型页/首页永远没有封面（第三方 zip 里没有 cover 文件，
    /// 官方包自带 cover 走的是另一条路）。曾整条漏写（1.4.6 起修的回归）。
    #[test]
    fn install_writes_catalog_cover() {
        let entry = json!({
            "id": "tp-miku",
            "name": "初音未来",
            "cover_url": "https://cnb.cool/Turing-Mirror/RVC-Fabric-Releases/-/releases/download/covers/tp-miku.jpg",
        });
        let mut extra = Map::new();
        if let Some(v) = entry_cover(&entry) {
            extra.insert("cover".into(), v);
        }
        assert_eq!(
            extra.get("cover").and_then(|v| v.as_str()).unwrap_or(""),
            "https://cnb.cool/Turing-Mirror/RVC-Fabric-Releases/-/releases/download/covers/tp-miku.jpg"
        );

        // 清单没有封面字段时不得产出空 cover。
        let mut none = Map::new();
        if let Some(v) = entry_cover(&json!({"id": "tp-x"})) {
            none.insert("cover".into(), v);
        }
        assert!(!none.contains_key("cover"), "空封面不该写进 sidecar");
    }

    /// 26.8.24 同时点 Serika-JP / Serika-ZH：解压目录必须按音色分开，不能
    /// 大家都写 `voice_extract_<pid>`。
    #[test]
    fn concurrent_installs_get_distinct_extract_dirs() {
        let root = Path::new(r"C:\App");
        let a = unique_voice_extract_dir(root, "Serika-JP");
        let b = unique_voice_extract_dir(root, "Serika-ZH");
        let c = unique_voice_extract_dir(root, "Serika-JP");
        assert_ne!(a, b);
        assert_ne!(a, c);
        let name = a.file_name().unwrap().to_string_lossy();
        assert!(name.contains("Serika-JP"), "{name}");
        assert!(name.starts_with("voice_extract_"));
    }

    /// 清单解析那张 json! 表是白名单，多语言字段以前全被它吃掉。
    #[test]
    fn catalog_entry_carries_all_locales_through() {
        let raw = json!({
            "id": "Anon",
            "name": "千早爱音",
            "pth_url": "https://example.invalid/a.pth",
            "group": "研讨会",
            "group_i18n": { "en-US": "Seminar" },
            "name_i18n": { "en-US": "Chihaya Anon", "ru-RU": "Тихая Анон" },
            "description_i18n": { "en-US": "From the official download" },
        });
        let out = parse_voice_entry(&raw, None).expect("条目应该解析得出来");
        assert_eq!(out.get("group").and_then(|v| v.as_str()), Some("研讨会"));
        assert_eq!(
            crate::i18n::pick_str_locale(&out, "group", "en-US"),
            "Seminar"
        );

        assert_eq!(
            crate::i18n::pick_str_locale(&out, "name", "en-US"),
            "Chihaya Anon"
        );
        // ru / ko / es / fr 以前根本没往下传 —— 只挑了 ja / en / zh_Hant 三个。
        assert_eq!(
            crate::i18n::pick_str_locale(&out, "name", "ru-RU"),
            "Тихая Анон"
        );
        // 没有译文的语言落回中文主名，不是空字符串。
        assert_eq!(
            crate::i18n::pick_str_locale(&out, "name", "zh-CN"),
            "千早爱音"
        );
        assert_eq!(
            crate::i18n::pick_str_locale(&out, "description", "en-US"),
            "From the official download"
        );
    }

    /// CNB 音色包不再挂 `/-/lfs/<sha>` 兜底 —— 那条路对 Release 附件必 404
    /// （只有 git-lfs 时代的老制品有效），挂上去只会用「404 拒绝」盖掉主源
    /// 的真实超时错误。没配镜像时，候选列表就是原 URL 一条。
    #[test]
    fn cnb_pack_has_no_dead_lfs_fallback() {
        let sha = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
        let url = "https://cnb.cool/Turing-Mirror/RVC-Fabric-Releases/-/releases/download/voices/Anon-v1.zip";
        let root = crate::testutil::scratch("store-lfs");
        let _ = std::fs::remove_dir_all(&root);
        let _ = std::fs::create_dir_all(crate::paths::user_data(&root));
        let list = voice_download_urls(&root, url);
        assert_eq!(list, vec![url.to_string()], "{list:?}");
        assert!(list.iter().all(|u| !u.contains("/-/lfs/")), "{list:?}");
        // sha 参数已不再参与 URL 扩展 —— 留这个断言提醒别把它加回来。
        assert!(!list.iter().any(|u| u.contains(&sha[..8])), "{list:?}");
    }

    /// 清单里配了仓库镜像时，CNB 音色包的同一个附件路径要搬到每个镜像基址
    /// 上 —— cnb.cool 首字节经常超时（26.8.26/1），没有备用源用户只能手动
    /// 点十几次重试。
    #[test]
    fn cnb_pack_is_mirrored_across_catalog_bases() {
        let url = "https://cnb.cool/Turing-Mirror/RVC-Fabric-Releases/-/releases/download/voices/Kei-v1.zip";
        let root = crate::testutil::scratch("store-mirror");
        let _ = std::fs::remove_dir_all(&root);
        let ud = crate::paths::user_data(&root);
        let _ = std::fs::create_dir_all(&ud);
        let mirror = "https://mirror.example.com/Turing-Mirror/RVC-Fabric-Releases";
        let cat = json!({
            "download_mirrors": { "lfs": [mirror] },
            "voices": [],
        });
        std::fs::write(
            crate::store::cache_catalog_path(&root),
            serde_json::to_string(&cat).unwrap(),
        )
        .unwrap();
        let list = voice_download_urls(&root, url);
        assert_eq!(list[0], url);
        assert!(
            list.iter()
                .any(|u| u == &format!("{mirror}/-/releases/download/voices/Kei-v1.zip")),
            "{list:?}"
        );
        assert!(list.iter().all(|u| !u.contains("/-/lfs/")), "{list:?}");
    }

    #[test]
    fn hf_pack_does_not_get_cnb_lfs() {
        let url = "https://huggingface.co/org/repo/resolve/main/a.zip";
        let root = crate::testutil::scratch("store-hf");
        let _ = std::fs::remove_dir_all(&root);
        let list = voice_download_urls(&root, url);
        assert!(list.iter().all(|u| !u.contains("/-/lfs/")), "{list:?}");
        assert!(list[0].contains("hf-cdn.sufy.com"));
    }

    #[test]
    fn store_progress_percent_is_float() {
        let p = store_progress_payload("tp-alice", "download", 100 * 1024, 80 * 1024 * 1024, "x");
        let pct = p.get("percent").and_then(|v| v.as_f64()).unwrap();
        assert!(pct > 0.1 && pct < 0.2, "{pct}");
    }

    #[test]
    fn cancelling_one_voice_leaves_the_others_running() {
        // A single global flag used to mean one cancel killed every in-flight
        // download, and that starting a second install reset the first one's
        // cancel state. Per-voice flags are what make 2-at-a-time safe.
        let a = cancel_flag_for("anon");
        let b = cancel_flag_for("soyo");
        assert!(!a.load(Ordering::SeqCst) && !b.load(Ordering::SeqCst));

        cancel_store_download("anon");
        assert!(a.load(Ordering::SeqCst), "target cancelled");
        assert!(!b.load(Ordering::SeqCst), "bystander untouched");

        cancel_store_download("");
        assert!(b.load(Ordering::SeqCst), "empty id cancels all");

        drop_cancel_flag("anon");
        drop_cancel_flag("soyo");
    }

    #[test]
    fn starting_a_second_install_does_not_reset_the_first() {
        let a = cancel_flag_for("v1");
        cancel_store_download("v1");
        assert!(a.load(Ordering::SeqCst));
        let _b = cancel_flag_for("v2"); // second install starts
        assert!(a.load(Ordering::SeqCst), "v1 stays cancelled");
        drop_cancel_flag("v1");
        drop_cancel_flag("v2");
    }

    #[test]
    fn staged_dir_lives_under_user_data_not_the_cache() {
        // 用户要能用资源管理器找到它、自己删。缓存目录是我们随时会清的地方，
        // 把等待用户审查的东西放那儿是不负责任的。
        let d = staged_dir(Path::new("C:\\App"), "abc").unwrap();
        let s = d.to_string_lossy().to_string();
        assert!(s.contains("User_Data"), "{s}");
        assert!(s.contains("downloads"), "{s}");
        assert!(s.ends_with("abc"), "{s}");
    }

    #[test]
    fn a_hostile_voice_id_cannot_escape_the_downloads_dir() {
        // 语言是进程级全局状态，cargo 默认多线程跑测试。不钉住的话，
        // 断言里两次取文案可能落在不同语言上（实测到过法语 vs 韩语）。
        let _g = crate::i18n::testing::pin("zh-CN");
        // voice_id 来自线上清单，会被拼进路径。safe_model_dir_name 是「洗干净」
        // 而不是「拒绝」，所以这里断言的是结果性质：必须还在 downloads 下面，
        // 且不含任何能往上跳的成分。
        let root = Path::new("C:\\App");
        for bad in ["../../evil", "a/b", "..\\..\\evil", "./x"] {
            let d = staged_dir(root, bad).expect("should be sanitized, not rejected");
            let s = d.to_string_lossy().to_string();
            assert!(s.contains("downloads"), "{bad:?} -> {s}");
            assert!(!s.contains(".."));
            assert!(d.starts_with(root), "{bad:?} -> {s}");
        }
        // 洗完啥也不剩的必须报错，否则会建一个空名字的目录。
        for bad in ["", "..", "   ", "..."] {
            assert!(staged_dir(root, bad).is_err());
        }
    }

    #[test]
    fn staged_payload_prefers_the_zip_and_ignores_junk() {
        let base = crate::testutil::scratch("staged-payload");
        let _ = std::fs::remove_dir_all(&base);
        std::fs::create_dir_all(&base).unwrap();
        assert!(staged_payload(&base).is_none());

        std::fs::write(base.join("readme.txt"), b"x").unwrap();
        std::fs::write(base.join("m.index"), b"x").unwrap();
        assert!(staged_payload(&base).is_none());

        std::fs::write(base.join("m.pth"), b"x").unwrap();
        assert!(staged_payload(&base).unwrap().ends_with("m.pth"));

        // zip 和 pth 同时在时用 zip：整包里还带封面和 config。
        std::fs::write(base.join("m.zip"), b"x").unwrap();
        assert!(staged_payload(&base).unwrap().ends_with("m.zip"));
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn staged_status_only_lists_dirs_that_have_something_installable() {
        let base = crate::testutil::scratch("staged-status");
        let _ = std::fs::remove_dir_all(&base);
        let dl = base.join("User_Data").join("downloads");
        std::fs::create_dir_all(dl.join("ready")).unwrap();
        std::fs::create_dir_all(dl.join("empty")).unwrap();
        std::fs::write(dl.join("ready").join("a.pth"), b"1234").unwrap();

        let st = staged_status(&base);
        let o = st.as_object().unwrap();
        assert!(o.contains_key("ready"));
        assert!(!o.contains_key("empty"));
        assert_eq!(st["ready"]["file"], json!("a.pth"));
        assert_eq!(st["ready"]["size_bytes"], json!(4));
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn discarding_staged_files_is_idempotent() {
        // 用户连点两下「删除」不该报错。
        let base = crate::testutil::scratch("staged-discard");
        let _ = std::fs::remove_dir_all(&base);
        let d = staged_dir(&base, "v1").unwrap();
        std::fs::create_dir_all(&d).unwrap();
        std::fs::write(d.join("a.pth"), b"x").unwrap();
        assert!(discard_staged(&base, "v1").is_ok());
        assert!(!d.exists());
        assert!(discard_staged(&base, "v1").is_ok());
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn origin_label_fills_origin_not_the_placeholder() {
        // 语言是进程级全局状态，cargo 默认多线程跑测试。不钉住的话，
        // 断言里两次取文案可能落在不同语言上（实测到过法语 vs 韩语）。
        let _g = crate::i18n::testing::pin("zh-CN");
        let s = origin_label_for("huggingface", false);
        assert!(!s.contains("{origin}"), "{s}");
        assert!(s.contains("Hugging Face"), "{s}");
        assert_eq!(origin_label_for("", false), crate::i18n::t("s.4500b5dfc7"));
        assert_eq!(origin_label_for("", true), crate::i18n::t("s.7c134b6e64"));
        assert!(origin_label_for("GitHub", false).contains("GitHub"));
        assert!(!origin_label_for("GitHub", false).contains("github"));
    }

    #[test]
    fn cover_url_falls_back_to_local_banner_file() {
        let root = crate::testutil::scratch("cover-fb");
        let _ = std::fs::remove_dir_all(&root);
        let dir = root.join("CNB-GIT-RELEASE").join("ch-banner");
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("tp-yuuka.jpg"), vec![0u8; 200]).unwrap();
        let url = "https://cnb.cool/Turing-Mirror/RVC-Fabric-Releases/-/releases/download/covers/tp-yuuka.jpg";
        let got = local_banner_for_url(&root, url).expect("should find local yuuka");
        assert!(got.ends_with("tp-yuuka.jpg"), "{got}");
        assert!(local_banner_for_url(&root, "https://x/covers/..").is_none());
        // 相对路径 cover 字段也能对上本机文件。
        let rel = local_banner_for_hint(&root, "ch-banner/tp-yuuka.jpg");
        assert!(rel.unwrap().ends_with("tp-yuuka.jpg"));
        // 本机有图时不再去网上撞 404。
        let resolved = resolve_cover_url(&root, url, None).expect("local first");
        assert!(resolved.ends_with("tp-yuuka.jpg"), "{resolved}");
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn cover_download_adds_git_raw_fallback() {
        let url = "https://cnb.cool/Turing-Mirror/RVC-Fabric-Releases/-/releases/download/covers/tp-yuuka.jpg";
        let c = cover_download_candidates(url);
        assert_eq!(c[0], url);
        assert!(
            c.iter().any(|u| u.ends_with("/ch-banner/tp-yuuka.jpg")),
            "{c:?}"
        );
    }
}
