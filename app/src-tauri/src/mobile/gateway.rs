use super::*;
use axum::{
    extract::{
        ws::{Message, WebSocket},
        ConnectInfo, DefaultBodyLimit, State, WebSocketUpgrade,
    },
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use futures_util::{SinkExt, StreamExt};
use std::{
    net::{IpAddr, SocketAddr},
    time::Duration,
};
use trm_app_protocol::lan::devices::DeviceKind;

pub fn addresses() -> Vec<String> {
    let mut interfaces = if_addrs::get_if_addrs().unwrap_or_default();
    interfaces.sort_by_key(|i| {
        let name = i.name.to_lowercase();
        (
            ["virtual", "vmware", "vethernet", "clash"]
                .iter()
                .any(|v| name.contains(v)),
            i.name.clone(),
        )
    });
    let mut result = Vec::new();
    for interface in interfaces {
        let ip = interface.ip();
        if ip.is_loopback()
            || ip.is_unspecified()
            || match ip {
                IpAddr::V4(ip) => ip.is_link_local(),
                IpAddr::V6(ip) => ip.is_unicast_link_local(),
            }
        {
            continue;
        }
        let address = ip.to_string();
        if !result.contains(&address) {
            result.push(address);
        }
    }
    result
}
fn bearer(headers: &HeaderMap) -> Result<&str, StatusCode> {
    headers
        .get("authorization")
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .ok_or(StatusCode::UNAUTHORIZED)
}
pub(super) fn authorize(s: &Service, headers: &HeaderMap) -> Result<pairing::Device, StatusCode> {
    let device = lock(&s.inner)
        .pairing
        .authorize(bearer(headers)?)
        .ok_or(StatusCode::UNAUTHORIZED)?;
    if device.kind == DeviceKind::Browser || headers.contains_key("origin") {
        let allowed = lock(&s.network)
            .as_ref()
            .map(|(host, _)| {
                format!(
                    "{}://{}:{}",
                    if s.settings.allow_http {
                        "http"
                    } else {
                        "https"
                    },
                    url_host(host),
                    s.port.load(Ordering::Acquire)
                )
            })
            .ok_or(StatusCode::FORBIDDEN)?;
        trm_app_protocol::lan::web::check_origin(
            headers
                .get("host")
                .and_then(|v| v.to_str().ok())
                .unwrap_or(""),
            headers.get("origin").and_then(|v| v.to_str().ok()),
            &[allowed.as_str()],
        )
        .map_err(|_| StatusCode::FORBIDDEN)?;
    }
    Ok(device)
}
pub(super) fn url_host(host: &str) -> String {
    if host.contains(':') {
        format!("[{host}]")
    } else {
        host.into()
    }
}
impl Service {
    pub(super) async fn listen(self: &Arc<Self>, host: &str) -> Result<(), String> {
        let _gate = self.listener.lock().await;
        if self.port.load(Ordering::Acquire) > 0 {
            if lock(&self.network)
                .as_ref()
                .is_some_and(|(address, _)| address == host)
            {
                return Ok(());
            }
            if !lock(&self.inner).online.is_empty() {
                return Err("connection_active".into());
            }
            self.close_listener();
        }
        let address: IpAddr = host.parse().map_err(|_| "invalid_address")?;
        let socket = std::net::TcpListener::bind((address, self.settings.port))
            .map_err(|e| e.to_string())?;
        socket.set_nonblocking(true).map_err(|e| e.to_string())?;
        let port = socket.local_addr().map_err(|e| e.to_string())?.port();
        let tls = if self.settings.allow_http {
            None
        } else {
            let config = lock(&self.inner)
                .pairing
                .tls
                .server_config(&[address])
                .map_err(|e| e.to_string())?;
            Some(axum_server::tls_rustls::RustlsConfig::from_config(
                Arc::new(config),
            ))
        };
        let router = Router::new()
            .route("/v1/pair", post(pair))
            .route("/v1/health", get(health))
            .route("/v1/ws", get(websocket))
            .route("/v1/rpc", get(rpc_socket))
            .route("/v1/uploads", post(media::upload))
            .route("/v1/jobs", post(media::create))
            .route("/v1/jobs/{id}", get(media::status).delete(media::cancel))
            .route("/v1/files/{name}", get(media::download))
            .layer(DefaultBodyLimit::max(media::MAX_UPLOAD))
            .with_state(self.clone());
        let handle = axum_server::Handle::new();
        let stopping = handle.clone();
        let (stop, stopped) = tokio::sync::oneshot::channel();
        *lock(&self.network) = Some((host.into(), stop));
        self.port.store(port, Ordering::Release);
        tokio::spawn(async move {
            let _ = stopped.await;
            stopping.graceful_shutdown(Some(Duration::from_secs(1)));
        });
        let s = self.clone();
        let listening_host = host.to_string();
        tokio::spawn(async move {
            let result = if let Some(tls) = tls {
                match axum_server::from_tcp_rustls(socket, tls) {
                    Ok(server) => {
                        server
                            .handle(handle)
                            .serve(router.into_make_service_with_connect_info::<SocketAddr>())
                            .await
                    }
                    Err(e) => Err(e),
                }
            } else {
                match axum_server::from_tcp(socket) {
                    Ok(server) => {
                        server
                            .handle(handle)
                            .serve(router.into_make_service_with_connect_info::<SocketAddr>())
                            .await
                    }
                    Err(e) => Err(e),
                }
            };
            if let Err(error) = result {
                crate::logging::shell_log!("LAN listener: {error}");
            }
            if s.port.load(Ordering::Acquire) == port
                && lock(&s.network)
                    .as_ref()
                    .is_some_and(|(host, _)| *host == listening_host)
            {
                s.port.store(0, Ordering::Release);
                s.disconnect();
            }
        });
        *lock(&self.firewall) = tokio::task::spawn_blocking(move || firewall::warning(port))
            .await
            .ok()
            .flatten();
        let s = self.clone();
        let tick_host = host.to_string();
        tokio::spawn(async move {
            let mut tick = tokio::time::interval(Duration::from_millis(500));
            let mut previous = Value::Null;
            loop {
                tick.tick().await;
                if s.port.load(Ordering::Acquire) != port
                    || !lock(&s.network)
                        .as_ref()
                        .is_some_and(|(host, _)| *host == tick_host)
                {
                    break;
                }
                s.authority.leases.current();
                let expired: Vec<_> = lock(&s.inner)
                    .online
                    .values()
                    .filter(|c| pairing::now().saturating_sub(c.last_seen) > 45_000)
                    .map(|c| c.nonce.clone())
                    .collect();
                for nonce in expired {
                    let _ = s.events.send(Outgoing::Close(nonce.clone()));
                    s.disconnected(&nonce).await;
                }
                let _ = s.events.send(Outgoing::Json(s.status()));
                let snapshot = s.snapshot(None);
                if snapshot != previous {
                    s.notify("rvc.session.changed", snapshot.clone());
                    previous = snapshot;
                }
                s.changed();
            }
        });
        self.changed();
        Ok(())
    }
}
async fn pair(
    State(s): State<Arc<Service>>,
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    headers: HeaderMap,
    body: axum::body::Bytes,
) -> Response {
    // Browser origins are checked before reading pairing secrets; native tools use no cookies.
    if let Some(origin) = headers.get("origin") {
        let allowed = lock(&s.network)
            .as_ref()
            .map(|(host, _)| {
                format!(
                    "{}://{}:{}",
                    if s.settings.allow_http {
                        "http"
                    } else {
                        "https"
                    },
                    url_host(host),
                    s.port.load(Ordering::Acquire)
                )
            })
            .unwrap_or_default();
        if trm_app_protocol::lan::web::check_origin(
            headers
                .get("host")
                .and_then(|v| v.to_str().ok())
                .unwrap_or(""),
            origin.to_str().ok(),
            &[&allowed],
        )
        .is_err()
        {
            return StatusCode::FORBIDDEN.into_response();
        }
    }
    if body.len() > 4096 {
        return StatusCode::PAYLOAD_TOO_LARGE.into_response();
    }
    let Ok(request) = serde_json::from_slice::<Value>(&body) else {
        return StatusCode::BAD_REQUEST.into_response();
    };
    let result = lock(&s.inner)
        .pairing
        .pair(&request, &peer.ip().to_string());
    match result {
        Ok(mut value) => {
            value["name"] =
                json!(std::env::var("COMPUTERNAME").unwrap_or_else(|_| "RVC Fabric".into()));
            s.changed();
            Json(value).into_response()
        }
        Err(code) => (
            if code == "rate_limited" {
                StatusCode::TOO_MANY_REQUESTS
            } else {
                StatusCode::BAD_REQUEST
            },
            Json(json!({"error":code})),
        )
            .into_response(),
    }
}
async fn health(
    State(s): State<Arc<Service>>,
    headers: HeaderMap,
) -> Result<Json<Value>, StatusCode> {
    authorize(&s, &headers)?;
    Ok(Json(json!({
        "version": env!("CARGO_PKG_VERSION"),
        "protocol": 2,
        "session_id": s.session,
        "running": s.running(),
    })))
}
async fn websocket(
    State(s): State<Arc<Service>>,
    headers: HeaderMap,
    ws: WebSocketUpgrade,
) -> Response {
    upgrade(s, headers, ws, false)
}
async fn rpc_socket(
    State(s): State<Arc<Service>>,
    headers: HeaderMap,
    ws: WebSocketUpgrade,
) -> Response {
    upgrade(s, headers, ws, true)
}
fn upgrade(s: Arc<Service>, headers: HeaderMap, ws: WebSocketUpgrade, rpc: bool) -> Response {
    let device = match authorize(&s, &headers) {
        Ok(d) => d,
        Err(code) => return code.into_response(),
    };
    let token = bearer(&headers).unwrap().to_string();
    ws.max_message_size(64 * 1024)
        .on_upgrade(move |socket| connected(s, socket, device, token, rpc))
}
/// What the socket writer does with the next broadcast item.
enum Next {
    Send(Message),
    Skip,
    Stop,
}

/// A broadcast event as this connection should see it. Control state is marked `mine`
/// for the holder; replies and closes addressed to other connections are skipped.
fn event_message(
    event: Result<Outgoing, broadcast::error::RecvError>,
    rpc: bool,
    nonce: &str,
    holder: &Holder,
    service: &Service,
) -> Next {
    match event {
        Ok(Outgoing::Json(mut value)) => {
            if rpc && value["jsonrpc"] != "2.0" {
                return Next::Skip;
            }
            let control = match string(&value, "method") {
                "control.changed" => value.get_mut("params"),
                "rvc.session.changed" => value["params"].get_mut("control"),
                _ => None,
            };
            if let Some(control) = control {
                let active = &control["holder"];
                let mine = active["device_id"] == holder.device_id
                    && active["session_id"] == holder.session_id;
                control["mine"] = json!(mine);
            }
            Next::Send(Message::Text(value.to_string().into()))
        }
        Ok(Outgoing::Reply(target, value)) if target == nonce => {
            Next::Send(Message::Text(value.to_string().into()))
        }
        Ok(Outgoing::Reply(..)) => Next::Skip,
        Ok(Outgoing::Close(target)) if target == nonce => Next::Stop,
        Ok(Outgoing::Close(_)) => Next::Skip,
        // Missed events: send a full snapshot instead.
        Err(broadcast::error::RecvError::Lagged(_)) => {
            let snapshot = json!({
                "jsonrpc": "2.0",
                "method": "rvc.session.changed",
                "params": service.snapshot(Some(holder)),
            });
            Next::Send(Message::Text(snapshot.to_string().into()))
        }
        Err(_) => Next::Stop,
    }
}

/// Encodes a converted audio frame for this phone, if it is routed here and ready to play.
fn audio_message(packet: &AudioPacket, nonce: &str, service: &Service) -> Next {
    if packet.generation != service.audio_generation.load(Ordering::Acquire) {
        return Next::Skip;
    }
    let settings = {
        let inner = lock(&service.inner);
        inner.online.get(nonce).and_then(|c| {
            // An unrouted phone still hears the mix when it is the implicit input.
            let implicit =
                !inner.route_explicit && inner.route.mobile_input() == Some(c.id.as_str());
            let gain = inner
                .route
                .mobile_gain(&c.id)
                .or_else(|| implicit.then_some(1.0))?;
            let ready = c.downlink_ready() || c.stream.version == 0;
            ready.then_some((c.stream.version, gain))
        })
    };
    let Some((version, gain)) = settings else {
        return Next::Skip;
    };
    let bytes = stream::encode(
        &packet.pcm,
        version,
        service.stream_id,
        packet.generation,
        packet.sequence,
        packet.sample_time,
        gain,
    );
    Next::Send(Message::Binary(bytes.into()))
}

async fn connected(
    s: Arc<Service>,
    socket: WebSocket,
    device: pairing::Device,
    token: String,
    rpc: bool,
) {
    let nonce = pairing::secret();
    let mut events = s.events.subscribe();
    let mut audio = s.audio_events.subscribe();
    let closing = Arc::new(AtomicBool::new(false));
    {
        let mut inner = lock(&s.inner);
        if inner.pairing.authorize(&token).is_none() {
            return;
        }
        inner.online.insert(
            nonce.clone(),
            Connection {
                id: device.id.clone(),
                name: device.name.clone(),
                nonce: nonce.clone(),
                phone: json!({}),
                last_seen: pairing::now(),
                last_audio: pairing::now(),
                stream: stream::Negotiation::default(),
                token: token.clone(),
                rpc,
                closing: closing.clone(),
            },
        );
        let _ = inner.pairing.devices.touch(&device.id);
    }
    let holder = Holder {
        device_id: device.id.clone(),
        session_id: nonce.clone(),
    };
    let welcome = if rpc {
        json!({
            "jsonrpc": "2.0",
            "method": "session.ready",
            "params": {
                "sessionId": nonce,
                "bootId": s.session,
                "renewIntervalMs": s.settings.renew_interval_ms,
            },
        })
    } else {
        let service = s.clone();
        let mut welcome = tokio::task::spawn_blocking(move || service.refresh())
            .await
            .unwrap_or_else(|_| s.status());
        welcome["type"] = json!("welcome");
        welcome["protocol"] = json!(2);
        welcome["control_session"] = json!(nonce);
        welcome["sample_rate"] = json!(audio::RATE);
        welcome["frame_samples"] = json!(audio::FRAME);
        welcome["streamId"] = json!(s.stream_id);
        welcome["generation"] = json!(s.audio_generation.load(Ordering::Acquire));
        welcome["session_id"] = json!(s.session);
        welcome
    };
    let (mut sender, mut receiver) = socket.split();
    if sender
        .send(Message::Text(welcome.to_string().into()))
        .await
        .is_err()
    {
        s.disconnected(&nonce).await;
        return;
    }
    let writer_service = s.clone();
    let writer_nonce = nonce.clone();
    let writer_holder = holder.clone();
    let mut writer = tokio::spawn(async move {
        loop {
            let next = tokio::select! {
                biased;
                event = events.recv() => {
                    event_message(event, rpc, &writer_nonce, &writer_holder, &writer_service)
                }
                frame = audio.recv(), if !rpc => match frame {
                    Ok(packet) => audio_message(&packet, &writer_nonce, &writer_service),
                    Err(broadcast::error::RecvError::Lagged(_)) => Next::Skip,
                    Err(_) => Next::Stop,
                },
            };
            let message = match next {
                Next::Send(message) => message,
                Next::Skip => continue,
                Next::Stop => break,
            };
            if !matches!(
                tokio::time::timeout(Duration::from_secs(2), sender.send(message)).await,
                Ok(Ok(()))
            ) {
                break;
            }
        }
        let _ = sender.close().await;
    });
    let (commands, mut queue) = tokio::sync::mpsc::channel::<Value>(32);
    let reader_holder = holder.clone();
    let command_service = s.clone();
    let command_nonce = nonce.clone();
    let controller_closing = closing.clone();
    let controller = tokio::spawn(async move {
        while let Some(request) = queue.recv().await {
            if controller_closing.load(Ordering::Acquire) {
                break;
            }
            let reply = if rpc {
                command_service.rpc(&holder, request).await
            } else {
                let id = request["request_id"].clone();
                let mut result = match command_service.legacy(&command_nonce, request).await {
                    Ok(value) => value,
                    Err(code) => json!({"type":"error","code":code}),
                };
                result["request_id"] = id;
                Some(result)
            };
            if let Some(reply) = reply {
                let _ = command_service
                    .events
                    .send(Outgoing::Reply(command_nonce.clone(), reply));
            }
        }
    });
    let mut writer_done = false;
    loop {
        let message = tokio::select! {
            message = receiver.next() => match message {
                Some(Ok(message)) => message,
                _ => break,
            },
            _ = &mut writer => {
                writer_done = true;
                break;
            },
        };
        {
            let mut inner = lock(&s.inner);
            if inner.pairing.authorize(&token).is_none() {
                break;
            }
            let Some(connection) = inner.online.get_mut(&nonce) else {
                break;
            };
            connection.last_seen = pairing::now();
            let _ = inner.pairing.devices.touch(&device.id);
        }
        match message {
            Message::Text(text) => match serde_json::from_str::<Value>(&text) {
                Ok(request) => {
                    if rpc && request["method"] == "control.renew" {
                        if let Some(reply) = s.rpc(&reader_holder, request).await {
                            let _ = s.events.send(Outgoing::Reply(nonce.clone(), reply));
                        }
                        continue;
                    }
                    if !rpc && request["type"] == "control.renew" {
                        let reply = match s.legacy(&nonce, request).await {
                            Ok(v) => v,
                            Err(code) => json!({"type":"error","code":code}),
                        };
                        let _ = s.events.send(Outgoing::Reply(nonce.clone(), reply));
                        continue;
                    }
                    if let Err(error) = commands.try_send(request) {
                        let request = error.into_inner();
                        let id = if rpc {
                            match request.get("id") {
                                Some(id) => id.clone(),
                                None if request.is_object() => continue,
                                None => Value::Null,
                            }
                        } else {
                            Value::Null
                        };
                        let reply = rpc_error(id, -32000, "command_busy");
                        let _ = s.events.send(Outgoing::Reply(nonce.clone(), reply));
                    }
                }
                Err(_) => {
                    let reply = rpc_error(Value::Null, -32700, "parse_error");
                    let _ = s.events.send(Outgoing::Reply(nonce.clone(), reply));
                }
            },
            Message::Binary(bytes) if !rpc => {
                let mut inner = lock(&s.inner);
                if inner.route.mobile_input() != Some(device.id.as_str()) {
                    continue;
                }
                let Some(connection) = inner.online.get(&nonce) else {
                    continue;
                };
                if !connection.microphone_ready()
                    && (connection.phone.as_object().is_some_and(|m| !m.is_empty())
                        || inner
                            .online
                            .values()
                            .any(|c| c.id == device.id && c.microphone_ready()))
                {
                    continue;
                }
                let generation = s.audio_generation.load(Ordering::Acquire);
                let pcm = inner.online.get_mut(&nonce).and_then(|c| {
                    c.last_audio = pairing::now();
                    c.stream
                        .decode(&bytes, s.stream_id, generation)
                        .ok()
                        .map(<[u8]>::to_vec)
                });
                if let (Some(pcm), Some(input)) = (pcm, inner.input.as_ref()) {
                    if !input.send(pcm) {
                        inner.drops += 1;
                    }
                }
            }
            Message::Close(_) => break,
            _ => {}
        }
    }
    closing.store(true, Ordering::Release);
    // Do not cancel an in-flight mutation: it must either commit or roll back.
    drop(commands);
    if !writer_done {
        writer.abort();
        let _ = writer.await;
    }
    let _ = controller.await;
    s.disconnected(&nonce).await;
}
