//! V2: RVCA, version/reserved (4 bytes), stream/generation/sequence/time (4x u64 BE).
use super::audio;
pub const HEADER: usize = 40;
#[derive(Clone, Default)]
pub struct Negotiation {
    pub version: u8,
    pub last_sequence: Option<u64>,
    last_generation: Option<u64>,
}
impl Negotiation {
    pub fn reattach(&mut self, version: u64) -> Result<(), String> {
        if !matches!(version, 1 | 2) {
            return Err("unsupported_stream_version".into());
        }
        self.version = version as u8;
        Ok(())
    }
    pub fn decode<'a>(
        &mut self,
        bytes: &'a [u8],
        stream: u64,
        generation: u64,
    ) -> Result<&'a [u8], String> {
        if self.version <= 1 {
            return if bytes.len() == audio::FRAME * 2 {
                Ok(bytes)
            } else {
                Err("invalid_audio_frame".into())
            };
        }
        if bytes.len() != HEADER + audio::FRAME * 2
            || &bytes[..4] != b"RVCA"
            || bytes[4..8] != [2, 0, 0, 0]
        {
            return Err("invalid_audio_frame".into());
        }
        let field = |at| u64::from_be_bytes(bytes[at..at + 8].try_into().unwrap());
        let sequence = field(24);
        if field(8) != stream || field(16) != generation {
            return Err("stale_audio_frame".into());
        }
        if self.last_generation != Some(generation) {
            self.last_sequence = None;
            self.last_generation = Some(generation);
        }
        if self.last_sequence.is_some_and(|s| sequence <= s) {
            return Err("stale_audio_frame".into());
        }
        self.last_sequence = Some(sequence);
        Ok(&bytes[HEADER..])
    }
}
pub fn encode(
    pcm: &[u8],
    version: u8,
    stream: u64,
    generation: u64,
    sequence: u64,
    time: u64,
    gain: f32,
) -> Vec<u8> {
    let mut result = Vec::with_capacity(HEADER + pcm.len());
    if version == 2 {
        result.extend_from_slice(b"RVCA\x02\0\0\0");
        for value in [stream, generation, sequence, time] {
            result.extend_from_slice(&value.to_be_bytes());
        }
    }
    if (gain - 1.0).abs() < f32::EPSILON {
        result.extend_from_slice(pcm);
    } else {
        for s in pcm.chunks_exact(2) {
            result.extend_from_slice(
                &((i16::from_le_bytes([s[0], s[1]]) as f32 * gain).clamp(-32768.0, 32767.0) as i16)
                    .to_le_bytes(),
            );
        }
    }
    result
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn negotiated_frames_never_mix_and_old_generations_are_rejected() {
        let pcm = vec![1; audio::FRAME * 2];
        let frame = encode(&pcm, 2, 42, 7, 0, 123, 1.0);
        let mut v2 = Negotiation::default();
        v2.reattach(2).unwrap();
        assert_eq!(v2.decode(&frame, 42, 7).unwrap(), pcm);
        assert!(v2.decode(&frame, 42, 7).is_err());
        let next_generation = encode(&pcm, 2, 42, 8, 0, 456, 1.0);
        assert_eq!(v2.decode(&next_generation, 42, 8).unwrap(), pcm);
        assert!(v2.decode(&pcm, 42, 7).is_err());
        let mut v1 = Negotiation::default();
        v1.reattach(1).unwrap();
        assert!(v1.decode(&frame, 42, 7).is_err());
        assert!(v2.decode(&frame, 42, 8).is_err());
        assert!(v2.reattach(3).is_err());
        assert_eq!(encode(&pcm, 1, 0, 0, 0, 0, 1.0), pcm);
    }

    #[test]
    fn reattaching_preserves_sequence_within_a_generation() {
        let pcm = vec![1; audio::FRAME * 2];
        let mut stream = Negotiation::default();
        stream.reattach(2).unwrap();
        let frame = encode(&pcm, 2, 42, 7, 3, 0, 1.0);
        assert_eq!(stream.decode(&frame, 42, 7).unwrap(), pcm);

        stream.reattach(2).unwrap();
        assert_eq!(
            stream.decode(&frame, 42, 7).unwrap_err(),
            "stale_audio_frame"
        );
        stream.reattach(1).unwrap();
        assert_eq!(stream.decode(&pcm, 42, 7).unwrap(), pcm);
        stream.reattach(2).unwrap();
        assert_eq!(
            stream.decode(&frame, 42, 7).unwrap_err(),
            "stale_audio_frame"
        );

        let next_generation = encode(&pcm, 2, 42, 8, 0, 0, 1.0);
        assert_eq!(stream.decode(&next_generation, 42, 8).unwrap(), pcm);
    }
}
