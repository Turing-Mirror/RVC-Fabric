import { useErrorNoticeEffect } from "./ErrorNote";
import { useCallback, useEffect, useRef, useState } from "react";
import { invoke } from "../lib/invoke";
import { listen } from "../lib/listen";
import { Btn, HelpMark } from "./ui";
import { Toggle } from "./controls";
import { t } from "../i18n/t";
import { askConfirm } from "trm-ui/fabric";
import { openDownloadModels } from "../lib/downloadModels";

type IsoState = { recorded: boolean; models: boolean };
type RecEvent = { phase: "start" | "level" | "done" | "error"; db?: number; sec?: number; message?: string };

/** 电平条的下限，与麦克风测试一致。 */
const FLOOR_DB = -60;

function barPercent(db: number | undefined): number {
  if (db === undefined || !Number.isFinite(db)) return 0;
  const clamped = Math.max(FLOOR_DB, Math.min(0, db));
  return Math.round(((clamped - FLOOR_DB) / -FLOOR_DB) * 100);
}

/**
 * 仅本人声音：开关和声音样本。
 *
 * 样本用设置里的输入设备录制，最长 8 秒，到时自动停止。模型是附加资源：
 * 缺模型时点开关会提示并跳到「下载模型」的实时变声分类。没有样本时开关不可用，
 * 下方说明原因。排版沿用麦克风测试那一行。
 */
export function VoiceIso({
  checked,
  tip,
  onChange,
}: {
  checked: boolean;
  tip: string;
  onChange: (v: boolean) => void;
}) {
  const [st, setSt] = useState<IsoState | null>(null);
  const [busy, setBusy] = useState(false);
  const [level, setLevel] = useState<number | undefined>(undefined);
  const [sec, setSec] = useState(0);
  const [err, setErr] = useState("");
  useErrorNoticeEffect(err, { key: "voice-iso", feature: "recording" });
  // 录音事件和语音转换页共用一个通道，只在本组件发起录制时处理。
  const mine = useRef(false);

  const refresh = useCallback(async () => {
    try {
      setSt(await invoke<IsoState>("voice_iso_state"));
    } catch {
      setSt(null);
    }
  }, []);

  useEffect(() => {
    void refresh();
    let disposed = false;
    let un: (() => void) | undefined;
    try {
      void listen<RecEvent>("sts-record", (ev) => {
        if (!mine.current) return;
        const p = ev.payload;
        if (typeof p.sec === "number") setSec(p.sec);
        if (p.phase === "level") setLevel(p.db);
      })
        .then((fn) => {
          if (disposed) fn();
          else un = fn;
        })
        .catch(() => undefined);
    } catch {
      /* 浏览器预览没有事件总线 */
    }
    return () => {
      disposed = true;
      un?.();
      if (mine.current) {
        mine.current = false;
        try {
          void invoke("voice_iso_record_stop").catch(() => undefined);
        } catch {
          /* not in Tauri */
        }
      }
    };
  }, [refresh]);

  const start = async () => {
    if (mine.current) return;
    mine.current = true;
    setBusy(true);
    setErr("");
    setSec(0);
    setLevel(undefined);
    try {
      setSt(await invoke<IsoState>("voice_iso_record_start"));
    } catch (e) {
      setErr(String(e));
      void refresh();
    } finally {
      mine.current = false;
      setBusy(false);
      setLevel(undefined);
    }
  };

  const goDownload = () => {
    void openDownloadModels({ filter: "realtime", reason: t("voiceIso.downloadReason") });
  };

  const toggle = async (v: boolean) => {
    if (v && !models) {
      if (await askConfirm(t("voiceIso.downloadAsk"))) goDownload();
      return;
    }
    onChange(v);
  };

  const stop = () => {
    try {
      void invoke("voice_iso_record_stop").catch(() => undefined);
    } catch {
      /* not in Tauri */
    }
  };

  const recorded = !!st?.recorded;
  const models = st?.models ?? true;
  const ready = recorded && models;
  const note = !models
    ? t("voiceIso.modelMissing")
    : busy
      ? t("voiceIso.recording")
      : recorded
        ? t("voiceIso.recorded")
        : t("voiceIso.needSample");

  return (
    <>
      <Toggle
        label={t("voiceIso.label")}
        tip={tip}
        checked={checked && ready}
        disabled={models && !recorded}
        onChange={(v) => void toggle(v)}
      />
      {/* 样本是开关的从属项：缩进到与开关文字对齐。 */}
      <div className="flex items-start gap-3 flex-wrap pl-[56px]">
        <span className="w-[96px] shrink-0 text-[13px] leading-tight flex items-center gap-2 pt-1">
          <span>{t("voiceIso.sample")}</span>
          <HelpMark title={t("voiceIso.sampleTip")} />
        </span>
        <div className="flex-1 min-w-[220px]">
          <div className="flex items-center gap-2.5 flex-wrap">
            <div className="relative h-1.5 w-[140px] shrink-0 overflow-hidden rounded-sm bg-[color-mix(in_srgb,var(--ink)_10%,transparent)]">
              <div
                className="absolute inset-y-0 left-0 rounded-sm bg-[var(--accent)] transition-[width] duration-100"
                style={{ width: `${busy ? barPercent(level) : 0}%` }}
              />
            </div>
            {busy ? (
              <span className="w-[44px] shrink-0 tabular-nums text-[12.5px] text-[var(--meta)]">
                {t("voiceIso.seconds", { v0: Math.floor(sec) })}
              </span>
            ) : null}
            {busy ? (
              <Btn onClick={stop}>{t("voiceIso.stop")}</Btn>
            ) : !models ? (
              <Btn onClick={goDownload}>{t("voiceIso.download")}</Btn>
            ) : (
              <Btn onClick={() => void start()}>
                {recorded ? t("voiceIso.rerecord") : t("voiceIso.record")}
              </Btn>
            )}
          </div>
          {note ? (
            <p className="m-0 mt-1.5 text-[12.5px] leading-relaxed text-[var(--meta)]">{note}</p>
          ) : null}
        </div>
      </div>
    </>
  );
}
