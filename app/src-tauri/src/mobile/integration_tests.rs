//! Real HTTPS/WSS transport with an injected engine (no microphone/GPU required).
use super::*;
use futures_util::{FutureExt, SinkExt, StreamExt};
use std::time::Duration;
use tokio_tungstenite::{
    connect_async_tls_with_config,
    tungstenite::{client::IntoClientRequest, Message},
    Connector, MaybeTlsStream, WebSocketStream,
};
type Socket = WebSocketStream<MaybeTlsStream<tokio::net::TcpStream>>;

async fn socket(url: &str, token: &str, ca: Vec<u8>) -> Socket {
    let mut roots = rustls::RootCertStore::empty();
    roots
        .add(rustls::pki_types::CertificateDer::from(ca))
        .unwrap();
    let config = rustls::ClientConfig::builder_with_provider(Arc::new(
        rustls::crypto::ring::default_provider(),
    ))
    .with_safe_default_protocol_versions()
    .unwrap()
    .with_root_certificates(roots)
    .with_no_client_auth();
    let mut request = url.into_client_request().unwrap();
    request
        .headers_mut()
        .insert("authorization", format!("Bearer {token}").parse().unwrap());
    connect_async_tls_with_config(
        request,
        None,
        false,
        Some(Connector::Rustls(Arc::new(config))),
    )
    .await
    .unwrap()
    .0
}
async fn message(ws: &mut Socket) -> Message {
    tokio::time::timeout(Duration::from_secs(8), ws.next())
        .await
        .expect("socket timeout")
        .unwrap()
        .unwrap()
}
async fn value(ws: &mut Socket) -> Value {
    loop {
        if let Message::Text(text) = message(ws).await {
            return serde_json::from_str(&text).unwrap();
        }
    }
}
fn rpc_request(id: u64, method: &str, params: Value) -> Message {
    Message::Text(
        json!({"jsonrpc":"2.0","id":id,"method":method,"params":params})
            .to_string()
            .into(),
    )
}
async fn call(ws: &mut Socket, id: u64, method: &str, params: Value) -> Value {
    ws.send(rpc_request(id, method, params)).await.unwrap();
    tokio::time::timeout(Duration::from_secs(8), async {
        loop {
            let reply = value(ws).await;
            if reply["id"] == id {
                return reply;
            }
        }
    })
    .await
    .expect("RPC reply timeout")
}
fn write_params(lease: &Value, revision: u64, id: &str) -> Value {
    json!({"lease":lease["lease"],"generation":lease["generation"],"expectedRevision":revision,"requestId":id})
}
async fn pair(s: &Arc<Service>, client: &reqwest::Client, base: &str, id: &str) -> String {
    let invite = lock(&s.inner).pairing.invite(base, "Test").unwrap();
    let response = client
        .post(format!("{base}/v1/pair"))
        .json(&json!({"ticket":invite["ticket"],"device_id":id,"name":id}))
        .send()
        .await
        .unwrap()
        .error_for_status()
        .unwrap()
        .json::<Value>()
        .await
        .unwrap();
    response["token"].as_str().unwrap().into()
}
async fn listen_simulated() -> (Arc<Service>, reqwest::Client, Vec<u8>) {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("target/lan-tests")
        .join(pairing::secret());
    std::fs::create_dir_all(root.join("User_Data/mobile")).unwrap();
    std::fs::write(
        root.join("User_Data/mobile/lan-settings.json"),
        r#"{"port":0}"#,
    )
    .unwrap();
    let service = create(
        backend::Backend::Simulated(Mutex::new(
            json!({"state":"idle","input_devices":["Test microphone"]}),
        )),
        root,
    )
    .unwrap();
    service.listen("127.0.0.1").await.unwrap();
    let ca = lock(&service.inner).pairing.tls.ca_certificate().to_vec();
    let client = reqwest::Client::builder()
        .tls_built_in_root_certs(false)
        .add_root_certificate(reqwest::Certificate::from_der(&ca).unwrap())
        .build()
        .unwrap();
    (service, client, ca)
}
#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn tls_pair_control_computer_audio_takeover_and_revoke() {
    let (service, client, ca) = listen_simulated().await;
    let root = service.root.clone();
    let port = service.port.load(Ordering::Acquire);
    let base = format!("https://127.0.0.1:{port}");
    let token = pair(&service, &client, &base, "phone-a").await;
    let token_b = pair(&service, &client, &base, "phone-b").await;
    let mut a = socket(
        &format!("wss://127.0.0.1:{port}/v1/rpc"),
        &token,
        ca.clone(),
    )
    .await;
    let ready = value(&mut a).await;
    assert_eq!(ready["method"], "session.ready");
    let mut b = socket(
        &format!("wss://127.0.0.1:{port}/v1/rpc"),
        &token_b,
        ca.clone(),
    )
    .await;
    value(&mut b).await;
    let mut audio = socket(&format!("wss://127.0.0.1:{port}/v1/ws"), &token, ca.clone()).await;
    let audio_welcome = value(&mut audio).await;
    audio
        .send(Message::Text(
            json!({"type":"stream.attach","version":2})
                .to_string()
                .into(),
        ))
        .await
        .unwrap();
    loop {
        if value(&mut audio).await["type"] == "stream.attached" {
            break;
        }
    }
    audio
        .send(Message::Text(
            json!({"type":"phone_status","microphone_ready":true,"monitor_ready":true})
                .to_string()
                .into(),
        ))
        .await
        .unwrap();
    loop {
        if value(&mut audio).await["type"] == "ack" {
            break;
        }
    }
    assert!(
        !lock(&service.inner).selected,
        "status must not choose input"
    );
    let mut audio_b = socket(
        &format!("wss://127.0.0.1:{port}/v1/ws"),
        &token_b,
        ca.clone(),
    )
    .await;
    value(&mut audio_b).await;
    audio_b
        .send(Message::Text(
            json!({"type":"stream.attach","version":1})
                .to_string()
                .into(),
        ))
        .await
        .unwrap();
    loop {
        if value(&mut audio_b).await["type"] == "stream.attached" {
            break;
        }
    }
    audio_b
        .send(Message::Text(
            json!({"type":"phone_status","monitor_ready":true})
                .to_string()
                .into(),
        ))
        .await
        .unwrap();
    loop {
        if value(&mut audio_b).await["type"] == "ack" {
            break;
        }
    }
    let lease = call(&mut a, 1, "control.acquire", json!({})).await["result"].clone();
    {
        let _operations = service.operations.lock().await;
        service.switching.store(true, Ordering::Release);
        let holder = Holder {
            device_id: "phone-a".into(),
            session_id: string(&ready["params"], "sessionId").into(),
        };
        let reply = service
            .rpc(
                &holder,
                json!({"jsonrpc":"2.0","id":1,"method":"rvc.settings.update",
                    "params":write_params(&lease, 0, "switching")}),
            )
            .now_or_never()
            .expect("RPC write waited for the operation lock")
            .unwrap();
        assert_eq!(reply["error"]["message"], "input_switching");
        let error = service
            .legacy(
                string(&audio_welcome, "control_session"),
                json!({"type":"settings","patch":{"pitch":1}}),
            )
            .now_or_never()
            .expect("legacy write waited for the operation lock")
            .unwrap_err();
        assert_eq!(error, "input_switching");
        service.switching.store(false, Ordering::Release);
    }
    let mut borrowed = write_params(&lease, 0, "borrowed-session");
    borrowed["type"] = json!("settings");
    borrowed["patch"] = json!({"pitch":1});
    borrowed["controlSession"] = ready["params"]["sessionId"].clone();
    audio
        .send(Message::Text(borrowed.to_string().into()))
        .await
        .unwrap();
    loop {
        let reply = value(&mut audio).await;
        if reply["type"] == "error" {
            assert_eq!(
                reply["code"], "control_lost",
                "another connection cannot borrow the holder session"
            );
            break;
        }
    }
    assert_eq!(
        call(&mut b, 1, "control.acquire", json!({})).await["error"]["message"],
        "control_busy"
    );
    let started = call(
        &mut a,
        2,
        "rvc.session.start",
        write_params(&lease, 0, "start"),
    )
    .await;
    assert_eq!(started["result"]["engine"]["state"], "running", "{started}");
    let model_path = root.join("test.pth").to_string_lossy().into_owned();
    *lock(&service.models) =
        vec![json!({"id":"voice-1","path":model_path,"dir":root,"name":"Voice","profiles":[]})];
    let mut select = write_params(&lease, 1, "select");
    select["id"] = json!("voice-1");
    let selected = call(&mut a, 3, "rvc.voice.select", select.clone()).await;
    assert_eq!(selected["result"]["revision"], 2, "{selected}");
    assert_eq!(
        call(&mut a, 4, "rvc.voice.select", select).await["result"],
        selected["result"]
    );
    let before = lock(&service.inner).route.clone();
    let mut bad = write_params(&lease, 2, "bad-route");
    bad["input"] = json!({"kind":"computer","endpointId":""});
    bad["outputs"] = json!([{"kind":"computer","endpointId":"missing-endpoint","enabled":true}]);
    assert!(call(&mut a, 5, "rvc.route.set", bad)
        .await
        .get("error")
        .is_some());
    assert_eq!(
        lock(&service.inner).route,
        before,
        "failed route must not partially commit"
    );
    let mut route = write_params(&lease, 2, "route");
    route["input"] = json!({"kind":"computer","endpointId":""});
    route["outputs"] = json!([
        {"kind":"mobileMonitor","deviceId":"phone-a","enabled":true,"gain":1.0},
        {"kind":"mobileMonitor","deviceId":"phone-b","enabled":true,"gain":1.0}
    ]);
    let routed = call(&mut a, 6, "rvc.route.set", route).await;
    assert_eq!(routed["result"]["revision"], 3, "{routed}");
    // The real-time mixer is allowed to drop a frame while a control snapshot
    // briefly owns the state mutex. Feed several frames as a live source does.
    for _ in 0..10 {
        service.publish_computer(&vec![0.25; audio::FRAME]);
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    loop {
        if let Message::Binary(frame) = message(&mut audio).await {
            assert_eq!(frame.len(), stream::HEADER + audio::FRAME * 2);
            assert_eq!(&frame[..4], b"RVCA");
            assert!(frame[stream::HEADER..].iter().any(|&b| b != 0));
            break;
        }
    }
    loop {
        if let Message::Binary(frame) = message(&mut audio_b).await {
            assert_eq!(
                frame.len(),
                audio::FRAME * 2,
                "v1 must receive raw PCM only"
            );
            assert!(frame.iter().any(|&byte| byte != 0));
            break;
        }
    }
    assert!(
        call(&mut b, 2, "control.acquire", json!({"takeover":true})).await["result"]["mine"]
            == true
    );
    loop {
        if value(&mut a).await["method"] == "control.lost" {
            break;
        }
    }
    assert_eq!(
        call(
            &mut a,
            7,
            "rvc.session.stop",
            write_params(&lease, 3, "old")
        )
        .await["error"]["message"],
        "control_lost"
    );
    lock(&service.inner).pairing.revoke("phone-a").unwrap();
    loop {
        if matches!(message(&mut a).await, Message::Close(_)) {
            break;
        }
    }
    assert_eq!(
        client
            .get(format!("{base}/v1/health"))
            .bearer_auth(&token)
            .send()
            .await
            .unwrap()
            .status(),
        reqwest::StatusCode::UNAUTHORIZED
    );
    assert!(
        service.running(),
        "revoking a remote controller must not stop computer input"
    );
    service.authority.local();
    loop {
        if value(&mut b).await["method"] == "control.lost" {
            break;
        }
    }
    assert!(service.authority.leases.current().is_none());
    service.close_listener();
    drop((a, b, audio, audio_b, service));
    // Detached listeners finish their graceful shutdown before deleting private test data.
    tokio::time::sleep(Duration::from_millis(1100)).await;
    std::fs::remove_dir_all(root).unwrap();
}

async fn wait_until(ready: impl Fn() -> bool) {
    tokio::time::timeout(Duration::from_secs(8), async {
        while !ready() {
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    })
    .await
    .expect("connection state timeout");
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn clip_rpc_preserves_library_controls_and_write_authority() {
    let (service, client, ca) = listen_simulated().await;
    let root = service.root.clone();
    let port = service.port.load(Ordering::Acquire);
    let base = format!("https://127.0.0.1:{port}");
    let token = pair(&service, &client, &base, "clips-phone").await;
    let url = format!("wss://127.0.0.1:{port}/v1/rpc");
    let mut controller = socket(&url, &token, ca.clone()).await;
    value(&mut controller).await;
    let mut viewer = socket(&url, &token, ca).await;
    value(&mut viewer).await;

    // The catalog and authority checks run without a media installation. Where
    // FFmpeg is installed, exercise the real legacy decoder/mixer as well.
    let source = root.join("tone.wav");
    let samples = 48_000u32;
    let mut wav = Vec::new();
    wav.extend_from_slice(b"RIFF");
    wav.extend_from_slice(&(36 + samples * 2).to_le_bytes());
    wav.extend_from_slice(b"WAVEfmt ");
    wav.extend_from_slice(&16u32.to_le_bytes());
    wav.extend_from_slice(&1u16.to_le_bytes());
    wav.extend_from_slice(&1u16.to_le_bytes());
    wav.extend_from_slice(&48_000u32.to_le_bytes());
    wav.extend_from_slice(&96_000u32.to_le_bytes());
    wav.extend_from_slice(&2u16.to_le_bytes());
    wav.extend_from_slice(&16u16.to_le_bytes());
    wav.extend_from_slice(b"data");
    wav.extend_from_slice(&(samples * 2).to_le_bytes());
    for sample in 0..samples {
        wav.extend_from_slice(&(if sample % 100 < 50 { 1000i16 } else { -1000i16 }).to_le_bytes());
    }
    std::fs::write(&source, wav).unwrap();
    let clip_id = "clip-1";
    let mut library = serde_json::to_value(crate::audio_library::Library::default()).unwrap();
    library["assets"] = json!([{"id":"asset-1","path":source,"origin":source,"source_ids":[],"size":samples*2+44,"modified_ms":null,"duration":1.0,"available":true}]);
    library["entries"] = json!([{"id":clip_id,"asset_id":"asset-1","name":"Tone","number":null,"start":0.0,"end":null,"volume":1.0,"looped":false}]);
    std::fs::create_dir_all(root.join("User_Data/audio")).unwrap();
    std::fs::write(
        root.join("User_Data/audio/library.json"),
        library.to_string(),
    )
    .unwrap();
    let catalog = call(&mut viewer, 1, "rvc.catalog", json!({})).await;
    assert_eq!(catalog["result"]["clips"][0]["id"], clip_id);
    assert!(!catalog["result"]["clips"].to_string().contains("tone.wav"));
    assert_eq!(
        call(&mut viewer, 2, "rvc.clip.play", json!({"id":clip_id})).await["error"]["message"],
        "control_required"
    );
    let lease = call(&mut controller, 1, "control.acquire", json!({})).await["result"].clone();
    let mut play = write_params(&lease, 0, "play");
    play["id"] = json!(clip_id);
    assert_eq!(
        call(&mut viewer, 3, "rvc.clip.play", play.clone()).await["error"]["message"],
        "control_lost"
    );
    let mut unknown = play.clone();
    unknown["id"] = json!("missing-clip");
    unknown["requestId"] = json!("unknown-clip");
    assert_eq!(
        call(&mut controller, 2, "rvc.clip.play", unknown).await["error"]["message"],
        "unknown_clip"
    );

    let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
    let tools = fabric_audio::decode::AudioTools::at(&repo);
    let mut revision = 0;
    if tools.ready() {
        for tool in [&tools.ffmpeg, &tools.ffprobe] {
            let destination = root.join(tool.file_name().unwrap());
            if std::fs::hard_link(tool, &destination).is_err() {
                std::fs::copy(tool, destination).unwrap();
            }
        }
        let played = call(&mut controller, 3, "rvc.clip.play", play.clone()).await;
        assert_eq!(played["result"]["tracks"][0]["id"], clip_id, "{played}");
        assert_eq!(played["result"]["revision"], 1);
        assert_eq!(
            call(&mut controller, 4, "rvc.clip.play", play.clone()).await["result"],
            played["result"]
        );
        let mut different = play.clone();
        different["requestId"] = json!("stale-play");
        assert_eq!(
            call(&mut controller, 5, "rvc.clip.play", different).await["error"]["message"],
            "revision_conflict"
        );
        different = play;
        different["id"] = json!("different-clip");
        assert_eq!(
            call(&mut controller, 6, "rvc.clip.play", different).await["error"]["message"],
            "request_id_conflict"
        );
        revision = 1;
        for (action, setting, field) in [
            ("pause", json!(true), "paused"),
            ("loop", json!(true), "loop"),
            ("gain", json!(0.4), "gain"),
            ("pause", json!(false), "paused"),
        ] {
            let mut params = write_params(&lease, revision, &format!("control-{revision}"));
            params["id"] = json!(clip_id);
            params["action"] = json!(action);
            params["value"] = setting.clone();
            let reply = call(&mut controller, 10 + revision, "rvc.clip.control", params).await;
            if field == "gain" {
                assert!(
                    (reply["result"]["tracks"][0][field].as_f64().unwrap() - 0.4).abs() < 0.0001
                );
            } else {
                assert_eq!(reply["result"]["tracks"][0][field], setting, "{reply}");
            }
            revision += 1;
            assert_eq!(reply["result"]["revision"], revision);
        }
        let mut invalid = write_params(&lease, revision, "invalid-gain");
        invalid["id"] = json!(clip_id);
        invalid["action"] = json!("gain");
        invalid["value"] = json!(3);
        assert_eq!(
            call(&mut controller, 20, "rvc.clip.control", invalid).await["error"]["message"],
            "invalid_setting"
        );
        let mut stop = write_params(&lease, revision, "stop-clip");
        stop["id"] = json!(clip_id);
        stop["action"] = json!("stop");
        let stopped = call(&mut controller, 21, "rvc.clip.control", stop).await;
        revision += 1;
        assert_eq!(stopped["result"]["tracks"], json!([]));
        assert_eq!(stopped["result"]["revision"], revision);
        let mut replay = write_params(&lease, revision, "play-again");
        replay["id"] = json!(clip_id);
        let replayed = call(&mut controller, 22, "rvc.clip.play", replay).await;
        revision += 1;
        assert_eq!(replayed["result"]["tracks"][0]["id"], clip_id);
        assert_eq!(replayed["result"]["revision"], revision);
    } else {
        eprintln!("FFmpeg absent: real clip decoder checks were not run");
    }
    let mut stop_all = write_params(&lease, revision, "stop-all");
    stop_all["action"] = json!("stop_all");
    let stopped = call(&mut controller, 30, "rvc.clip.control", stop_all.clone()).await;
    assert_eq!(stopped["result"]["tracks"], json!([]));
    assert_eq!(stopped["result"]["revision"], revision + 1);
    let observed = call(&mut viewer, 4, "rvc.session.get", json!({})).await;
    assert_eq!(observed["result"]["tracks"], json!([]));
    assert_eq!(observed["result"]["revision"], revision + 1);
    service.authority.local();
    assert_eq!(
        call(&mut controller, 31, "rvc.clip.control", stop_all).await["error"]["message"],
        "control_lost"
    );
    service.close_listener();
    drop((controller, viewer, service));
    tokio::time::sleep(Duration::from_millis(1100)).await;
    std::fs::remove_dir_all(root).unwrap();
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn revoked_and_disconnected_sockets_discard_queued_writes() {
    let (service, client, ca) = listen_simulated().await;
    let port = service.port.load(Ordering::Acquire);
    let base = format!("https://127.0.0.1:{port}");
    let rpc_url = format!("wss://127.0.0.1:{port}/v1/rpc");
    for (device_id, revoked) in [("phone-closed", false), ("phone-revoked", true)] {
        let token = pair(&service, &client, &base, device_id).await;
        let mut ws = socket(&rpc_url, &token, ca.clone()).await;
        let ready = value(&mut ws).await;
        let nonce = string(&ready["params"], "sessionId");
        let lease = call(&mut ws, 1, "control.acquire", json!({})).await["result"].clone();
        let closing = lock(&service.inner).online[nonce].closing.clone();
        let mut events = service.events.subscribe();
        let operations = service.operations.lock().await;
        for id in [2, 3] {
            ws.send(rpc_request(
                id,
                "rvc.session.start",
                write_params(&lease, 0, &id.to_string()),
            ))
            .await
            .unwrap();
        }
        // Renewal bypasses the controller, confirming the reader received both writes.
        let renewed = call(&mut ws, 4, "control.renew", lease).await;
        assert_eq!(renewed["result"]["mine"], true);
        if revoked {
            lock(&service.inner).pairing.revoke(device_id).unwrap();
            ws.send(Message::Ping(Vec::new().into())).await.unwrap();
        } else {
            ws.close(None).await.unwrap();
        }
        wait_until(|| closing.load(Ordering::Acquire)).await;
        drop(operations);
        wait_until(|| !lock(&service.inner).online.contains_key(nonce)).await;

        assert!(!service.running());
        assert_eq!(service.authority.revision.load(Ordering::Acquire), 0);
        while let Ok(event) = events.try_recv() {
            assert!(
                !matches!(event, Outgoing::Reply(target, reply) if target == nonce && reply["id"] == 3),
                "the second queued write was dispatched"
            );
        }
        service.authority.local();
    }
    service.close_listener();
    let root = service.root.clone();
    drop(service);
    tokio::time::sleep(Duration::from_millis(1100)).await;
    std::fs::remove_dir_all(root).unwrap();
}
