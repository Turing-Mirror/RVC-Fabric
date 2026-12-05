//! Native private preview. The device is explicit and never follows the OS default.
use crate::audio_session::{self, PlaybackStatus, Player};
use fabric_audio::{format::ClipRange, output};
use std::{path::Path, sync::Mutex};
use tauri::State;

static PREVIEW: Player = Player::new();

fn preview_device_allowed(root: &Path, id: &str) -> Result<(), String> {
    let device = output::devices()?
        .into_iter()
        .find(|device| device.id == id)
        .ok_or("audio_output_device_missing")?;
    let name = device.name.to_lowercase();
    if [
        "cable input",
        "vb-audio",
        "voicemeeter",
        "blackhole",
        "virtual audio",
        "loopback",
    ]
    .iter()
    .any(|part| name.contains(part))
    {
        return Err("audio_preview_device_is_virtual".into());
    }
    if crate::audio_voice::voice_device(root).as_deref() == Some(id) {
        return Err("audio_preview_device_is_voice_output".into());
    }
    let cfg = crate::config::read(root);
    let voice_device = cfg
        .get("sg_output_device")
        .and_then(|value| value.as_str())
        .unwrap_or("")
        .to_lowercase();
    if !voice_device.is_empty() && (name.contains(&voice_device) || voice_device.contains(&name)) {
        return Err("audio_preview_device_is_voice_output".into());
    }
    Ok(())
}

pub fn preview_volume(root: &Path) -> f32 {
    crate::config::read(root)
        .get("audio_preview_volume")
        .and_then(|value| value.as_f64())
        .map_or(1.0, |value| value.clamp(0.0, 1.0) as f32)
}

pub fn refresh_volume(root: &Path) -> Result<(), String> {
    let gain = preview_volume(root);
    crate::audio_voice::set_monitor_gain(gain);
    PREVIEW.set_gain(gain)
}

#[tauri::command]
pub fn audio_preview_devices() -> Result<Vec<output::OutputDevice>, crate::diagnostics::CommandError>
{
    let result: Result<_, String> = output::devices();
    result.map_err(|error| crate::diagnostics::command_error("audio_preview_devices", error))
}

#[tauri::command]
pub async fn audio_preview_start(
    state: State<'_, Mutex<crate::AppState>>,
    entry_id: String,
    device_id: String,
    start: f64,
    end: Option<f64>,
) -> Result<PlaybackStatus, crate::diagnostics::CommandError> {
    let result: Result<_, String> = async {
        let root = crate::root_clone(&state)?;
        let request = PREVIEW.reserve();
        let result = tauri::async_runtime::spawn_blocking(move || {
            preview_device_allowed(&root, &device_id)?;
            let mut source = audio_session::entry(&root, &entry_id)?;
            source.range = ClipRange { start, end };
            source.gain = preview_volume(&root);
            PREVIEW.start(&root, request, source, &device_id)
        })
        .await;
        PREVIEW.release(request);
        result.map_err(|e| e.to_string())?
    }
    .await;
    result.map_err(|error| crate::diagnostics::command_error("audio_preview_start", error))
}

#[tauri::command]
pub fn audio_preview_status() -> PlaybackStatus {
    PREVIEW.status()
}

#[tauri::command]
pub fn audio_preview_pause(
    paused: bool,
) -> Result<PlaybackStatus, crate::diagnostics::CommandError> {
    let result: Result<_, String> = PREVIEW.pause(paused);
    result.map_err(|error| crate::diagnostics::command_error("audio_preview_pause", error))
}

#[tauri::command]
pub fn audio_preview_stop() -> PlaybackStatus {
    PREVIEW.stop()
}
