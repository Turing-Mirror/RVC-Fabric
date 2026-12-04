use super::*;
use control::{Input, Route};
use trm_app_protocol::lan::{devices::DeviceEvent, lease::LeaseEvent};

pub struct LocalOperation {
    service: Arc<Service>,
    _guard: Option<tokio::sync::OwnedMutexGuard<()>>,
}
impl Drop for LocalOperation {
    fn drop(&mut self) {
        self.service.commit_state_change();
    }
}
pub async fn local_operation() -> Option<LocalOperation> {
    let service = SERVICE.get()?.clone();
    service.authority.local();
    let guard = service.operations.clone().lock_owned().await;
    service.authority.local();
    Some(LocalOperation {
        service,
        _guard: Some(guard),
    })
}
pub fn local_stop_operation() -> Option<LocalOperation> {
    let service = SERVICE.get()?.clone();
    service.authority.local();
    let guard = service.operations.clone().try_lock_owned().ok();
    if guard.is_some() {
        service.authority.local();
    }
    Some(LocalOperation {
        service,
        _guard: guard,
    })
}
impl Service {
    pub(super) fn notify(&self, method: &str, params: Value) {
        let _ = self.events.send(Outgoing::Json(
            json!({"jsonrpc":"2.0","method":method,"params":params}),
        ));
    }
    pub(super) fn snapshot(&self, holder: Option<&Holder>) -> Value {
        let status = self.status();
        let engine = self.engine();
        let devices = self.desktop_status()["devices"].clone();
        let inner = lock(&self.inner);
        let mut route = serde_json::to_value(&inner.route).unwrap();
        for output in route["outputs"].as_array_mut().unwrap() {
            let available = if string(output, "kind").starts_with("mobile") {
                let key = if output["kind"] == "mobileInject" {
                    "injection_ready"
                } else {
                    "monitor_ready"
                };
                inner
                    .online
                    .values()
                    .any(|c| c.id == output["deviceId"] && !c.rpc && c.phone[key] == true)
            } else {
                match string(output, "kind") {
                    "computer" => {
                        if inner.route_explicit {
                            inner.output.as_ref().is_some_and(|m| !m.failed())
                        } else {
                            crate::audio_voice::output_available(string(output, "endpointId"))
                        }
                    }
                    "monitor" => inner.monitor.as_ref().is_some_and(|m| !m.failed()),
                    _ => false,
                }
            };
            output["available"] = json!(available);
        }
        json!({"bootId":self.session,"revision":self.authority.revision.load(Ordering::Acquire),
            "streamId":self.stream_id,"generation":self.audio_generation.load(Ordering::Acquire),
            "engine":{"state":if self.running(){"running"}else{string(&engine,"state")},
                "voice":status["voice"],"preset":status["profile"],"settings":status["settings"],
                "operation":if self.converting(){"conversion"}else if self.switching.load(Ordering::Acquire){"input_switching"}else{""},
                "error":if engine["state"]=="error"{"engine_failed"}else{""}},
            "route":route,"devices":devices,"control":self.authority.snapshot(holder),
            "tracks":status["tracks"]})
    }
    pub(super) async fn close_device(&self, id: &str) {
        let (nonces, stop) = {
            let mut inner = lock(&self.inner);
            let nonces: Vec<_> = inner
                .online
                .values()
                .filter(|c| c.id == id)
                .map(|c| c.nonce.clone())
                .collect();
            for nonce in &nonces {
                inner.online.remove(nonce);
            }
            (nonces, inner.route.mobile_input() == Some(id))
        };
        for nonce in nonces {
            let _ = self.events.send(Outgoing::Close(nonce));
        }
        if self
            .authority
            .leases
            .current()
            .is_some_and(|a| a.holder.device_id == id)
        {
            self.authority.local();
        }
        if stop {
            let _ = self.stop().await;
        }
    }
    /// Follows control lease and paired-device changes until the service is dropped.
    pub(super) fn start_events(self: &Arc<Self>) {
        let mut leases = self.authority.leases.subscribe();
        let mut devices = lock(&self.inner).pairing.devices.subscribe();
        let weak = Arc::downgrade(self);
        tauri::async_runtime::spawn(async move {
            loop {
                tokio::select! {
                    event = leases.recv() => {
                        let Some(service) = weak.upgrade() else { break };
                        match event {
                            Ok(event) => service.on_lease_event(event),
                            Err(broadcast::error::RecvError::Lagged(_)) => {
                                service.notify("control.changed", service.authority.snapshot(None));
                            }
                            Err(_) => break,
                        }
                    }
                    event = devices.recv() => {
                        let Some(service) = weak.upgrade() else { break };
                        let _guard = service.operations.lock().await;
                        match event {
                            Ok(event) => service.on_device_event(event).await,
                            // Missed events: recheck every connection's pairing.
                            Err(broadcast::error::RecvError::Lagged(_)) => service.close_unpaired().await,
                            Err(_) => break,
                        }
                        service.changed();
                    }
                }
            }
        });
    }
    /// Tells the previous holder it lost control, then announces the new state.
    fn on_lease_event(&self, event: LeaseEvent) {
        let previous = match event {
            LeaseEvent::TakenOver { previous, .. }
            | LeaseEvent::RevokedByLocal { previous }
            | LeaseEvent::Expired { previous }
            | LeaseEvent::Released { previous } => Some(previous),
            LeaseEvent::Acquired { .. } => None,
        };
        if let Some(previous) = previous {
            let message = json!({
                "jsonrpc": "2.0",
                "method": "control.lost",
                "params": { "lease": previous.lease.id, "generation": previous.lease.generation },
            });
            let _ = self
                .events
                .send(Outgoing::Reply(previous.holder.session_id.clone(), message));
        }
        self.notify("control.changed", self.authority.snapshot(None));
        self.changed();
    }
    async fn on_device_event(&self, event: DeviceEvent) {
        match event {
            DeviceEvent::Revoked { device_id } => self.close_device(&device_id).await,
            DeviceEvent::Paired { .. } => self.close_unpaired().await,
            DeviceEvent::Renamed { device } => {
                let mut inner = lock(&self.inner);
                for connection in inner.online.values_mut().filter(|c| c.id == device.id) {
                    connection.name = device.name.clone();
                }
            }
        }
    }
    /// Closes connections whose device token no longer authorizes.
    async fn close_unpaired(&self) {
        let invalid: Vec<_> = {
            let inner = lock(&self.inner);
            inner
                .online
                .values()
                .filter(|c| inner.pairing.authorize(&c.token).is_none())
                .map(|c| c.id.clone())
                .collect()
        };
        for id in invalid {
            self.close_device(&id).await;
        }
    }
    pub(super) async fn set_route(&self, route: Route) -> Result<(), String> {
        route.validate()?;
        control::resource_check(
            self.converting() || crate::sts::is_busy(),
            self.switching.load(Ordering::Acquire),
            true,
        )?;
        // Resolve and prepare every destination before touching the effective route.
        let input_name =
            match &route.input {
                Input::Computer { endpoint_id } if !endpoint_id.is_empty() => {
                    let status = self.engine();
                    let names = status["input_devices"]
                        .as_array()
                        .ok_or("device_not_ready")?;
                    Some(
                        names
                            .iter()
                            .filter_map(Value::as_str)
                            .find(|name| catalog::id(name) == *endpoint_id)
                            .ok_or("device_not_ready")?
                            .to_string(),
                    )
                }
                Input::Mobile { device_id } => {
                    if !lock(&self.inner).online.values().any(|c| {
                        &c.id == device_id && !c.rpc && c.phone["microphone_ready"] == true
                    }) {
                        return Err("device_not_ready".into());
                    }
                    None
                }
                _ => None,
            };
        let mut monitor = None;
        let mut output = None;
        let mut monitor_id = String::new();
        let mut output_id = String::new();
        for destination in &route.outputs {
            if !destination.enabled {
                continue;
            }
            match destination.kind.as_str() {
                "computer" | "monitor" => {
                    let id = destination.endpoint_id.clone();
                    if id.is_empty() {
                        return Err("device_not_ready".into());
                    }
                    let target = id.clone();
                    let sink = tokio::task::spawn_blocking(move || audio::Monitor::open(&target))
                        .await
                        .map_err(|e| e.to_string())?
                        .map_err(|_| "device_not_ready")?;
                    if destination.kind == "computer" {
                        output = Some(sink);
                        output_id = id;
                    } else {
                        monitor = Some(sink);
                        monitor_id = id;
                    }
                }
                _ => {
                    if !lock(&self.inner)
                        .pairing
                        .devices
                        .list()
                        .iter()
                        .any(|d| d.id == destination.device_id)
                    {
                        return Err("unknown_device".into());
                    }
                }
            }
        }
        let (old, old_explicit) = {
            let inner = lock(&self.inner);
            (inner.route.clone(), inner.route_explicit)
        };
        let switching = old.input != route.input;
        let old_config = crate::config::read(&self.root);
        self.explicit_computer_route
            .store(route.mobile_input().is_none(), Ordering::Release);
        let running = self.running();
        self.switching.store(switching, Ordering::Release);
        let result: Result<(), String> = async {
            if switching && running {
                self.stop().await?;
            }
            if let Some(name) = &input_name {
                let mut patch = Map::new();
                patch.insert("sg_input_device".into(), json!(name));
                crate::config::update(&self.root, patch)?;
            }
            if switching {
                let mut inner = lock(&self.inner);
                inner.starting_route = Some(route.clone());
                inner.selected = route.mobile_input().is_some();
            }
            if switching && running {
                let result = self.backend.start().await?;
                if result["state"] != "running" {
                    return Err("engine_start_failed".into());
                }
            }
            Ok(())
        }
        .await;
        if let Err(error) = result {
            {
                let mut inner = lock(&self.inner);
                inner.starting_route = None;
                inner.selected = old.mobile_input().is_some();
                inner.route_explicit = old_explicit;
            }
            self.explicit_computer_route.store(
                old_explicit && old.mobile_input().is_none(),
                Ordering::Release,
            );
            if let Some(value) = old_config.get("sg_input_device") {
                let mut patch = Map::new();
                patch.insert("sg_input_device".into(), value.clone());
                let _ = crate::config::update(&self.root, patch);
            }
            self.switching.store(false, Ordering::Release);
            if switching && running {
                let _ = self.backend.start().await;
            }
            return Err(error);
        }
        {
            let mut inner = lock(&self.inner);
            inner.route = route;
            inner.route_explicit = true;
            inner.starting_route = None;
            inner.monitor = monitor;
            inner.output = output;
            inner.monitor_device = monitor_id;
            inner.output_device = output_id;
        }
        if switching {
            self.audio_generation.fetch_add(1, Ordering::AcqRel);
        }
        self.switching.store(false, Ordering::Release);
        let _ = tokio::task::spawn_blocking(crate::audio_voice::use_explicit_route).await;
        self.notify("rvc.route.changed", self.snapshot(None)["route"].clone());
        Ok(())
    }
    pub(super) async fn rpc(self: &Arc<Self>, holder: &Holder, request: Value) -> Option<Value> {
        if let Value::Array(requests) = request {
            if requests.is_empty() {
                return Some(rpc_error(Value::Null, -32600, "invalid_request"));
            }
            let mut replies = Vec::new();
            for request in requests {
                if let Some(reply) = self.rpc_one(holder, request).await {
                    replies.push(reply);
                }
            }
            return (!replies.is_empty()).then(|| json!(replies));
        }
        self.rpc_one(holder, request).await
    }
    async fn rpc_one(self: &Arc<Self>, holder: &Holder, request: Value) -> Option<Value> {
        let id = request.get("id").cloned();
        let bad_id = id
            .as_ref()
            .is_some_and(|id| !id.is_null() && !id.is_string() && !id.is_number());
        if request["jsonrpc"] != "2.0"
            || !request["method"].is_string()
            || bad_id
            || request.get("params").is_some_and(|p| !p.is_object())
        {
            return Some(rpc_error(
                id.unwrap_or(Value::Null),
                -32600,
                "invalid_request",
            ));
        }
        let params = request.get("params").cloned().unwrap_or(json!({}));
        let result = self
            .dispatch(holder, string(&request, "method"), params)
            .await;
        // Notifications (no id) get no reply.
        let id = id?;
        Some(match result {
            Ok(result) => json!({ "jsonrpc": "2.0", "id": id, "result": result }),
            Err(code) => {
                let number = if code == "method_not_found" {
                    -32601
                } else {
                    -32000
                };
                let mut reply = rpc_error(id, number, &code);
                let revision = self.authority.revision.load(Ordering::Acquire);
                reply["error"]["data"] = json!({ "revision": revision });
                reply
            }
        })
    }
    fn authorize_session(&self, holder: &Holder) -> Result<(), String> {
        let inner = lock(&self.inner);
        if inner.online.get(&holder.session_id).is_some_and(|c| {
            c.id == holder.device_id
                && !c.closing.load(Ordering::Acquire)
                && inner.pairing.authorize(&c.token).is_some()
        }) {
            Ok(())
        } else {
            Err("unauthorized".into())
        }
    }
    async fn dispatch(
        self: &Arc<Self>,
        holder: &Holder,
        method: &str,
        params: Value,
    ) -> Result<Value, String> {
        self.authorize_session(holder)?;
        if method == "rvc.session.get" {
            return Ok(self.snapshot(Some(holder)));
        }
        if matches!(
            method,
            "rvc.session.start"
                | "rvc.voice.select"
                | "rvc.preset.select"
                | "rvc.settings.update"
                | "rvc.route.set"
        ) && self.switching.load(Ordering::Acquire)
        {
            return Err("input_switching".into());
        }
        self.write_limit
            .check(&holder.device_id)
            .map_err(|e| e.to_string())?;
        if method == "rvc.catalog" {
            let state = self.clone();
            let catalog = tokio::task::spawn_blocking(move || state.refresh())
                .await
                .map_err(|_| "catalog_failed")?;
            self.authorize_session(holder)?;
            let inputs = self.engine()["input_devices"].as_array().map(|devices| {
                devices
                    .iter()
                    .filter_map(Value::as_str)
                    .map(|name| json!({ "id": catalog::id(name), "name": name }))
                    .collect::<Vec<_>>()
            });
            return Ok(json!({
                "voices": catalog["voices"],
                "clips": catalog["clips"],
                "inputs": inputs,
                "outputs": Service::outputs(),
            }));
        }
        // Renewal does not change ownership or generation and must stay available
        // while a cold engine start is awaiting the worker.
        if method == "control.renew" {
            self.authority.check(holder, &params)?;
            self.authority
                .leases
                .renew(string(&params, "lease"))
                .map_err(|e| e.to_string())?;
            return Ok(self.authority.snapshot(Some(holder)));
        }
        let _guard = self.operations.lock().await;
        // Revocation and queued work share this execution sequence.
        self.authorize_session(holder)?;
        match method {
            "control.acquire" => {
                self.authority
                    .leases
                    .acquire(
                        holder.clone(),
                        params["takeover"].as_bool().unwrap_or(false),
                    )
                    .map_err(|e| e.to_string())?;
                return Ok(self.authority.snapshot(Some(holder)));
            }
            "control.release" => {
                self.authority.check(holder, &params)?;
                self.authority
                    .leases
                    .release(string(&params, "lease"))
                    .map_err(|e| e.to_string())?;
                return Ok(self.authority.snapshot(Some(holder)));
            }
            _ => {}
        }
        let command = match method {
            "rvc.session.start" => json!({"type":"start"}),
            "rvc.session.stop" => json!({"type":"stop"}),
            "rvc.voice.select" => json!({"type":"select","voice":params["id"]}),
            "rvc.preset.select" => json!({"type":"preset","id":params["id"]}),
            "rvc.settings.update" => json!({"type":"settings","patch":params["patch"]}),
            "rvc.route.set" => {
                json!({"type":"route","route":{"input":params["input"],"outputs":params["outputs"]}})
            }
            "rvc.clip.play" => json!({"type":"play","id":params["id"]}),
            "rvc.clip.control" => {
                if !matches!(
                    string(&params, "action"),
                    "pause" | "stop" | "stop_all" | "loop" | "gain" | "seek"
                ) {
                    return Err("invalid_setting".into());
                }
                json!({"type":"clip","id":params["id"],"action":params["action"],"value":params["value"]})
            }
            _ => return Err("method_not_found".into()),
        };
        let mut identity = params.clone();
        identity["_method"] = json!(method);
        if let Some(cached) = self.authority.begin(holder, &identity)? {
            return Ok(cached);
        }
        self.command(command).await.map_err(public_error)?;
        let result = self.snapshot(Some(holder));
        self.authority.commit(holder, identity, result.clone());
        Ok(result)
    }
    pub(super) async fn legacy(
        self: &Arc<Self>,
        nonce: &str,
        request: Value,
    ) -> Result<Value, String> {
        let holder = Holder {
            device_id: lock(&self.inner)
                .online
                .get(nonce)
                .ok_or("unauthorized")?
                .id
                .clone(),
            session_id: nonce.into(),
        };
        self.authorize_session(&holder)?;
        let kind = string(&request, "type");
        if kind == "phone_status" {
            self.write_limit
                .check(&holder.device_id)
                .map_err(|e| e.to_string())?;
            let mut inner = lock(&self.inner);
            let c = inner.online.get_mut(nonce).ok_or("unauthorized")?;
            c.phone = request;
            drop(inner);
            self.notify("rvc.session.changed", self.snapshot(None));
            self.changed();
            return Ok(json!({"type":"ack"}));
        }
        if kind == "stream.attach" {
            let mut inner = lock(&self.inner);
            let c = inner.online.get_mut(nonce).ok_or("unauthorized")?;
            c.stream
                .reattach(request["version"].as_u64().ok_or("invalid_setting")?)?;
            return Ok(json!({
                "type": "stream.attached",
                "version": c.stream.version,
                "streamId": self.stream_id,
                "generation": self.audio_generation.load(Ordering::Acquire),
                "sampleRate": audio::RATE,
                "frameSamples": audio::FRAME,
            }));
        }
        if matches!(kind, "ping" | "refresh") {
            return Ok(if kind == "refresh" {
                self.refresh()
            } else {
                self.status()
            });
        }
        if kind.starts_with("control.") {
            return self.dispatch(&holder, kind, request.clone()).await;
        }
        if kind != "stop" && self.switching.load(Ordering::Acquire) {
            return Err("input_switching".into());
        }
        self.write_limit
            .check(&holder.device_id)
            .map_err(|e| e.to_string())?;
        let _guard = self.operations.lock().await;
        self.authorize_session(&holder)?;
        if let Some(result) = self.authority.begin(&holder, &request)? {
            return Ok(result);
        }
        let result = self.command(request.clone()).await.map_err(public_error)?;
        self.authority.commit(&holder, request, result.clone());
        Ok(result)
    }
}
fn public_error(error: String) -> String {
    if error.len() < 80 && error.bytes().all(|b| b.is_ascii_lowercase() || b == b'_') {
        error
    } else {
        "engine_failed".into()
    }
}
