//! Mobile pairing and audio are owned by the desktop application and its worker.
mod audio;
mod backend;
mod catalog;
mod control;
mod firewall;
mod gateway;
#[cfg(test)]
mod integration_tests;
mod media;
mod mixer;
mod pairing;
mod rpc;
mod stream;

use serde_json::{json, Map, Value};
use std::{
    collections::HashMap,
    path::PathBuf,
    sync::{
        atomic::{AtomicBool, AtomicU16, AtomicU64, Ordering},
        Arc, Mutex, MutexGuard, OnceLock,
    },
};
use tauri::{AppHandle, Emitter, Manager};
use tokio::sync::{broadcast, Mutex as AsyncMutex};
use trm_app_protocol::lan::lease::Holder;

pub(super) fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}
fn string<'a>(v: &'a Value, key: &str) -> &'a str {
    v[key].as_str().unwrap_or("")
}
#[derive(Clone)]
enum Outgoing {
    Json(Value),
    Reply(String, Value),
    Close(String),
}
/// A JSON-RPC 2.0 error reply.
fn rpc_error(id: Value, code: i64, message: &str) -> Value {
    json!({ "jsonrpc": "2.0", "id": id, "error": { "code": code, "message": message } })
}
#[derive(Clone)]
struct AudioPacket {
    pcm: Vec<u8>,
    generation: u64,
    sequence: u64,
    sample_time: u64,
}
struct Connection {
    id: String,
    name: String,
    nonce: String,
    phone: Value,
    last_seen: u64,
    last_audio: u64,
    stream: stream::Negotiation,
    token: String,
    rpc: bool,
    closing: Arc<AtomicBool>,
}
impl Connection {
    fn microphone_ready(&self) -> bool {
        !self.rpc && self.phone["microphone_ready"] == true
    }

    fn downlink_ready(&self) -> bool {
        !self.rpc && (self.phone["monitor_ready"] == true || self.phone["injection_ready"] == true)
    }
}
struct Inner {
    pairing: pairing::Pairing,
    online: HashMap<String, Connection>,
    route: control::Route,
    route_explicit: bool,
    starting_route: Option<control::Route>,
    selected: bool,
    input: Option<audio::EngineInput>,
    pending: Vec<u8>,
    monitor: Option<audio::Monitor>,
    output: Option<audio::Monitor>,
    monitor_device: String,
    output_device: String,
    clips: mixer::Clips,
    drops: u64,
}
pub struct Service {
    backend: backend::Backend,
    root: PathBuf,
    session: String,
    port: AtomicU16,
    revision: AtomicU64,
    inner: Mutex<Inner>,
    operations: Arc<AsyncMutex<()>>,
    authority: control::Authority,
    settings: control::Settings,
    explicit_computer_route: AtomicBool,
    switching: AtomicBool,
    stream_id: u64,
    audio_generation: AtomicU64,
    audio_sequence: AtomicU64,
    audio_events: broadcast::Sender<AudioPacket>,
    write_limit: trm_app_protocol::lan::limit::RateLimiter,
    firewall: Mutex<Option<String>>,
    listener: AsyncMutex<()>,
    network: Mutex<Option<(String, tokio::sync::oneshot::Sender<()>)>>,
    events: broadcast::Sender<Outgoing>,
    models: Mutex<Vec<Value>>,
    jobs: Mutex<HashMap<String, media::Job>>,
    uploads: Mutex<HashMap<String, String>>,
}
static SERVICE: OnceLock<Arc<Service>> = OnceLock::new();
pub fn initialize(app: AppHandle, root: PathBuf) -> Result<(), String> {
    SERVICE
        .set(create(backend::Backend::Desktop(app), root)?)
        .map_err(|_| "mobile_already_initialized".into())
}
fn create(backend: backend::Backend, root: PathBuf) -> Result<Arc<Service>, String> {
    let pairing = pairing::Pairing::open(&root)?;
    let jobs = media::restore(&root);
    let settings = control::Settings::open(&root)?;
    let authority = control::Authority::new(&settings)?;
    let cfg = crate::config::read(&root);
    let input = cfg
        .get("sg_input_device")
        .and_then(Value::as_str)
        .unwrap_or("");
    let mut route = control::Route {
        input: control::Input::Computer {
            endpoint_id: if input.is_empty() {
                String::new()
            } else {
                catalog::id(input)
            },
        },
        outputs: vec![],
    };
    if let Some(id) = crate::audio_voice::voice_device(&root) {
        route.outputs.push(control::Output {
            kind: "computer".into(),
            endpoint_id: id,
            device_id: String::new(),
            enabled: true,
            gain: 1.0,
        });
    }
    let service = Arc::new(Service {
        backend,
        root,
        session: pairing::secret(),
        port: AtomicU16::new(0),
        revision: AtomicU64::new(0),
        inner: Mutex::new(Inner {
            pairing,
            online: HashMap::new(),
            route,
            route_explicit: false,
            starting_route: None,
            selected: false,
            input: None,
            pending: Vec::new(),
            monitor: None,
            output: None,
            monitor_device: String::new(),
            output_device: String::new(),
            clips: mixer::Clips::new(),
            drops: 0,
        }),
        operations: Arc::new(AsyncMutex::new(())),
        authority,
        settings,
        explicit_computer_route: AtomicBool::new(false),
        switching: AtomicBool::new(false),
        // Exactly representable by JSON clients, including browser tools.
        stream_id: rand::random::<u64>() & ((1_u64 << 53) - 1),
        audio_generation: AtomicU64::new(1),
        audio_sequence: AtomicU64::new(0),
        audio_events: broadcast::channel(32).0,
        write_limit: trm_app_protocol::lan::limit::RateLimiter::new(
            trm_app_protocol::lan::limit::LimitConfig {
                capacity: 60,
                refill_per_second: 20.0,
                ..Default::default()
            },
        )
        .map_err(|e| e.to_string())?,
        firewall: Mutex::new(None),
        listener: AsyncMutex::new(()),
        network: Mutex::new(None),
        events: broadcast::channel(512).0,
        models: Mutex::new(Vec::new()),
        jobs: Mutex::new(jobs),
        uploads: Mutex::new(HashMap::new()),
    });
    service.start_events();
    Ok(service)
}
fn service() -> Result<Arc<Service>, String> {
    SERVICE.get().cloned().ok_or("mobile_unavailable".into())
}
pub fn computer_route_explicit() -> bool {
    SERVICE
        .get()
        .is_some_and(|s| s.explicit_computer_route.load(Ordering::Acquire))
}
#[cfg(windows)]
pub fn needs_software_output() -> bool {
    SERVICE.get().is_some_and(|s| {
        if s.explicit_computer_route.load(Ordering::Acquire) {
            return true;
        }
        if s.port.load(Ordering::Acquire) == 0 {
            return false;
        }
        let inner = lock(&s.inner);
        inner
            .route
            .outputs
            .iter()
            .any(|output| output.enabled && output.kind.starts_with("mobile"))
            || inner.online.values().any(Connection::downlink_ready)
    })
}
pub fn publish_computer(samples: &[f32]) {
    if let Some(s) = SERVICE.get() {
        s.publish_computer(samples);
    }
}
pub fn selected() -> bool {
    SERVICE.get().is_some_and(|s| lock(&s.inner).selected)
}
pub fn stop_audio() {
    if let Some(s) = SERVICE.get() {
        s.stop_audio();
    }
}
pub use rpc::{local_operation, local_stop_operation};

pub fn shutdown() {
    if let Some(s) = SERVICE.get() {
        s.notify("server.stopping", json!({}));
        s.disconnect();
        s.close_listener();
    }
}
pub struct Start {
    pub descriptor: Value,
    pub revision: u64,
}
pub fn prepare_start() -> Result<Option<Start>, String> {
    let Some(service) = SERVICE.get() else {
        return Ok(None);
    };
    if service.converting() || crate::sts::is_busy() {
        return Err("conversion_busy".into());
    }
    let mut inner = lock(&service.inner);
    service.audio_generation.fetch_add(1, Ordering::AcqRel);
    if !inner.selected {
        let config = crate::config::read(&service.root);
        let input = config
            .get("sg_input_device")
            .and_then(Value::as_str)
            .unwrap_or("");
        inner.route.input = control::Input::Computer {
            endpoint_id: if input.is_empty() {
                String::new()
            } else {
                catalog::id(input)
            },
        };
        return Ok(None);
    }
    if !inner.online.values().any(|c| {
        Some(c.id.as_str())
            == inner
                .starting_route
                .as_ref()
                .unwrap_or(&inner.route)
                .mobile_input()
            && c.microphone_ready()
    }) {
        return Err("device_not_ready".into());
    }
    let revision = service.revision.fetch_add(1, Ordering::AcqRel) + 1;
    inner.pending.clear();
    let weak = Arc::downgrade(service);
    let input = audio::EngineInput::create(Arc::new(move |pcm| {
        if let Some(s) = weak.upgrade() {
            if s.revision.load(Ordering::Acquire) == revision {
                s.publish(pcm);
            }
        }
    }))?;
    let descriptor = input.descriptor.clone();
    inner.input = Some(input);
    Ok(Some(Start {
        descriptor,
        revision,
    }))
}
pub fn start_current(start: &Start) -> bool {
    SERVICE
        .get()
        .is_some_and(|s| s.revision.load(Ordering::Acquire) == start.revision)
}

impl Service {
    fn close_listener(&self) {
        self.notify("server.stopping", json!({}));
        self.port.store(0, Ordering::Release);
        if let Some((_, stop)) = lock(&self.network).take() {
            let _ = stop.send(());
        }
    }
    fn converting(&self) -> bool {
        lock(&self.jobs)
            .values()
            .any(|j| matches!(string(&j.value, "state"), "queued" | "running"))
    }
    fn engine(&self) -> Value {
        self.backend.status(&self.root)
    }
    fn running(&self) -> bool {
        matches!(string(&self.engine(), "state"), "running" | "vc")
    }
    fn stop_audio(&self) {
        self.revision.fetch_add(1, Ordering::AcqRel);
        self.audio_generation.fetch_add(1, Ordering::AcqRel);
        let mut inner = lock(&self.inner);
        inner.input = None;
        inner.pending.clear();
    }
    fn disconnect(&self) {
        let mut inner = lock(&self.inner);
        for (_, c) in inner.online.drain() {
            let _ = self.events.send(Outgoing::Close(c.nonce));
        }
    }
    async fn disconnected(&self, nonce: &str) {
        let _gate = self.operations.lock().await;
        let stop = {
            let mut inner = lock(&self.inner);
            let removed = inner.online.remove(nonce);
            removed.is_some_and(|c| {
                !c.rpc
                    && inner.route.mobile_input() == Some(c.id.as_str())
                    && !inner
                        .online
                        .values()
                        .any(|remaining| remaining.id == c.id && remaining.microphone_ready())
            })
        };
        if stop {
            let _ = self.stop().await;
            self.authority.changed();
            self.notify("rvc.session.changed", self.snapshot(None));
        }
        self.changed();
    }
    fn status(&self) -> Value {
        let engine = self.engine();
        let cfg = crate::config::read(&self.root);
        let inner = lock(&self.inner);
        let voice = cfg.get("pth_path").and_then(Value::as_str).unwrap_or("");
        let profile = cfg
            .get("_active_profile_id")
            .and_then(Value::as_str)
            .unwrap_or("");
        let mut settings = Map::new();
        for key in [
            "pitch",
            "formant",
            "index_rate",
            "in_gain_db",
            "out_gain_db",
            "I_noise_reduce",
            "O_noise_reduce",
            "threhold",
            "rms_mix_rate",
            "f0_repair",
        ] {
            settings.insert(key.into(), cfg.get(key).cloned().unwrap_or(Value::Null));
        }
        json!({"type":"status","running":matches!(string(&engine,"state"),"running"|"vc"),
            "voice":if voice.is_empty(){String::new()}else{catalog::id(voice)},"profile":profile,
            "settings":settings,"proc_ms":if string(&engine,"state")=="running"{engine["infer_ms"].clone()}else{Value::Null},
            "buffer_ms":inner.input.as_ref().map(|input|input.queued_ms()),"drops":inner.drops,
            "engine_error":if string(&engine,"state")=="error"{json!("engine_failed")}else{json!("")},
            "session_id":self.session,"converting":self.converting(),"tracks":inner.clips.status(),
            "diagnostic":false,"selected":inner.selected,"pc_monitor":{"enabled":inner.monitor.is_some(),"device":inner.monitor_device},
            "voice_output":{"enabled":inner.output.is_some(),"device":inner.output_device}})
    }
    fn desktop_status(&self) -> Value {
        let mut status = self.status();
        let inner = lock(&self.inner);
        status["enabled"] = json!(self.port.load(Ordering::Acquire) > 0);
        status["port"] = json!(self.port.load(Ordering::Acquire));
        let mut devices = inner.pairing.public_devices();
        if let Some(devices) = devices.as_array_mut() {
            for device in devices {
                let online: Vec<_> = inner
                    .online
                    .values()
                    .filter(|c| device["id"] == c.id)
                    .collect();
                device["online"] = json!(!online.is_empty());
                device["sessions"] = json!(online
                    .iter()
                    .map(|c| json!({"id":c.nonce,"phone":c.phone,"rpc":c.rpc}))
                    .collect::<Vec<_>>());
            }
        }
        status["devices"] = devices;
        status["connected"] = json!(!inner.online.is_empty());
        status["device"] = inner
            .online
            .values()
            .next()
            .map(|c| json!({"id":c.id,"name":c.name,"phone":c.phone}))
            .unwrap_or(Value::Null);
        status["control"] = self.authority.snapshot(None);
        status["firewallWarning"] = json!(*lock(&self.firewall));
        status
    }
    fn changed(&self) {
        self.backend.emit("mobile-changed", self.desktop_status());
    }
    fn commit_state_change(&self) {
        self.authority.changed();
        self.notify("rvc.session.changed", self.snapshot(None));
        self.changed();
    }
    fn outputs() -> Value {
        json!(fabric_audio::output::devices()
            .unwrap_or_default()
            .into_iter()
            .map(|d| json!({"id":d.id,"name":d.name,"host":"Windows"}))
            .collect::<Vec<_>>())
    }
    fn refresh(&self) -> Value {
        let models = catalog::models(&self.root);
        let public = catalog::public(&models);
        *lock(&self.models) = models;
        let clips = crate::audio_library::snapshot(&self.root)
            .map(|l| json!(l.entries))
            .unwrap_or_else(|_| json!([]));
        json!({"type":"catalog","voices":public,"clips":clips,"output_devices":Self::outputs()})
    }
    fn publish_computer(&self, samples: &[f32]) {
        let Ok(mut inner) = self.inner.try_lock() else {
            return;
        };
        if inner.selected {
            return;
        }
        inner.pending.extend(
            samples
                .iter()
                .flat_map(|s| ((s.clamp(-1.0, 1.0) * 32767.0) as i16).to_le_bytes()),
        );
        let complete = inner.pending.len() / (audio::FRAME * 2) * (audio::FRAME * 2);
        let frames: Vec<u8> = inner.pending.drain(..complete).collect();
        for frame in frames.as_chunks::<{ audio::FRAME * 2 }>().0 {
            self.output_frame(&mut inner, frame);
        }
    }
    fn publish(&self, pcm: Vec<u8>) {
        let mut inner = lock(&self.inner);
        inner.pending.extend(pcm);
        let complete = inner.pending.len() / (audio::FRAME * 2) * (audio::FRAME * 2);
        let frames: Vec<u8> = inner.pending.drain(..complete).collect();
        for frame in frames.as_chunks::<{ audio::FRAME * 2 }>().0 {
            self.output_frame(&mut inner, frame);
        }
    }
    fn output_frame(&self, inner: &mut Inner, frame: &[u8]) {
        let mut samples: Vec<f32> = frame
            .as_chunks::<2>()
            .0
            .iter()
            .map(|s| i16::from_le_bytes(*s) as f32 / 32768.0)
            .collect();
        let retired = inner.clips.mix(&mut samples);
        if !retired.is_empty() {
            tauri::async_runtime::spawn_blocking(move || drop(retired));
        }
        if let Some(m) = inner.monitor.as_mut() {
            let gain = inner
                .route
                .outputs
                .iter()
                .find(|o| o.kind == "monitor" && o.enabled)
                .map_or(1.0, |o| o.gain);
            m.write(&samples.iter().map(|s| s * gain).collect::<Vec<_>>());
        }
        if let Some(m) = inner.output.as_mut() {
            let gain = inner
                .route
                .outputs
                .iter()
                .find(|o| o.kind == "computer" && o.enabled)
                .map_or(1.0, |o| o.gain);
            m.write(&samples.iter().map(|s| s * gain).collect::<Vec<_>>());
        }
        let bytes: Vec<u8> = samples
            .iter()
            .flat_map(|s| ((s.clamp(-1.0, 1.0) * 32767.0) as i16).to_le_bytes())
            .collect();
        let _ = self.audio_events.send(AudioPacket {
            pcm: bytes,
            generation: self.audio_generation.load(Ordering::Acquire),
            sequence: self.audio_sequence.fetch_add(1, Ordering::AcqRel),
            sample_time: pairing::now() * 1000,
        });
    }
    async fn stop(&self) -> Result<(), String> {
        self.stop_audio();
        self.backend.stop().await?;
        self.changed();
        Ok(())
    }
    // The caller holds operations and has checked the lease at execution time.
    async fn command(self: &Arc<Self>, command: Value) -> Result<Value, String> {
        let kind = string(&command, "type");
        let revision = self.revision.load(Ordering::Acquire);
        if matches!(kind, "start" | "select" | "preset" | "settings" | "route") {
            control::resource_check(
                self.converting() || crate::sts::is_busy(),
                self.switching.load(Ordering::Acquire),
                true,
            )?;
        }
        match kind {
            "refresh" => {
                let s = self.clone();
                return tokio::task::spawn_blocking(move || s.refresh())
                    .await
                    .map_err(|e| e.to_string());
            }
            "start" => {
                let result = self.backend.start().await?;
                if string(&result, "state") == "error" {
                    return Err("engine_start_failed".into());
                }
            }
            "stop" => {
                self.stop().await?;
            }
            "route" => {
                self.set_route(
                    serde_json::from_value(command["route"].clone())
                        .map_err(|_| "invalid_route")?,
                )
                .await?;
            }
            "preset" => {
                let cfg = crate::config::read(&self.root);
                let id = catalog::id(cfg.get("pth_path").and_then(Value::as_str).unwrap_or(""));
                let model = lock(&self.models)
                    .iter()
                    .find(|m| m["id"] == id)
                    .cloned()
                    .ok_or("unknown_voice")?;
                let preset = string(&command, "id");
                if !model["profiles"]
                    .as_array()
                    .is_some_and(|rows| rows.iter().any(|p| p["id"] == preset))
                {
                    return Err("unknown_preset".into());
                }
                self.backend
                    .preset(&self.root, &model, preset, self.running())
                    .await?;
            }
            "select" => {
                let model = lock(&self.models)
                    .iter()
                    .find(|v| v["id"] == command["voice"])
                    .cloned()
                    .ok_or("unknown_voice")?;
                let profile = string(&command, "profile");
                if !profile.is_empty() {
                    let valid = model["profiles"]
                        .as_array()
                        .is_some_and(|p| p.iter().any(|p| string(p, "id") == profile));
                    if !valid {
                        return Err("unknown_profile".into());
                    }
                }
                self.backend
                    .select(&self.root, &model, profile, self.running())
                    .await?;
            }
            "settings" => {
                let patch = validate_settings(&command["patch"])?;
                let service = self.clone();
                self.backend
                    .settings(&self.root, patch, move || service.commit_state_change())
                    .await?;
            }
            "monitor" | "output" => {
                let enabled = command["enabled"].as_bool().ok_or("invalid_setting")?;
                let mut device = string(&command, "device").to_string();
                if enabled && device.is_empty() {
                    device = fabric_audio::output::default_output_id()?;
                }
                let destination = if kind == "monitor" {
                    "monitor"
                } else {
                    "computer"
                };
                let mut route = lock(&self.inner).route.clone();
                route.outputs.retain(|output| output.kind != destination);
                route.outputs.push(control::Output {
                    kind: destination.into(),
                    endpoint_id: device,
                    device_id: String::new(),
                    enabled,
                    gain: 1.0,
                });
                self.set_route(route).await?;
            }
            "play" | "clip" => {
                let s = self.clone();
                let c = command.clone();
                tokio::task::spawn_blocking(move || -> Result<(), String> {
                    let id = string(&c, "id");
                    let seek = string(&c, "action") == "seek";
                    if string(&c, "type") == "play" || seek {
                        let offset = if seek {
                            c["value"]
                                .as_f64()
                                .filter(|v| v.is_finite() && *v >= 0.0)
                                .ok_or("invalid_setting")?
                                / audio::RATE as f64
                        } else {
                            0.0
                        };
                        {
                            lock(&s.inner).clips.can_play(id, seek)?;
                        }
                        // File probing and decoder creation must never hold the audio mutex.
                        let clip = mixer::Clip::prepare(&s.root, id, offset)?;
                        let old = {
                            let mut inner = lock(&s.inner);
                            if revision != s.revision.load(Ordering::Acquire) {
                                return Err("operation_cancelled".into());
                            }
                            inner.clips.replace(id, clip, seek)?
                        };
                        drop(old);
                    } else {
                        let retired =
                            lock(&s.inner)
                                .clips
                                .control(id, string(&c, "action"), &c["value"])?;
                        drop(retired);
                    }
                    Ok(())
                })
                .await
                .map_err(|e| e.to_string())??;
            }
            "master_gain" => {
                lock(&self.inner).clips.gain = command["value"]
                    .as_f64()
                    .filter(|v| v.is_finite() && *v >= 0.0 && *v <= 2.0)
                    .ok_or("invalid_setting")?
                    as f32;
            }
            "ping" => {}
            _ => return Err("unknown_command".into()),
        }
        self.commit_state_change();
        Ok(self.status())
    }
}
fn validate_settings(value: &Value) -> Result<Map<String, Value>, String> {
    let mut out = Map::new();
    for (key, value) in value.as_object().ok_or("invalid_setting")? {
        if matches!(
            key.as_str(),
            "I_noise_reduce" | "O_noise_reduce" | "f0_repair"
        ) && value.is_boolean()
        {
            out.insert(key.clone(), value.clone());
            continue;
        }
        let (min, max) = match key.as_str() {
            "pitch" => (-24.0, 24.0),
            "formant" => (-2.0, 2.0),
            "in_gain_db" => (-12.0, 24.0),
            "out_gain_db" => (-30.0, 12.0),
            "index_rate" | "rms_mix_rate" => (0.0, 1.0),
            "threhold" => (-60.0, 0.0),
            _ => return Err("invalid_setting".into()),
        };
        let n = value
            .as_f64()
            .filter(|n| n.is_finite() && *n >= min && *n <= max)
            .ok_or("invalid_setting")?;
        out.insert(
            key.clone(),
            if key == "pitch" {
                json!(n.round() as i64)
            } else {
                json!(n)
            },
        );
    }
    Ok(out)
}

#[tauri::command]
pub fn mobile_status() -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = (|| {
        let s = service()?;
        let mut status = s.desktop_status();
        status["session"] = s.snapshot(None);
        status["output_devices"] = Service::outputs();
        Ok(status)
    })();
    result.map_err(|error| crate::diagnostics::command_error("mobile_status", error))
}
fn pairing_host(host: Option<String>, addresses: &[String]) -> Result<String, String> {
    match host {
        Some(host) if addresses.contains(&host) => Ok(host),
        Some(_) => Err("network_unavailable".into()),
        None => addresses
            .first()
            .cloned()
            .ok_or("network_unavailable".into()),
    }
}
#[tauri::command]
pub async fn mobile_pairing(
    host: Option<String>,
) -> Result<Value, crate::diagnostics::CommandError> {
    pairing_invitation(host)
        .await
        .map_err(|error| crate::diagnostics::command_error("mobile_pairing", error))
}

/// Starts listening on the chosen address and returns a one-time pairing invitation and its QR code.
async fn pairing_invitation(host: Option<String>) -> Result<Value, String> {
    let s = service()?;
    let addresses = gateway::addresses();
    let host = pairing_host(host, &addresses)?;
    s.listen(&host).await?;
    let scheme = if s.settings.allow_http {
        "http"
    } else {
        "https"
    };
    let port = s.port.load(Ordering::Acquire);
    let endpoint = format!("{scheme}://{}:{port}", gateway::url_host(&host));
    let name = std::env::var("COMPUTERNAME").unwrap_or_else(|_| "RVC Fabric".into());
    let invitation = lock(&s.inner).pairing.invite(&endpoint, &name)?;
    let mut uri = reqwest::Url::parse("rvcfabric://pair").map_err(|e| e.to_string())?;
    uri.query_pairs_mut()
        .append_pair("data", &invitation.to_string());
    let payload = uri.to_string();
    let svg = qrcode::QrCode::new(payload.as_bytes())
        .map_err(|e| e.to_string())?
        .render::<qrcode::render::svg::Color>()
        .min_dimensions(256, 256)
        .build();
    let firewall_warning = lock(&s.firewall).clone();
    Ok(json!({
        "payload": payload,
        "svg": svg,
        "code": invitation["code"],
        "fingerprint": invitation["fingerprint"],
        "tls": !s.settings.allow_http,
        "firewallWarning": firewall_warning,
        "expires_at": invitation["expires_at"],
        "endpoint": endpoint,
        "addresses": addresses,
        "host": host,
    }))
}
#[tauri::command]
pub async fn mobile_action(action: Value) -> Result<Value, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let s = service()?;
        s.authority.local();
        let _gate = s.operations.lock().await;
        s.authority.local();
        match string(&action, "type") {
            "use" | "computer" => {
                let mut route = lock(&s.inner).route.clone();
                route.input = if string(&action, "type") == "computer" {
                    control::Input::Computer {
                        endpoint_id: string(&action, "endpointId").into(),
                    }
                } else {
                    let id = if string(&action, "id").is_empty() {
                        lock(&s.inner)
                            .online
                            .values()
                            .find(|c| !c.rpc)
                            .map(|c| c.id.clone())
                            .ok_or("device_not_ready")?
                    } else {
                        string(&action, "id").into()
                    };
                    control::Input::Mobile { device_id: id }
                };
                s.set_route(route).await?;
            }
            "disconnect" | "disable" => {
                if selected() {
                    s.stop().await?;
                }
                s.disconnect();
                if string(&action, "type") == "disable" {
                    s.close_listener();
                }
            }
            "revoke" => {
                let id = string(&action, "id");
                lock(&s.inner).pairing.revoke(id)?;
                s.close_device(id).await;
            }
            "rename" => {
                lock(&s.inner)
                    .pairing
                    .devices
                    .rename(string(&action, "id"), string(&action, "name"))
                    .map_err(|e| e.to_string())?;
            }
            "reclaim" => {}
            _ => {
                s.command(action).await?;
            }
        }
        s.authority.changed();
        s.changed();
        Ok(s.desktop_status())
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("mobile_action", error))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn an_unavailable_selected_interface_is_not_silently_replaced() {
        let addresses = vec!["192.168.1.2".into()];
        assert_eq!(pairing_host(None, &addresses).unwrap(), addresses[0]);
        assert!(pairing_host(Some("192.168.2.3".into()), &addresses).is_err());
        assert!(pairing_host(Some("0.0.0.0".into()), &addresses).is_err());
    }
    #[test]
    fn settings_do_not_accept_paths_or_unbounded_values() {
        assert!(
            validate_settings(&json!({"pitch":12,"I_noise_reduce":true,"out_gain_db":-6})).is_ok()
        );
        for patch in [
            json!({"pth_path":"anything"}),
            json!({"pitch":25}),
            json!({"I_noise_reduce":"true"}),
            json!([]),
            json!({"out_gain_db":100}),
        ] {
            assert!(validate_settings(&patch).is_err());
        }
    }
}
