//! The desktop Community form uses the native Account session.
use reqwest::{header, Client, RequestBuilder};
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::time::Duration;
use trm_app_protocol::{ApiError, ApiResult};

use crate::{community_account, community_catalog};

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case")]
pub enum PublicationRequest {
    Resolve {
        url: String,
        revision: Option<String>,
    },
    Cover {
        bytes: Vec<u8>,
    },
    Submit {
        body: Value,
        key: String,
    },
    Batch {
        #[serde(rename = "batchId")]
        batch_id: String,
        items: Vec<Value>,
    },
    Author {
        id: String,
        page: Option<u32>,
        cursor: Option<String>,
        query: Option<String>,
        limit: Option<u32>,
    },
    Owned {
        page: Option<u32>,
        cursor: Option<String>,
        query: Option<String>,
        limit: Option<u32>,
    },
    Asset {
        id: String,
    },
    Version {
        id: String,
        #[serde(rename = "versionId")]
        version_id: String,
    },
    CoverPreview {
        id: String,
    },
    Categories {
        parent: Option<String>,
    },
    Mine {
        state: Option<String>,
        page: Option<u32>,
        limit: Option<u32>,
        batch: Option<String>,
    },
    Overview {
        limit: Option<u32>,
        batch: Option<String>,
    },
    Withdraw {
        id: String,
    },
    /// Takes the member's own published asset out of the catalog.
    WithdrawAsset {
        id: String,
    },
    Report {
        #[serde(rename = "assetId")]
        asset_id: String,
        #[serde(rename = "versionId")]
        version_id: Option<String>,
        reason: String,
        details: String,
    },
    Claim {
        #[serde(rename = "assetId")]
        asset_id: String,
        #[serde(rename = "upstreamUrl")]
        upstream_url: String,
        evidence: String,
    },
    /// The member's reports or claims.
    Moderation {
        kind: ModerationKind,
        page: Option<u32>,
    },
    Permissions,
    Avatar {
        bytes: Vec<u8>,
    },
    RemoveAvatar,
    /// A submission the member may read: their own, or any for a reviewer.
    Submission {
        id: String,
    },
    /// Reviewer requests under /admin. The service checks the reviewer role.
    Admin {
        method: AdminMethod,
        path: Vec<String>,
        query: Option<Vec<(String, String)>>,
        body: Option<Value>,
    },
}

#[derive(Deserialize, Clone, Copy)]
#[serde(rename_all = "snake_case")]
pub enum ModerationKind {
    Reports,
    Claims,
}

#[derive(Deserialize, Clone, Copy)]
#[serde(rename_all = "UPPERCASE")]
pub enum AdminMethod {
    Get,
    Post,
    Put,
    Delete,
}

/// Reviewer areas the app opens; anything else is refused before a request is made.
const ADMIN_AREAS: [&str; 8] = [
    "announcements",
    "submissions",
    "reports",
    "claims",
    "source-checks",
    "badges",
    "avatars",
    "acceptance",
];

fn admin_url(base: &reqwest::Url, path: &[String], query: Option<Vec<(String, String)>>) -> ApiResult<reqwest::Url> {
    let valid = |part: &String| !part.is_empty() && part != "." && part != ".." && part.len() <= 200;
    if !path.first().is_some_and(|area| ADMIN_AREAS.contains(&area.as_str())) || !path.iter().all(valid) {
        return Err(ApiError::invalid("Unknown review request."));
    }
    let mut segments = vec!["admin"];
    segments.extend(path.iter().map(String::as_str));
    let mut url = community_catalog::endpoint(base, &segments);
    if let Some(query) = query {
        url.query_pairs_mut().extend_pairs(query);
    }
    Ok(url)
}

fn unavailable() -> ApiError {
    ApiError::new("unavailable", "Community is temporarily unavailable.")
}

fn catalog_query(
    url: &mut reqwest::Url,
    page: Option<u32>,
    cursor: Option<String>,
    query: Option<String>,
    limit: Option<u32>,
) {
    let mut pairs = url.query_pairs_mut();
    pairs.append_pair("productId", community_catalog::PRODUCT_ID);
    if let Some(page) = page {
        pairs.append_pair("page", &page.to_string());
    } else if let Some(cursor) = cursor {
        pairs.append_pair("cursor", &cursor);
    }
    if let Some(query) = query {
        pairs.append_pair("q", &query);
    }
    if let Some(limit) = limit {
        pairs.append_pair("limit", &limit.to_string());
    }
}

fn attach_cover(value: &mut Value, base: &reqwest::Url) {
    if let (Some(id), Some(cover)) = (value["id"].as_str(), value["coverUploadId"].as_str()) {
        let mut url = community_catalog::endpoint(base, &["assets", id, "cover"]);
        url.query_pairs_mut().append_pair("v", cover);
        value["coverUrl"] = json!(url.as_str());
    }
}

/// Avatar ids become public image addresses the page can show directly.
fn attach_avatar(value: &mut Value, base: &reqwest::Url) {
    for (id_key, url_key) in [("avatarId", "avatarUrl"), ("ownerAvatarId", "ownerAvatarUrl")] {
        if let Some(id) = value.get(id_key).and_then(Value::as_str) {
            let url = community_catalog::endpoint(base, &["avatars", id]);
            value[url_key] = json!(url.as_str());
        }
    }
}

fn overview_url(base: &reqwest::Url, limit: Option<u32>, batch: Option<String>) -> reqwest::Url {
    let mut url = community_catalog::endpoint(base, &["me", "submissions", "overview"]);
    url.query_pairs_mut()
        .append_pair("family", community_catalog::FAMILY);
    if let Some(limit) = limit {
        url.query_pairs_mut()
            .append_pair("limit", &limit.to_string());
    }
    if let Some(batch) = batch {
        url.query_pairs_mut().append_pair("batch", &batch);
    }
    url
}

fn attach_list_covers(value: &mut Value, base: &reqwest::Url) {
    if let Some(items) = value.get_mut("items").and_then(Value::as_array_mut) {
        for item in items {
            if item.get("asset").is_none() {
                attach_cover(item, base);
            } else if item["state"] == "published" {
                if let (Some(id), Some(cover)) =
                    (item["assetId"].as_str(), item["coverUploadId"].as_str())
                {
                    let mut url = community_catalog::endpoint(base, &["assets", id, "cover"]);
                    url.query_pairs_mut().append_pair("v", cover);
                    item["coverUrl"] = json!(url.as_str());
                }
            }
        }
    }
}

fn json_body(request: RequestBuilder, body: &Value) -> RequestBuilder {
    request
        .header(header::CONTENT_TYPE, "application/json")
        .body(body.to_string())
}

/// The Community accepts avatars up to this size; the crop dialog encodes below it.
const MAX_AVATAR_BYTES: usize = 256 * 1024;

fn avatar_body(request: RequestBuilder, bytes: Vec<u8>) -> ApiResult<RequestBuilder> {
    if bytes.len() > MAX_AVATAR_BYTES || !bytes.starts_with(&[0xff, 0xd8, 0xff]) {
        return Err(ApiError::new("invalid_avatar", "Choose a JPEG avatar."));
    }
    Ok(request.header(header::CONTENT_TYPE, "image/jpeg").body(bytes))
}

/// The Community accepts covers up to this size; the crop dialog encodes below it.
const MAX_UPLOAD_COVER_BYTES: usize = 1024 * 1024;

fn cover_body(request: RequestBuilder, bytes: &[u8]) -> ApiResult<RequestBuilder> {
    if bytes.len() > MAX_UPLOAD_COVER_BYTES || !bytes.starts_with(&[0xff, 0xd8, 0xff]) {
        return Err(ApiError::new("invalid_cover", "Choose a JPEG cover."));
    }
    let boundary = format!("Fabric{:x}", Sha256::digest(bytes));
    let mut body = format!(
        "--{boundary}\r\nContent-Disposition: form-data; name=\"purpose\"\r\n\r\npreview\r\n\
         --{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"cover.jpg\"\r\n\
         Content-Type: image/jpeg\r\n\r\n"
    )
    .into_bytes();
    body.extend_from_slice(bytes);
    body.extend_from_slice(format!("\r\n--{boundary}--\r\n").as_bytes());
    Ok(request
        .header(
            header::CONTENT_TYPE,
            format!("multipart/form-data; boundary={boundary}"),
        )
        .body(body))
}

#[tauri::command]
pub async fn community_publication(request: PublicationRequest) -> Result<Value, Value> {
    publication(request)
        .await
        .map_err(|error| crate::diagnostics::api_error("community_publication", error))
}

async fn publication(request: PublicationRequest) -> ApiResult {
    let base = community_catalog::publication_base()?;
    let client = Client::builder()
        .user_agent(community_catalog::USER_AGENT)
        .timeout(Duration::from_secs(45))
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .map_err(|_| unavailable())?;
    let public = is_public(&request);
    let preview = matches!(&request, PublicationRequest::CoverPreview { .. });
    let builder = publication_request(&client, &base, request)?;
    let response = if public {
        builder.send().await.map_err(|_| unavailable())?
    } else {
        signed_send(builder).await?
    };
    let status = response.status();
    if status == reqwest::StatusCode::NO_CONTENT {
        return Ok(json!({ "ok": true }));
    }
    if preview && status.is_success() {
        return cover_preview(response).await;
    }
    let body = response.text().await.map_err(|_| unavailable())?;
    let mut value: Value = serde_json::from_str(&body).map_err(|_| unavailable())?;
    if !status.is_success() {
        return Err(community_failure(&value));
    }
    attach_list_covers(&mut value, &base);
    if let Some(states) = value.get_mut("states").and_then(Value::as_object_mut) {
        for page in states.values_mut() {
            attach_list_covers(page, &base);
        }
    }
    if let Some(asset) = value.get_mut("asset") {
        attach_cover(asset, &base);
    }
    attach_avatar(&mut value, &base);
    Ok(value)
}

/// Sends with the account token. If the Community rejects a token that was cached,
/// for example after the sign-in was revoked elsewhere, it refreshes once and retries.
async fn signed_send(builder: RequestBuilder) -> ApiResult<reqwest::Response> {
    let retry = builder.try_clone();
    let token = community_account::access_token().await?;
    let response = builder.bearer_auth(token).send().await.map_err(|_| unavailable())?;
    let Some(retry) = retry.filter(|_| response.status() == reqwest::StatusCode::UNAUTHORIZED) else {
        return Ok(response);
    };
    community_account::expire_access_token().await;
    let token = community_account::access_token().await?;
    retry.bearer_auth(token).send().await.map_err(|_| unavailable())
}

/// Public catalog reads are sent without the account token.
fn is_public(request: &PublicationRequest) -> bool {
    matches!(
        request,
        PublicationRequest::Author { .. }
            | PublicationRequest::Asset { .. }
            | PublicationRequest::Version { .. }
            | PublicationRequest::Categories { .. }
    )
}

fn is_voice_package(body: &Value) -> bool {
    body["asset"]["kind"] == "model"
        && body["asset"]["metadata"]["family"] == community_catalog::FAMILY
}

fn publication_request(
    client: &Client,
    base: &reqwest::Url,
    request: PublicationRequest,
) -> Result<reqwest::RequestBuilder, ApiError> {
    let endpoint = |path: &[&str]| community_catalog::endpoint(base, path);
    let builder = match request {
        PublicationRequest::Resolve { url, revision } => json_body(
            client.post(endpoint(&["sources", "resolve"])),
            &json!({ "url": url, "revision": revision }),
        ),
        PublicationRequest::Cover { bytes } => {
            cover_body(client.post(endpoint(&["uploads"])), &bytes)?
        }
        PublicationRequest::Submit { body, key } => {
            if !is_voice_package(&body) {
                return Err(ApiError::invalid("Choose an RVC voice package."));
            }
            let submit = client
                .post(endpoint(&["submissions"]))
                .header("Idempotency-Key", key);
            json_body(submit, &body)
        }
        PublicationRequest::Batch { batch_id, items } => {
            if !items.iter().all(|item| is_voice_package(&item["body"])) {
                return Err(ApiError::invalid("Choose a voice package."));
            }
            json_body(
                client.post(endpoint(&["submissions", "batch"])),
                &json!({ "batchId": batch_id, "items": items }),
            )
        }
        PublicationRequest::Author {
            id,
            page,
            cursor,
            query,
            limit,
        } => {
            let mut url = endpoint(&["authors", &id]);
            catalog_query(&mut url, page, cursor, query, limit);
            client.get(url)
        }
        PublicationRequest::Owned {
            page,
            cursor,
            query,
            limit,
        } => {
            let mut url = endpoint(&["me", "assets"]);
            catalog_query(&mut url, page, cursor, query, limit);
            client.get(url)
        }
        PublicationRequest::Asset { id } => client.get(endpoint(&["assets", &id])),
        PublicationRequest::Version { id, version_id } => {
            client.get(endpoint(&["assets", &id, "versions", &version_id]))
        }
        PublicationRequest::CoverPreview { id } => {
            client.get(endpoint(&["uploads", &id, "content"]))
        }
        PublicationRequest::Categories { parent } => {
            let mut url = endpoint(&["categories"]);
            if let Some(parent) = parent {
                url.query_pairs_mut().append_pair("parent", &parent);
            }
            client.get(url)
        }
        PublicationRequest::Mine {
            state,
            page,
            limit,
            batch,
        } => client.get(submissions_url(
            endpoint(&["me", "submissions"]),
            state,
            page,
            limit,
            batch,
        )),
        PublicationRequest::Overview { limit, batch } => {
            client.get(overview_url(base, limit, batch))
        }
        PublicationRequest::Withdraw { id } => {
            client.post(endpoint(&["submissions", &id, "withdraw"]))
        }
        PublicationRequest::WithdrawAsset { id } => {
            client.post(endpoint(&["me", "assets", &id, "withdraw"]))
        }
        PublicationRequest::Report {
            asset_id,
            version_id,
            reason,
            details,
        } => json_body(
            client.post(endpoint(&["reports"])),
            &json!({ "assetId": asset_id, "versionId": version_id, "reason": reason, "details": details }),
        ),
        PublicationRequest::Claim {
            asset_id,
            upstream_url,
            evidence,
        } => json_body(
            client.post(endpoint(&["claims"])),
            &json!({ "assetId": asset_id, "upstreamUrl": upstream_url, "evidence": evidence }),
        ),
        PublicationRequest::Moderation { kind, page } => {
            let area = match kind {
                ModerationKind::Reports => "reports",
                ModerationKind::Claims => "claims",
            };
            let mut url = endpoint(&["me", area]);
            url.query_pairs_mut()
                .append_pair("page", &page.unwrap_or(1).to_string());
            client.get(url)
        }
        PublicationRequest::Permissions => client.get(endpoint(&["me", "permissions"])),
        PublicationRequest::Avatar { bytes } => avatar_body(client.put(endpoint(&["me", "avatar"])), bytes)?,
        PublicationRequest::RemoveAvatar => client.delete(endpoint(&["me", "avatar"])),
        PublicationRequest::Submission { id } => client.get(endpoint(&["submissions", &id])),
        PublicationRequest::Admin {
            method,
            path,
            query,
            body,
        } => {
            let url = admin_url(base, &path, query)?;
            let request = match method {
                AdminMethod::Get => client.get(url),
                AdminMethod::Post => client.post(url),
                AdminMethod::Put => client.put(url),
                AdminMethod::Delete => client.delete(url),
            };
            match body {
                Some(body) => json_body(request, &body),
                None => request,
            }
        }
    };
    Ok(builder)
}

/// The signed-in author's submissions for this product, optionally filtered.
fn submissions_url(
    mut url: reqwest::Url,
    state: Option<String>,
    page: Option<u32>,
    limit: Option<u32>,
    batch: Option<String>,
) -> reqwest::Url {
    let mut query = url.query_pairs_mut();
    query.append_pair("family", community_catalog::FAMILY);
    if let Some(state) = state {
        query.append_pair("state", &state);
    }
    if let Some(batch) = batch {
        query.append_pair("batch", &batch);
    }
    if let Some(page) = page {
        query.append_pair("page", &page.to_string());
    }
    if let Some(limit) = limit {
        query.append_pair("limit", &limit.to_string());
    }
    drop(query);
    url
}

const COVER_TYPES: [&str; 5] = [
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/avif",
    "image/gif",
];
const MAX_COVER_BYTES: u64 = 8 * 1024 * 1024;

/// A private cover preview, returned as a data URL so the page needs no token.
async fn cover_preview(response: reqwest::Response) -> ApiResult {
    let mime = response
        .headers()
        .get(header::CONTENT_TYPE)
        .and_then(|value| value.to_str().ok())
        .unwrap_or_default()
        .to_owned();
    let too_large = response
        .content_length()
        .is_none_or(|size| size > MAX_COVER_BYTES);
    if !COVER_TYPES.contains(&mime.as_str()) || too_large {
        return Err(ApiError::invalid("Invalid Community cover."));
    }
    // The declared length is not trusted: reading stops once the limit is passed.
    let mut response = response;
    let mut bytes = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(|_| unavailable())? {
        if (bytes.len() + chunk.len()) as u64 > MAX_COVER_BYTES {
            return Err(ApiError::invalid("Invalid Community cover."));
        }
        bytes.extend_from_slice(&chunk);
    }
    let url = format!(
        "data:{mime};base64,{}",
        crate::wallpaper::encode_base64(&bytes)
    );
    Ok(json!({ "url": url }))
}

/// Reviewers hash a submitted file themselves before publishing it.
const MAX_REVIEW_HASH_BYTES: u64 = 4 * 1024 * 1024 * 1024;

/// Downloads an HTTPS file and returns its SHA-256 without keeping the bytes.
#[tauri::command]
pub async fn community_review_hash(url: String) -> Result<Value, Value> {
    review_hash(url)
        .await
        .map_err(|error| crate::diagnostics::api_error("community_review_hash", error))
}

async fn review_hash(url: String) -> ApiResult {
    let url = reqwest::Url::parse(&url).map_err(ApiError::invalid)?;
    if url.scheme() != "https" || !url.username().is_empty() || url.password().is_some() {
        return Err(ApiError::invalid("Only public HTTPS files can be checked."));
    }
    let client = Client::builder()
        .user_agent(community_catalog::USER_AGENT)
        .connect_timeout(Duration::from_secs(15))
        .build()
        .map_err(|_| unavailable())?;
    let mut response = client.get(url).send().await.map_err(|_| unavailable())?;
    if !response.status().is_success() {
        return Err(ApiError::new("unavailable", "The file could not be downloaded."));
    }
    let mut hasher = Sha256::new();
    let mut size: u64 = 0;
    while let Some(chunk) = response.chunk().await.map_err(|_| unavailable())? {
        size += chunk.len() as u64;
        if size > MAX_REVIEW_HASH_BYTES {
            return Err(ApiError::invalid("The file is too large to check here."));
        }
        hasher.update(&chunk);
    }
    Ok(json!({ "sha256": format!("{:x}", hasher.finalize()), "sizeBytes": size }))
}

fn community_failure(value: &Value) -> ApiError {
    let error = &value["error"];
    let code = error["code"].as_str().unwrap_or("unavailable");
    let mut failure = ApiError::new(
        code,
        error["message"]
            .as_str()
            .unwrap_or("Community request failed."),
    );
    if let Some(seconds) = error["retryAfter"].as_u64() {
        failure.details = json!({ "retryAfter": seconds });
    }
    failure
}

#[cfg(test)]
mod overview_tests {
    use super::*;

    #[test]
    fn overview_action_preserves_family_limit_and_encoded_batch() {
        let request: PublicationRequest = serde_json::from_value(json!({
            "action": "overview", "limit": 16, "batch": "batch / & value"
        }))
        .unwrap();
        let PublicationRequest::Overview { limit, batch } = request else {
            panic!("Wrong action");
        };
        let base = reqwest::Url::parse("https://community.test/v1/community").unwrap();
        let url = overview_url(&base, limit, batch);
        assert_eq!(url.path(), "/v1/community/me/submissions/overview");
        let query: std::collections::HashMap<_, _> = url.query_pairs().into_owned().collect();
        assert_eq!(
            query.get("family").map(String::as_str),
            Some(community_catalog::FAMILY)
        );
        assert_eq!(query.get("limit").map(String::as_str), Some("16"));
        assert_eq!(
            query.get("batch").map(String::as_str),
            Some("batch / & value")
        );
        let default: PublicationRequest =
            serde_json::from_value(json!({ "action": "overview" })).unwrap();
        assert!(matches!(
            default,
            PublicationRequest::Overview {
                limit: None,
                batch: None
            }
        ));
    }

    #[test]
    fn review_requests_stay_under_known_admin_areas() {
        let base = reqwest::Url::parse("https://community.test/v1/community").unwrap();
        let path = |parts: &[&str]| parts.iter().map(|part| part.to_string()).collect::<Vec<_>>();
        let url = admin_url(&base, &path(&["submissions", "id 1", "review"]), Some(vec![("state".into(), "pending".into())])).unwrap();
        assert_eq!(url.as_str(), "https://community.test/v1/community/admin/submissions/id%201/review?state=pending");
        for bad in [&["unknown"][..], &["submissions", ".."], &["submissions", ""], &[]] {
            assert!(admin_url(&base, &path(bad), None).is_err());
        }
        let request: PublicationRequest = serde_json::from_value(json!({
            "action": "admin", "method": "DELETE", "path": ["avatars", "user"], "body": { "reason": "x" }
        }))
        .unwrap();
        assert!(matches!(request, PublicationRequest::Admin { method: AdminMethod::Delete, .. }));
    }

    #[test]
    fn avatar_ids_become_public_addresses_and_avatars_must_be_small_jpegs() {
        let base = reqwest::Url::parse("https://community.test/v1/community").unwrap();
        let mut value = json!({ "avatarId": "a1", "ownerAvatarId": "b2", "name": "x" });
        attach_avatar(&mut value, &base);
        assert_eq!(value["avatarUrl"], "https://community.test/v1/community/avatars/a1");
        assert_eq!(value["ownerAvatarUrl"], "https://community.test/v1/community/avatars/b2");
        let client = Client::new();
        let put = || client.put("https://community.test/v1/community/me/avatar");
        assert!(avatar_body(put(), vec![0xff, 0xd8, 0xff, 0]).is_ok());
        assert!(avatar_body(put(), vec![0x89, 0x50]).is_err());
        assert!(avatar_body(put(), [vec![0xff, 0xd8, 0xff], vec![0; MAX_AVATAR_BYTES]].concat()).is_err());
    }

    #[test]
    fn overview_pages_keep_the_existing_published_cover_behavior() {
        let base = reqwest::Url::parse("https://community.test/v1/community").unwrap();
        let mut page = json!({ "items": [
            { "asset": {}, "assetId": "published-model", "state": "published", "coverUploadId": "cover-id" },
            { "asset": {}, "assetId": "pending-model", "state": "pending", "coverUploadId": "private-cover" }
        ], "page": 1, "totalPages": 1 });
        attach_list_covers(&mut page, &base);
        assert_eq!(
            page["items"][0]["coverUrl"],
            "https://community.test/v1/community/assets/published-model/cover?v=cover-id"
        );
        assert!(page["items"][1].get("coverUrl").is_none());
        assert_eq!(page["page"], 1);
        assert_eq!(page["totalPages"], 1);
    }
}
