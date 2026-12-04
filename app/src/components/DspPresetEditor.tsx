import { useErrorNoticeEffect } from "./ErrorNote";
import { diagnosticOf } from "../lib/diagnostics";
import { useEffect, useMemo, useRef, useState } from "react";
import { invokeFor } from "../lib/invoke";
import { TextInput } from "trm-ui";
import { RangeBar, SliderValue } from "./controls";
import { Btn, HelpMark } from "./ui";
import { dspTips } from "../lib/dspTips";
import { t } from "../i18n/t";
import type { DspPreset } from "./DspPresetGrid";

type Specs = {
  order: string[];
  effects: Record<
    string,
    { params: Record<string, number>; ranges: Record<string, [number, number]> }
  >;
};

/** 效果器 / 参数 → 界面上叫什么。跟 tools/dsp_voice.py 的 EFFECT_SPECS 对齐。 */
const EFFECT_LABEL: Record<string, string> = {
  pitch: "s.dspFxPitch",
  sweep: "s.dspFxSweep",
  pgate: "s.dspFxPgate",
  formant: "s.dspFxFormant",
  whisper: "s.dspFxWhisper",
  robot: "s.dspFxRobot",
  rectify: "s.dspFxRectify",
  ring: "s.dspFxRing",
  tremolo: "s.dspFxTremolo",
  vibrato: "s.dspFxVibrato",
  reverse: "s.dspFxReverse",
  chorus: "s.dspFxChorus",
  bitcrush: "s.dspFxBitcrush",
  drive: "s.dspFxDrive",
  radio: "s.dspFxRadio",
  echo: "s.dspFxEcho",
  revecho: "s.dspFxRevecho",
  reverb: "s.dspFxReverb",
};

const PARAM_LABEL: Record<string, string> = {
  semitones: "s.dspPSemitones",
  lo: "s.dspPLo",
  hi: "s.dspPHi",
  step: "s.dspPStep",
  up: "s.dspPUp",
  down: "s.dspPDown",
  shift: "s.dspPShift",
  amount: "s.dspPAmount",
  freq: "s.dspPFreq",
  mix: "s.dspPMix",
  rate: "s.dspPRate",
  depth: "s.dspPDepth",
  voices: "s.dspPVoices",
  bits: "s.dspPBits",
  downsample: "s.dspPDownsample",
  chunk_ms: "s.dspPChunkMs",
  low: "s.dspPLow",
  high: "s.dspPHigh",
  noise: "s.dspPNoise",
  time_ms: "s.dspPTimeMs",
  feedback: "s.dspPFeedback",
  size_ms: "s.dspPSizeMs",
  size: "s.dspPSize",
};

/** 整数参数用 1 步长，其余按范围给一个够细的步长。 */
function stepFor(lo: number, hi: number, dflt: number): number {
  if (Number.isInteger(dflt) && Number.isInteger(lo) && Number.isInteger(hi)) return 1;
  const span = hi - lo;
  if (span <= 2) return 0.01;
  if (span <= 50) return 0.1;
  return 1;
}

function fmt(v: number, step: number): string {
  if (step >= 1) return String(Math.round(v));
  return v.toFixed(step >= 0.1 ? 1 : 2);
}

const ROW = "flex items-center gap-3 py-1.5";

/**
 * DSP 预设编辑器。
 *
 * 参数范围**不在这里写死** —— 由 configs/dsp_effects.json 提供，那份是从
 * 引擎侧 EFFECT_SPECS 生成的。壳自己抄一份的话，界面上能拉到的值引擎会静默
 * 钳回去，用户看到的和听到的对不上，而且从哪一侧都查不出原因。
 *
 * 排版沿用设置页那套「标签 + 推子 + 数值」的行，不引入新样式。
 */
export function DspPresetEditor({
  preset,
  onApply,
  onSaved,
}: {
  preset: DspPreset;
  /** 参数变了就实时推给引擎（热键，不重开流）。 */
  onApply: (params: DspPreset["params"]) => void;
  /** 存/删完之后让列表重新拉一次。 */
  onSaved: () => void;
}) {
  const [specs, setSpecs] = useState<Specs | null>(null);
  const [params, setParams] = useState<DspPreset["params"]>(preset.params);
  const [saveAs, setSaveAs] = useState("");
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  useErrorNoticeEffect(diagnosticOf(msg) ? msg : "", { key: "dsp-preset-save", feature: "settings" });

  useEffect(() => {
    setParams(preset.params);
    setSaveAs("");
    setMsg("");
  }, [preset.id, preset.params]);

  useEffect(() => {
    void invokeFor<Specs>("settings", "dsp_effects")
      .then(setSpecs)
      .catch(() => setSpecs({ order: [], effects: {} }));
  }, []);

  /** 只画已经加进来的效果器。十一个全铺开等于把人劝退。 */
  const shown = useMemo(() => {
    if (!specs) return [];
    return specs.order.filter((k) => k in params);
  }, [specs, params]);
  const unused = useMemo(() => {
    if (!specs) return [];
    return specs.order.filter((k) => !(k in params));
  }, [specs, params]);

  // 拖一次推子 onChange 会连着触发几十下，每一下 setHot 都要写 app_config、
  // 同步 inuse、再写一次命令文件（还带等待上一条被认领）。跟底栏音高/共鸣
  // 那两根推子一样，压到 80ms 一次。
  const applyTimer = useRef<number | undefined>(undefined);
  useEffect(() => {
    return () => {
      if (applyTimer.current) window.clearTimeout(applyTimer.current);
    };
  }, []);

  const push = (next: DspPreset["params"]) => {
    setParams(next);
    if (applyTimer.current) window.clearTimeout(applyTimer.current);
    applyTimer.current = window.setTimeout(() => onApply(next), 80);
  };

  const setParam = (effect: string, key: string, v: number) => {
    push({ ...params, [effect]: { ...params[effect], [key]: v } });
  };

  const addEffect = (effect: string) => {
    const spec = specs?.effects[effect];
    if (!spec) return;
    push({ ...params, [effect]: { ...spec.params } });
  };

  const removeEffect = (effect: string) => {
    const next = { ...params };
    delete next[effect];
    push(next);
  };

  const save = async () => {
    const id = saveAs.trim().toLowerCase().replace(/[^a-z0-9_]/g, "_").slice(0, 48);
    if (!id) {
      setMsg(t("s.dspSaveNeedName"));
      return;
    }
    setBusy(true);
    try {
      await invokeFor("settings", "dsp_preset_save", { id, name: saveAs.trim(), params });
      setMsg(t("s.dspSaved", { v0: saveAs.trim() }));
      setSaveAs("");
      onSaved();
    } catch (e) {
      setMsg(String(e));
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    setBusy(true);
    try {
      await invokeFor("settings", "dsp_preset_delete", { id: preset.id });
      setMsg("");
      onSaved();
    } catch (e) {
      setMsg(String(e));
    } finally {
      setBusy(false);
    }
  };

  if (!specs) return null;

  return (
    <div className="mt-9">
      <div className="flex items-center gap-3 mb-2">
        <h4 className="m-0 text-[13px] font-semibold flex items-center gap-2">
          {t("s.dspEditTitle", { v0: preset.name })}
          <HelpMark title={dspTips().edit} />
        </h4>
        {preset.source === "user" ? (
          <Btn danger className="ml-auto" disabled={busy} onClick={() => void remove()}>
            {t("s.dspDelete")}
          </Btn>
        ) : null}
      </div>
      <p className="m-0 mb-3 text-[12.5px] text-[var(--ink-muted)] leading-snug">
        {t(preset.source === "user" ? "s.dspEditBlurbUser" : "s.dspEditBlurb")}
      </p>

      {shown.map((effect) => {
        const spec = specs.effects[effect];
        if (!spec) return null;
        return (
          <div key={effect} className="mb-3">
            <div className="flex items-center gap-2 mb-0.5">
              <div className="text-[12.5px] text-[var(--meta)] flex items-center gap-2">
                {EFFECT_LABEL[effect] ? t(EFFECT_LABEL[effect]) : effect}
                {dspTips().fx[effect] ? (
                  <HelpMark title={dspTips().fx[effect]} />
                ) : null}
              </div>
              {/* 最后一个不给删：删空了 DSP 还显示开着，声音却一点没变，
                  用户只会以为整个功能坏了。要不出声就关掉 DSP，那是另一个
                  开关，不该从这里绕过去。 */}
              {shown.length > 1 ? (
                <Btn text className="ml-auto" onClick={() => removeEffect(effect)}>
                  {t("s.dspRemoveEffect")}
                </Btn>
              ) : null}
            </div>
            {Object.keys(spec.params).map((key) => {
              const [lo, hi] = spec.ranges[key] || [0, 1];
              const dflt = spec.params[key];
              const step = stepFor(lo, hi, dflt);
              const v = Number(params[effect]?.[key] ?? dflt);
              const fxLabel = EFFECT_LABEL[effect] ? t(EFFECT_LABEL[effect]) : effect;
              const paramLabel = PARAM_LABEL[key] ? t(PARAM_LABEL[key]) : key;
              const ariaLabel = `${fxLabel} ${paramLabel}`;
              return (
                <div key={key} className={ROW}>
                  <span className="w-[108px] shrink-0 text-[13px] flex items-center gap-2">
                    <span className="truncate">
                      {paramLabel}
                    </span>
                    {dspTips().param[key] ? (
                      <HelpMark title={dspTips().param[key]} />
                    ) : null}
                  </span>
                  <div className="flex-1">
                    <RangeBar
                      value={v}
                      min={lo}
                      max={hi}
                      step={step}
                      defaultValue={dflt}
                      onChange={(nv) => setParam(effect, key, nv)}
                      ariaLabel={ariaLabel}
                    />
                  </div>
                  <SliderValue value={v} min={lo} max={hi} step={step}
                    onChange={(nv) => setParam(effect, key, nv)} format={(value) => fmt(value, step)}
                    ariaLabel={ariaLabel} className="w-[56px] text-right text-[13px] tabular-nums" />
                </div>
              );
            })}
          </div>
        );
      })}

      {unused.length ? (
        <div className="mt-4 mb-2">
          <div className="text-[12.5px] text-[var(--meta)] mb-1.5 flex items-center gap-2">
            {t("s.dspAddEffect")}
            <HelpMark title={dspTips().add} />
          </div>
          <div className="flex flex-wrap gap-2">
            {unused.map((effect) => (
              <Btn key={effect} onClick={() => addEffect(effect)}>
                {EFFECT_LABEL[effect] ? t(EFFECT_LABEL[effect]) : effect}
              </Btn>
            ))}
          </div>
        </div>
      ) : null}

      <div className="flex items-center gap-2 mt-4">
        <TextInput
          look="compact"
          fit
          value={saveAs}
          onChange={setSaveAs}
          placeholder={t("s.dspSaveAsPlaceholder")}
          className="min-w-[180px]"
        />
        <Btn disabled={busy || !saveAs.trim()} onClick={() => void save()}>
          {t("s.dspSaveAs")}
        </Btn>
        {msg && !diagnosticOf(msg) ? (
          <span className="text-[12.5px] text-[var(--meta)] truncate">{msg}</span>
        ) : null}
      </div>
    </div>
  );
}
