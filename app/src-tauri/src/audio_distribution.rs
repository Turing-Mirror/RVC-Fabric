//! A clocked mixer independent of hardware. Every destination owns its own
//! bounded ring; a failed or slow endpoint cannot backpressure the mixer.
use fabric_audio::{
    format::PcmFormat,
    output::{self, Mixer, OutputStream, Track},
    resample::Converter,
};
use rtrb::{Producer, RingBuffer};
use std::{
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    thread::JoinHandle,
    time::{Duration, Instant},
};

pub struct Sink {
    stream: OutputStream,
    producer: Producer<f32>,
    converter: Converter,
    capacity: usize,
}
impl Sink {
    pub fn open(id: &str, source: PcmFormat) -> Result<Self, String> {
        let format = output::device_format(id)?;
        let capacity = format.samples_for(0.12)?;
        let (producer, consumer) = RingBuffer::new(capacity);
        let (track, _) = Track::new(consumer, None);
        Ok(Self {
            stream: output::open(id, Mixer::new(format, vec![track])?)?,
            producer,
            converter: Converter::new(source, format)?,
            capacity,
        })
    }
    pub fn write(&mut self, pcm: &[f32]) {
        if self.failed() || self.capacity - self.producer.slots() > self.capacity / 2 {
            return;
        }
        self.converter.process(pcm, |frame| {
            let _ = self.producer.push_entire_slice(frame);
        });
    }
    pub fn failed(&self) -> bool {
        self.stream.failed.load(Ordering::Acquire)
    }
}
pub struct SoftwareOutput {
    stop: Arc<AtomicBool>,
    pub failed: Arc<AtomicBool>,
    pub available: Arc<AtomicBool>,
    lan: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
}
impl SoftwareOutput {
    pub fn start(mixer: Mixer, device: &str) -> Result<Self, String> {
        Self::start_with_publisher(mixer, device, crate::mobile::publish_computer)
    }
    fn start_with_publisher(
        mut mixer: Mixer,
        device: &str,
        publish_pcm: impl Fn(&[f32]) + Send + 'static,
    ) -> Result<Self, String> {
        let format = mixer.format();
        let mut sink = if device.is_empty() {
            None
        } else {
            Sink::open(device, format).ok()
        };
        let mut converter = Converter::new(
            format,
            PcmFormat {
                sample_rate: 48000,
                channels: 1,
            },
        )?;
        let stop = Arc::new(AtomicBool::new(false));
        let stopping = stop.clone();
        let failed = Arc::new(AtomicBool::new(false));
        let available = Arc::new(AtomicBool::new(sink.is_some()));
        let output_available = available.clone();
        let lan = Arc::new(AtomicBool::new(false));
        let publish = lan.clone();
        let thread = std::thread::Builder::new()
            .name("fabric-output-distribution".into())
            .spawn(move || {
                let period = Duration::from_millis(10);
                let mut deadline = Instant::now();
                let mut samples =
                    vec![0.0; format.sample_rate as usize / 100 * format.channels as usize];
                let mut phone = Vec::with_capacity(960);
                while !stopping.load(Ordering::Acquire) {
                    mixer.render(&mut samples);
                    let is_primary = publish.load(Ordering::Acquire);
                    output_available.store(
                        sink.as_ref().is_some_and(|sink| !sink.failed()),
                        Ordering::Release,
                    );
                    if !is_primary || !crate::mobile::computer_route_explicit() {
                        if let Some(sink) = sink.as_mut() {
                            sink.write(&samples);
                        }
                    }
                    if is_primary {
                        phone.clear();
                        converter.process(&samples, |frame| phone.extend_from_slice(frame));
                        publish_pcm(&phone);
                    }
                    deadline += period;
                    let now = Instant::now();
                    if deadline > now {
                        std::thread::sleep(deadline - now);
                    } else if now.duration_since(deadline) > period {
                        deadline = now;
                    }
                }
            })
            .map_err(|e| e.to_string())?;
        Ok(Self {
            stop,
            failed,
            available,
            lan,
            thread: Some(thread),
        })
    }
    pub fn enable_lan(&self) {
        self.lan.store(true, Ordering::Release);
    }
}
impl Drop for SoftwareOutput {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Release);
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn microphone_and_music_reach_downlink_without_a_playback_device() {
        let mut tracks = Vec::new();
        for level in [0.25, 0.5] {
            let (mut producer, consumer) = RingBuffer::new(48_000);
            producer.push_entire_slice(&vec![level; 48_000]).unwrap();
            tracks.push(Track::new(consumer, None).0);
        }
        let mixer = Mixer::new(
            PcmFormat {
                sample_rate: 48_000,
                channels: 1,
            },
            tracks,
        )
        .unwrap();
        let (sender, receiver) = std::sync::mpsc::sync_channel(4);
        let output = SoftwareOutput::start_with_publisher(mixer, "", move |samples| {
            let _ = sender.try_send(samples.to_vec());
        })
        .unwrap();
        output.enable_lan();
        let samples = receiver.recv_timeout(Duration::from_secs(2)).unwrap();
        assert!(!samples.is_empty());
        assert!(samples.iter().all(|sample| (*sample - 0.75).abs() < 0.001));
        assert!(!output.failed.load(Ordering::Acquire));
    }
}
