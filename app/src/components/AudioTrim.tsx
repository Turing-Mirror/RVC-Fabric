import { useErrorNoticeEffect } from "./ErrorNote";
import { useEffect, useRef, useState } from "react";
import { convertFileSrc } from "@tauri-apps/api/core";
import { invokeFor } from "../lib/invoke";
import { errorWithTitle } from "../lib/diagnostics";
import { Btn } from "./ui";
import { useI18n } from "../i18n";
import { SegmentControl } from "./SegmentControl";
import { useAudioWaveform } from "../lib/useAudioWaveform";
import { releaseAudio } from "../lib/releaseAudio";
import { WaveformRange } from "./WaveformRange";

type AudioTrimProps = {
  input: string;
  disabled: boolean;
  onApply: (path: string) => void;
};

export function canTrimAudio(input: string): boolean {
  return /\.(wav|mp3|flac|m4a|ogg|aac|opus)$/i.test(input);
}

export function AudioTrimButton({
  disabled,
  open,
  onClick,
}: {
  disabled: boolean;
  open: boolean;
  onClick: () => void;
}) {
  const { t } = useI18n();
  return <Btn disabled={disabled} on={open} onClick={onClick}>{t("neptune.trim")}</Btn>;
}

type EditMode = "keep" | "remove";

type AudioTrimEditorProps = AudioTrimProps & {
  onBusyChange?: (busy: boolean) => void;
};

export function AudioTrimEditor({ input, disabled, onApply, onBusyChange }: AudioTrimEditorProps) {
  const { t } = useI18n();
  const audio = useRef<HTMLAudioElement>(null);
  const previewing = useRef(false);
  const generation = useRef(0);
  const waveform = useAudioWaveform(input);
  const source = (() => { try { return convertFileSrc(input); } catch { return ""; } })();
  const [metadata, setMetadata] = useState({ input: "", duration: 0 });
  const duration = waveform.duration || (metadata.input === input ? metadata.duration : 0);
  const [start, setStart] = useState(0);
  const [end, setEnd] = useState(0);
  const [mode, setMode] = useState<EditMode>("keep");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useErrorNoticeEffect(error, { key: "audio-trim", feature: "other" });
  const [currentTime, setCurrentTime] = useState(0);
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    const element = audio.current;
    generation.current += 1;
    if (element) {
      if (source) element.src = source;
      else element.removeAttribute("src");
    }
    previewing.current = false;
    setPlaying(false);
    setError("");
    setMetadata({ input, duration: 0 });
    setStart(0);
    setEnd(0);
    setCurrentTime(0);
    setMode("keep");
    return () => {
      generation.current += 1;
      previewing.current = false;
      releaseAudio(element);
    };
  }, [input, source]);

  useEffect(() => {
    if (duration > 0) setEnd((value) => value || duration);
  }, [duration]);

  const valid =
    duration > 0 &&
    Number.isFinite(start) &&
    Number.isFinite(end) &&
    start >= 0 &&
    end > start &&
    end <= duration;
  const removingEverything = valid && start <= 0.01 && end >= duration - 0.01;
  const canApply = valid && (mode === "keep" || !removingEverything);

  const apply = async () => {
    if (!canApply || busy) return;
    setBusy(true);
    onBusyChange?.(true);
    setError("");
    generation.current += 1;
    const request = generation.current;
    previewing.current = false;
    releaseAudio(audio.current);
    setPlaying(false);
    try {
      const output = await invokeFor<string>("other", mode === "keep" ? "audio_trim" : "audio_cut", mode === "keep"
        ? { input, start, end }
        : { input, start, end, duration });
      if (request === generation.current) onApply(output);
    } catch (e) {
      if (request === generation.current) setError(errorWithTitle(e, "neptune.trimFailed", "other"));
    } finally {
      setBusy(false);
      onBusyChange?.(false);
    }
  };

  if (!canTrimAudio(input)) return null;
  return <div className="mt-3 flex flex-col gap-3">
    <audio ref={audio} preload="metadata" className="hidden"
      onLoadedMetadata={(e) => {
        const d = e.currentTarget.duration;
        if (Number.isFinite(d) && d > 0) {
          setMetadata({ input, duration: d });
          setEnd((v) => v || d);
        }
      }}
      onError={() => { previewing.current = false; setPlaying(false); setError(errorWithTitle("", "neptune.previewFailed", "other")); }}
      onEnded={() => { previewing.current = false; setPlaying(false); }}
      onPlay={() => setPlaying(true)}
      onPause={() => setPlaying(false)}
      onTimeUpdate={(e) => {
        const now = e.currentTarget.currentTime;
        setCurrentTime(now);
        if (previewing.current && end > 0 && now >= end) {
          e.currentTarget.pause();
          previewing.current = false;
        }
      }} />
    <div className="flex flex-wrap items-center gap-3">
      <span className="text-[12.5px]">{t("neptune.editMode")}</span>
      <SegmentControl<EditMode>
        value={mode}
        onChange={setMode}
        options={[
          { id: "keep", label: t("neptune.keepSelection") },
          { id: "remove", label: t("neptune.removeSelection") },
        ]}
      />
    </div>
    <WaveformRange duration={duration} peaks={waveform.peaks} start={start} end={end}
      currentTime={currentTime} playing={playing} disabled={disabled || busy}
      label={t("neptune.waveform")} onRangeChange={(nextStart, nextEnd) => { setStart(nextStart); setEnd(nextEnd); }} />
    {waveform.loading ? <p className="m-0 text-[12.5px] text-[var(--help)]">{t("neptune.waveformLoading")}</p> : null}
    {waveform.error ? <p className="m-0 text-[12.5px] text-[var(--help)]">{t("neptune.waveformFailed")}</p> : null}
    {!waveform.loading && !waveform.error ? <p className="m-0 text-[12.5px] text-[var(--help)]">{t("neptune.waveformHint")}</p> : null}
    <div className="flex flex-wrap items-center gap-3">
      {/* design-allow: py-1+border(--surface) 与 compact 高度差 4px 且 .trm-input 覆盖背景为透明。 */}
      <label>{t("neptune.trimStart")} <input type="number" min={0} max={end} step="0.01"
        className="w-24 rounded-md border border-[var(--hairline)] bg-[var(--surface)] px-2 py-1" disabled={busy || disabled} value={Number.isFinite(start) ? start.toFixed(2) : ""} onChange={(e) => setStart(Number(e.target.value))} /></label>
      {/* design-allow: py-1+border(--surface) 与 compact 高度差 4px 且 .trm-input 覆盖背景为透明。 */}
      <label>{t("neptune.trimEnd")} <input type="number" min={start} max={duration} step="0.01"
        className="w-24 rounded-md border border-[var(--hairline)] bg-[var(--surface)] px-2 py-1" disabled={busy || disabled} value={Number.isFinite(end) ? end.toFixed(2) : ""} onChange={(e) => setEnd(Number(e.target.value))} /></label>
    </div>
    <div className="flex gap-2">
      <Btn disabled={!valid || busy || disabled} onClick={() => {
        if (audio.current) {
          const request = ++generation.current;
          setError("");
          previewing.current = true;
          if (!audio.current.hasAttribute("src")) audio.current.src = source;
          audio.current.currentTime = start;
          setCurrentTime(start);
          void audio.current.play().catch((error) => {
            if (request !== generation.current) return;
            previewing.current = false;
            setPlaying(false);
            setError(errorWithTitle(error, "neptune.previewFailed", "other"));
          });
        }
      }}>{t("neptune.previewSelection")}</Btn>
      <Btn busy={busy} disabled={!canApply || disabled} onClick={() => void apply()}>{t(busy ? "neptune.trimming" : "neptune.applyTrim")}</Btn>
    </div>
    {removingEverything && mode === "remove" ? <p role="alert" className="m-0 text-[12.5px] text-[var(--danger-text)]">{t("neptune.selectionInvalid")}</p> : duration > 0 && !valid ? <p role="alert" className="m-0 text-[12.5px] text-[var(--danger-text)]">{t("neptune.trimInvalid")}</p> : null}
  </div>;
}

/** 保留旧的块状用法；STS 面板把按钮和编辑器拆开放置。 */
export function AudioTrim({ input, disabled, onApply }: AudioTrimProps) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!canTrimAudio(input)) return null;
  return <div className="py-2">
    <AudioTrimButton disabled={disabled || busy} open={open} onClick={() => setOpen(!open)} />
    {open ? <AudioTrimEditor input={input} disabled={disabled} onApply={onApply} onBusyChange={setBusy} /> : null}
  </div>;
}
