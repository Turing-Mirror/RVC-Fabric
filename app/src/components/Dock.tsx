import { SegmentControl } from "./SegmentControl";
import { RangeBar, SliderValue } from "./controls";
import { HelpMark } from "./ui";
import { dspTips } from "../lib/dspTips";
import { useI18n } from "../i18n";
import type { StartupStep } from "../lib/engine";

export type OutputMode = "vc" | "bypass";

type Props = {
  voiceName?: string;
  /** 生效中的 DSP 预设名；空 = 没开。 */
  dspName?: string;
  /** 点一下关掉 DSP。 */
  onStopDsp?: () => void;
  voiceIndex?: string;
  profileSummary?: string;
  pitch: number;
  formant: number;
  onPitch: (v: number) => void;
  onFormant: (v: number) => void;
  mode: OutputMode;
  onMode: (m: OutputMode) => void;
  running: boolean;
  onToggleRun: () => void;
  statusTitle?: string;
  statusSub?: string;
  pairedMobile?: string;
  /** 0–99 while the engine is loading or switching; null to hide the bar. */
  progress?: number | null;
  /** True while starting or switching without a numeric percent yet. */
  loading?: boolean;
  /** 开启变声时走到第几步。有它就按步画进度，副标题写「第 k/N 步 · 在做什么」。 */
  step?: StartupStep | null;
  /** 开启变声读盘慢且装在机械硬盘上时，在副标题下多显示一行建议。 */
  slowDisk?: boolean;
  /** Mic level in dBFS from the worker; null when the engine is idle. */
  micDb?: number | null;
  /** Response gate in dBFS. Bar stays muted until the level reaches it. */
  thresholdDb?: number;
  /** 引擎处于错误态时显示「自检」入口 —— 平时不占一个像素。 */
  showSelfCheck?: boolean;
  onSelfCheck?: () => void;
};

/**
 * Persistent bottom dock (voice summary, mode, pitch/formant, start/stop).
 * Wired to Runtime worker via Tauri when available.
 */
export function Dock({
  // No invented defaults for voice — empty means not selected.
  voiceName,
  dspName,
  onStopDsp,
  voiceIndex = "",
  profileSummary,
  pitch,
  formant,
  onPitch,
  onFormant,
  mode,
  onMode,
  running,
  onToggleRun,
  statusTitle,
  statusSub,
  pairedMobile,
  progress = null,
  loading = false,
  step = null,
  slowDisk = false,
  micDb = null,
  thresholdDb = -60,
  showSelfCheck = false,
  onSelfCheck,
}: Props) {
  const { t } = useI18n();
  const name = voiceName?.trim()
    ? voiceName
    : dspName?.trim()
      ? dspName
      : t("dock.noVoice");
  // 空串也要落到占位文案。App 那边已经不在 useState 的初值里塞 t(…) 了 ——
  // 初值只在首帧求值一次，那时语言包还没加载完，那句占位会永远停在
  // DEFAULT_LOCALE。现在它初始就是空串，占位由这里在渲染时取，语言换了就跟着换。
  const profile = profileSummary?.trim() || "";
  const title = statusTitle ?? t("dock.engineReady");
  // 开启变声的途中按步写：第几步、在做什么；其余时候照旧
  const sub = step ? t("dock.stepOf", { n: step.index + 1, total: step.count, label: t(step.labelKey) }) : statusSub ?? t("dock.engineIdle");
  // 目录序号（3/142）：换音色时是找「下一个是哪个」的定位信息，保留。

  // Same mapping as the Tk shell's _draw_mic_meter: -60..0 dBFS over the bar.
  const frac = (db: number) =>
    (Math.max(-60, Math.min(0, db)) + 60) / 60;
  const levelPct = micDb === null ? 0 : Math.round(frac(micDb) * 100);
  const gatePct = Math.round(frac(thresholdDb) * 100);
  // Below the gate the input is treated as silence and not converted — show
  // that by keeping the bar muted until it crosses the marker.
  const over = micDb !== null && micDb >= thresholdDb;

  return (
    <footer className="flex-none relative px-[30px] py-4 flex items-center gap-[30px] flex-wrap max-[1020px]:px-[22px] max-[1020px]:gap-[22px] max-[720px]:px-4 max-[720px]:gap-4">
      {/* Hairline: inset ends, not full-width border-top */}
      <div
        aria-hidden
        className="absolute top-0 left-[30px] right-[30px] h-px bg-[var(--hairline)] max-[1020px]:left-[22px] max-[1020px]:right-[22px] max-[720px]:left-4 max-[720px]:right-4"
      />

      <div className="min-w-[190px] max-w-[240px] max-[720px]:min-w-0 max-[720px]:max-w-none max-[720px]:flex-1 max-[720px]:basis-full">
        <div className="text-[15px] font-semibold">
          {t("dock.current", { name })}
        </div>
        {dspName ? (
          <div className="mt-1 flex items-center gap-1.5 font-mono text-[11.5px] text-[var(--meta)]">
            <HelpMark title={dspTips().stack} />
            <button
              type="button"
              onClick={onStopDsp}
              title={t("dock.dspStopHint")}
              className="truncate max-w-[92px] underline decoration-dotted underline-offset-2 hover:text-[var(--ink)]"
            >
              {voiceName?.trim() ? dspName : t("dock.dspStop")}
            </button>
          </div>
        ) : null}
        {voiceIndex ? (
          <div className="text-xs text-[var(--meta)] mt-0.5">
            {voiceIndex}
          </div>
        ) : null}
        {profile ? (
          <div
            className="text-[11.5px] text-[var(--meta)] mt-0.5 overflow-hidden text-ellipsis whitespace-nowrap"
            title={profile}
          >
            {profile}
          </div>
        ) : null}
      </div>

      <div className="flex flex-col gap-3">
        <SegmentControl
          options={[
            {
              id: "vc" as const,
              label: t("dock.modeVc"),
            },
            {
              id: "bypass" as const,
              label: t("dock.modeBypass"),
              title: t("dock.modeBypassTip"),
            },
          ]}
          value={mode}
          onChange={onMode}
          className="!ml-0"
        />
        <div className="flex items-center gap-2.5">
          <span className="text-[11.5px] text-[var(--meta)]">{t("dock.mic")}</span>
          <div
            className="relative w-[152px] h-1.5 rounded-sm overflow-hidden bg-[color-mix(in_srgb,var(--ink)_10%,transparent)]"
            title={t("dock.micLevelTip")}
          >
            <div
              className={
                "absolute inset-y-0 left-0 rounded-sm transition-[width,background-color] duration-100 linear " +
                (over
                  ? "bg-[var(--accent)]"
                  : "bg-[color-mix(in_srgb,var(--ink)_28%,transparent)]")
              }
              style={{ width: `${levelPct}%` }}
            />
            <div
              className="absolute top-0 bottom-0 w-px bg-[var(--notify)]"
              style={{ left: `${gatePct}%` }}
            />
          </div>
        </div>
      </div>

      <div className="flex gap-[30px] flex-[1_1_250px] min-w-[210px] max-[860px]:flex-[1_1_100%] max-[860px]:order-3">
        <SliderTile
          label={t("dock.pitch")}
          display={pitch >= 0 ? `+${pitch}` : `${pitch}`}
          min={-24}
          max={24}
          step={1}
          value={pitch}
          defaultValue={0}
          onChange={onPitch}
        />
        <SliderTile
          label={t("dock.formant")}
          display={formant >= 0 ? `+${formant.toFixed(2)}` : formant.toFixed(2)}
          min={-2}
          max={2}
          step={0.05}
          value={formant}
          defaultValue={0}
          onChange={onFormant}
        />
      </div>

      <div className="ml-auto flex items-center gap-[18px] max-[860px]:order-4">
        <div className="text-right min-w-[148px]">
          <div className="text-[13px] font-semibold text-[var(--ink-muted)]">
            {title}
          </div>
          {pairedMobile && <div className="text-[11.5px] text-[var(--meta)] mt-0.5">{pairedMobile}</div>}
          {/* 报错整句会走这里（「引擎进程被系统终止，退出码 …」之类），不截住
              就会把底栏撑成三行，把音高共鸣两条挤扁。跟上面音色简介同一套
              处理：一行、省略号、完整内容挂 title。 */}
          {/* 与上一行相同时（如「引擎就绪」）不再重复显示。 */}
          {sub && sub !== title ? (
            <div
              className="text-[11.5px] text-[var(--meta)] mt-0.5 max-w-[280px] ml-auto overflow-hidden text-ellipsis whitespace-nowrap"
              title={sub}
            >
              {sub}
            </div>
          ) : null}
          {slowDisk ? (
            <div className="text-[11.5px] text-[var(--meta)] mt-0.5 max-w-[280px] ml-auto">
              {t("dock.slowDisk")}
            </div>
          ) : null}
          {/* 出错的那一刻是用户最愿意看点子的时刻。「自检」入口只在这里长
              出来 —— 平时不占底栏任何宽度（见 LinkCheckDialog）。 */}
          {showSelfCheck && onSelfCheck ? (
            <button
              type="button"
              onClick={onSelfCheck}
              className="ml-auto mt-0.5 border-0 bg-transparent p-0 text-[11.5px] text-[var(--accent-text)] underline underline-offset-2 cursor-pointer"
            >
              {t("dock.selfCheck")}
            </button>
          ) : null}
          {step ? (
            <div className="ml-auto mt-1.5 w-[132px]" role="progressbar" aria-valuemin={1} aria-valuemax={step.count} aria-valuenow={step.index + 1} aria-valuetext={t(step.labelKey)}>
              {/* design-allow: 132px 分步进度条段间窄缝。 */}
              <div className="flex gap-[3px]">
                {Array.from({ length: step.count }, (_, i) => (
                  <span key={i} className="relative flex-1 h-1 rounded-sm overflow-hidden bg-[color-mix(in_srgb,var(--ink)_10%,transparent)]">
                    {i < step.index ? <span className="absolute inset-0 bg-[var(--accent)]" /> : i === step.index ? <span className="absolute inset-y-0 left-0 w-full bg-[var(--accent)] dock-step-now" /> : null}
                  </span>
                ))}
              </div>
            </div>
          ) : progress != null ? (
            <div
              className="ml-auto mt-1.5 h-1 w-[132px] overflow-hidden rounded-sm bg-[color-mix(in_srgb,var(--ink)_10%,transparent)]"
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={Math.round(progress)}
            >
              <div
                className="h-full bg-[var(--accent)] transition-[width] duration-200 ease-out"
                style={{ width: `${Math.max(4, Math.min(100, progress))}%` }}
              />
            </div>
          ) : loading ? (
            <div className="relative ml-auto mt-1.5 h-1 w-[132px] overflow-hidden rounded-sm bg-[color-mix(in_srgb,var(--ink)_10%,transparent)]">
              <div className="absolute inset-y-0 w-1/3 bg-[var(--accent)] dock-bar-indeterminate" />
            </div>
          ) : null}
        </div>
        <button
          type="button"
          onClick={onToggleRun}
          className={[
            "border-0 rounded-[var(--rs)] px-7 py-3 cursor-pointer whitespace-nowrap",
            "text-sm font-semibold bg-[var(--accent-fill)] text-[var(--accent-ink)]",
            // 不加彩色光晕。悬停只是稍微压暗一点 —— 按钮周围散出一圈强调色的
            // 光是纯装饰，跟状态没有任何关系。
            "transition-[transform,filter] duration-200 ease-[var(--spring)]",
            "hover:brightness-95",
            "active:scale-[0.965]",
            "focus-visible:outline-2 focus-visible:outline-[var(--accent)] focus-visible:outline-offset-2",
          ].join(" ")}
        >
          {running ? t("dock.stop") : t("dock.start")}
        </button>
      </div>
    </footer>
  );
}

function SliderTile({
  label,
  display,
  min,
  max,
  step,
  value,
  onChange,
  defaultValue,
}: {
  label: string;
  display: string;
  min: number;
  max: number;
  step: number;
  value: number;
  onChange: (v: number) => void;
  /** 中性/初始值位置（音高 0、共鸣 0）。 */
  defaultValue?: number;
}) {
  return (
    // 上限从 210 放到 300：音高一整条是 −24~+24 共 49 格，210px 下一格 4px，
    // 拖过去基本靠猜。宽窗口下这一档能吃到 300px，一格 6px，好瞄不少。
    // 还是留个上限 —— 底栏右边还有状态和「开启变声」，条子无限长会把它们挤走。
    <div className="flex-1 min-w-[100px] max-w-[300px]">
      <div className="flex justify-between items-baseline mb-2">
        <span className="text-xs text-[var(--meta)]">{label}</span>
        <SliderValue value={value} min={min} max={max} step={step} onChange={onChange}
          format={() => display} ariaLabel={label} className="text-[15px] font-semibold tabular-nums" />
      </div>
      <RangeBar
        value={value}
        min={min}
        max={max}
        step={step}
        onChange={onChange}
        defaultValue={defaultValue}
        ariaLabel={label}
      />
    </div>
  );
}
