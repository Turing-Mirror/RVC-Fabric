import { errorSummary, type Diagnostic } from "./diagnostics";
import { invoke } from "./invoke";
import {  tStatic as t, tStatic  } from "../i18n";
import { joinClauses, listText } from "./text";

/** Mirrors User_Data/runtime_control/status.json + shell extras. */
export type EngineStatus = {
  diagnostic?: Diagnostic;
  state?: string;
  error?: string;
  message?: string;
  message_code?: string;
  /** 0–100. <100 means a load/swap is in flight; 100 or missing means idle. */
  progress?: number | null;
  /** Live delay in ms (device + capture block + wait-to-start + infer). */
  delay_ms?: number;
  /** Same live reading as delay_ms (kept so older shells still find it). */
  real_delay_ms?: number;
  infer_ms?: number;
  /** 累计输出欠载次数。撕裂判据看它的增速，不看绝对值。 */
  underrun?: number;
  samplerate?: number;
  pid?: number;
  worker_alive?: boolean;
  /** False while the shared engine resources are not downloaded. */
  engine_core_ready?: boolean;
  product_root?: string;
  hostapis?: string[];
  input_devices?: string[];
  output_devices?: string[];
  sg_hostapi?: string;
  sg_input_device?: string;
  sg_output_device?: string;
  last_input_db?: number;
  /** 虚拟声卡录音端（对方收声那一头）的峰值电平，dBFS；输出不是虚拟声卡时为 null。 */
  cable_db?: number | null;
  meter_level?: number;
  threshold_meter?: number;
  threhold?: number;
  /**
   * 引擎实际在算的后端：cuda | directml | mps | xpu | cpu。
   *
   * 后端是自动降级的，装了 N 卡包也可能落到 DirectML 或 CPU。不摆出来的话，
   * 用户只会看到「显存不足」之类的现象，没法把它和显卡设置联系起来。
   */
  compute_backend?: string;
  /** 后端选中的那块设备的名字。 */
  compute_device?: string;
  /** "fx" = 纯 DSP，不上 RVC。 */
  function?: string;
  dsp_only?: boolean;
  worker_kind?: string;
  /**
   * 最近一次被接受的目标音色（配置意图）。引擎合约新增字段：旧 worker
   * 会缺席 —— 缺席意味着「换模型结果无法回执」，不代表没有目标。
   */
  model_selected?: { pth_path?: string; index_path?: string } | null;
  /**
   * 音频线程当前真正在用的模型；null = 没有在用的模型。
   * 「使用中」徽标只认它，不认持久化的选择意图。
   */
  model_active?: { pth_path?: string; index_path?: string } | null;
  /**
   * 最近一次换模型请求的结果，按 seq 与路径双重关联。
   * phase: "loading" | "committed" | "failed"；只有 committed 算应用成功。
   */
  model_apply?: {
    seq?: number;
    pth_path?: string;
    index_path?: string;
    phase?: string;
    error_code?: string;
    error?: string;
    ts?: number;
  } | null;
  [key: string]: unknown;
};

/** 每次心跳都写 worker_kind。旧版合并写状态时可能残留上一次的 fx 或 dsp_only。 */
export function isDspOnly(st: EngineStatus): boolean {
  if (st.worker_kind === "rvc" || st.worker_kind === "dsp") {
    return st.worker_kind === "dsp";
  }
  return st.dsp_only === true || st.function === "fx";
}

export type ProvisionStatus = {
  runtime_ready?: boolean;
  need_provision?: boolean;
  runtime_migration_required?: boolean;
  runtime_python?: string | null;
  worker_script_ok?: boolean;
  product_root?: string;
  gpus?: string[];
  /** C-05 安装前能力说明：检测到的 CPU 型号与内存（GB，0 = 未知）。 */
  cpu_name?: string;
  memory_gb?: number;
  /**
   * 只含 N 卡，「主显卡」下拉用它，下标就是 CUDA 序号。
   *
   * 来源是 `nvidia-smi`，不是系统的显示适配器枚举 —— 后者会把已禁用的卡、残留的
   * 驱动键和虚拟显示器一起数进去，下标跟 CUDA 对不上。
   */
  nvidia_gpus?: string[];
  recommended_variant?: string;
  recommend_reason?: string;
  recommended_label?: string;
  recommended_size_bytes?: number;
  recommended_size_label?: string;
  installed_variant?: string | null;
  installed_version?: string | null;
  latest_runtime_version?: string | null;
  worker_alive?: boolean;
  download_supported?: boolean;
  busy?: boolean;
  /** Per-variant size so the start button tracks the user's selection. */
  variants?: {
    id: string;
    label: string;
    size_bytes?: number;
    size_label?: string;
    installed?: boolean;
    active?: boolean;
    installed_version?: string | null;
    latest_version?: string | null;
    update_available?: boolean;
  }[];
  message?: string;
};

/** Translate the stable runtime id at the UI boundary. */
export function runtimeVariantLabel(id?: string): string {
  switch (id) {
    case "nvidia":
      return t("s.4c65a5e25e");
    case "nvidia50":
      return t("s.e7a64d4aaf");
    case "amd":
      return t("s.variantAmd");
    default:
      return "";
  }
}

/** Build the recommendation from stable status data, never from stale shell text. */
export function runtimeRecommendation(status?: Pick<
  ProvisionStatus,
  "recommended_variant" | "gpus"
>): string {
  const gpu = listText(status?.gpus?.filter(Boolean) ?? []) || t("s.90b74980e4");
  switch (status?.recommended_variant) {
    case "nvidia50":
      return t("s.8289d5d0bc", { v0: gpu });
    case "nvidia":
      return t("s.3967a4b124", { v0: gpu });
    case "amd":
      return t("s.c0b4d5c2f4", { v0: gpu });
    default:
      return t("s.1e1016e5c8");
  }
}

/**
 * C-05 安装前能力说明：检测到的硬件 + 所选包的已知限制。
 * 只写有依据的结论：检测不到的东西标「未知」，实时性能一律标「待实测」，
 * 不按型号承诺流畅度。
 */
export function capabilityLines(
  info: Pick<ProvisionStatus, "cpu_name" | "memory_gb" | "gpus" | "nvidia_gpus">,
  variant: string,
): string[] {
  const parts = [
    info.cpu_name?.trim() || t("s.capUnknownCpu"),
    info.memory_gb && info.memory_gb > 0
      ? t("s.capMemGb", { v0: String(info.memory_gb) })
      : t("s.capUnknownMem"),
    listText(info.gpus?.filter(Boolean) ?? []) || t("s.capNoGpu"),
  ];
  const lines = [t("s.capDetected", { v0: joinClauses(parts) })];
  const wantsNvidia = variant.startsWith("nvidia");
  const wantsDml = variant === "amd";
  const noGpu = !(info.gpus?.filter(Boolean).length);
  if (wantsNvidia && !(info.nvidia_gpus?.length)) {
    lines.push(t("s.capNeedNvidia"));
  } else if (wantsDml && noGpu) {
    lines.push(t("s.capNeedGpu"));
  } else if (noGpu) {
    lines.push(t("s.capCpuFallback"));
  }
  lines.push(t("s.capRealtimeNote"));
  return lines;
}

export type ProvisionProgress = {
  phase?: string;
  done?: number;
  total?: number;
  percent?: number;
  /** Instantaneous / short-window bytes per second (when known). */
  speed_bps?: number;
  speed_label?: string;
  message?: string;
};

function isTauri(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

export async function getEngineStatus(): Promise<EngineStatus> {
  if (!isTauri()) {
    return {
      state: "idle",
      message: t("s.265e64c266"),
      worker_alive: false,
      meter_level: 0,
      threshold_meter: 0.25,
    };
  }
  return invoke<EngineStatus>("engine_status");
}

export async function ensureEngine(): Promise<EngineStatus> {
  if (!isTauri()) {
    return getEngineStatus();
  }
  return invoke<EngineStatus>("engine_ensure");
}

export async function startWorker(): Promise<EngineStatus> {
  if (!isTauri()) return getEngineStatus();
  return invoke<EngineStatus>("engine_start_worker");
}

export async function startVc(): Promise<EngineStatus> {
  if (!isTauri()) {
    return {
      state: "error",
      error: tStatic("engine.browserNoVc"),
      worker_alive: false,
    };
  }
  return invoke<EngineStatus>("engine_start_vc");
}

export async function stopVc(force = false): Promise<EngineStatus> {
  if (!isTauri()) return getEngineStatus();
  return invoke<EngineStatus>("engine_stop_vc", { force });
}

export async function forceKillEngine(): Promise<EngineStatus> {
  if (!isTauri()) return getEngineStatus();
  return invoke<EngineStatus>("engine_force_kill");
}

export async function activateDsp(id: string): Promise<void> {
  if (!isTauri()) return;
  await invoke("dsp_activate", { id });
}

export async function deactivateDsp(): Promise<void> {
  if (!isTauri()) return;
  await invoke("dsp_deactivate");
}

export async function setHot(params: {
  pitch?: number;
  formant?: number;
  /** "fx" = 无模型 DSP 变声，整条 RVC 都不走。 */
  function?: "vc" | "bypass" | "im" | "fx";
  threhold?: number;
  index_rate?: number;
  rms_mix_rate?: number;
  /** 音高纠错。变声进行中也能开关，用户可以当场对比。 */
  f0_repair?: boolean;
  /** 无模型 DSP 变声。三个都是热键，换预设不重开流。 */
  dsp_enabled?: boolean;
  dsp_preset?: string;
  dsp_params?: Record<string, Record<string, number>>;
}): Promise<number> {
  if (!isTauri()) return 0;
  return invoke<number>("engine_set_hot", params);
}

/**
 * 变声中换音色，不重开流。
 *
 * 不传路径：要换成哪个，`voices_select` 刚写进配置里了，shell 自己读得到。
 * 引擎在两块音频之间把 RVC 实例换掉，设备、缓冲区、延迟设置一样不动。
 *
 * worker 没在跑时后端会报错 —— 那不是故障，是「没什么可热更新的」，
 * 调用方按无害处理。
 */
export async function swapModel(): Promise<number> {
  if (!isTauri()) return 0;
  return invoke<number>("engine_swap_model");
}

export async function listDevices(): Promise<EngineStatus> {
  if (!isTauri()) return getEngineStatus();
  return invoke<EngineStatus>("engine_list_devices");
}

export async function getProvisionStatus(): Promise<ProvisionStatus> {
  if (!isTauri()) {
    return {
      runtime_ready: false,
      need_provision: true,
      message: tStatic("engine.browserNoRuntime"),
      download_supported: false,
    };
  }
  return invoke<ProvisionStatus>("provision_status");
}

export async function startProvision(
  variant: string,
  force = false,
): Promise<{ ok?: boolean; message?: string; variant?: string }> {
  if (!isTauri()) {
    return { ok: false, message: tStatic("engine.browserNoDownload") };
  }
  return invoke("provision_start", { variant, force });
}

export async function cancelProvision(): Promise<void> {
  if (!isTauri()) return;
  await invoke("provision_cancel");
}

const LOAD_CODES = new Set([
  "engine.starting",
  "engine.importing",
  "vc.loading_model",
  "vc.loading_index",
  "vc.loading_hubert",
  "vc.loading_net",
  "vc.warmup",
  "vc.opening_stream",
  "vc.swapping",
]);

/**
 * 开启变声的几步，给底栏按步显示。每一步列出引擎在这一步里会报的阶段码；
 * 首次开启要把推理库与模型读进显存，约二三十秒，按步写出来，用户知道它在走、走到哪了。
 * 切换音色（vc.swapping）只是其中一步，不按步显示。
 */
export const STARTUP_STEPS = [
  { labelKey: "dock.stepLaunch", codes: ["engine.launching", "engine.starting", "engine.dsp_starting"] },
  { labelKey: "dock.stepImport", codes: ["engine.importing"] },
  { labelKey: "dock.stepVoice", codes: ["vc.loading_hubert", "vc.loading_model", "vc.loading_index", "vc.loading_net"] },
  { labelKey: "dock.stepWarmup", codes: ["vc.warmup"] },
  { labelKey: "dock.stepStream", codes: ["vc.opening_stream"] },
] as const;

export type StartupStep = { index: number; count: number; labelKey: string };

/** 此刻在开启变声的第几步。不在启动过程中（或只是切换音色）时返回 null。 */
export function startupStep(st: EngineStatus): StartupStep | null {
  const code = String(st.message_code || "");
  if (!isLoadPhase(st) || code === "vc.swapping" || st.state === "running") return null;
  const index = STARTUP_STEPS.findIndex((s) => (s.codes as readonly string[]).includes(code));
  if (index < 0) return st.state === "starting" ? { index: 0, count: STARTUP_STEPS.length, labelKey: STARTUP_STEPS[0].labelKey } : null;
  return { index, count: STARTUP_STEPS.length, labelKey: STARTUP_STEPS[index].labelKey };
}

const BOOT_CODES = new Set([
  "engine.launching",
  "engine.starting",
  "engine.importing",
]);

export function loadProgress(st: EngineStatus): number | null {
  const p = Number(st.progress);
  if (Number.isFinite(p) && p >= 0 && p < 100) return p;
  return null;
}

export function isLoadPhase(st: EngineStatus): boolean {
  const code = String(st.message_code || "");
  // 开机导入推理库的码会粘在 status.json 里。引擎已经 idle 之后
  // 不能再当成「启动中」，否则底栏一直写着「正在导入推理库」。
  if (BOOT_CODES.has(code)) return st.state === "starting";
  if (LOAD_CODES.has(code)) return true;
  if (st.state === "starting") return true;
  return loadProgress(st) != null;
}

export function statusTitle(st: EngineStatus): string {
  const s = st.state || "idle";
  const code = String(st.message_code || "");
  if (code === "vc.swapping" || (s === "running" && isLoadPhase(st))) {
    return tStatic("dock.switching");
  }
  if (s === "running") return tStatic("dock.converting");
  if (s === "starting" || isLoadPhase(st)) return tStatic("dock.starting");
  if (s === "stopping") return tStatic("dock.stopping");
  if (s === "error") return tStatic("dock.engineError");
  if (st.engine_core_ready === false) return tStatic("dock.engineCoreMissing");
  if (st.worker_alive) return tStatic("dock.engineReady");
  return tStatic("dock.engineDown");
}

export function statusSub(st: EngineStatus): string {
  if (st.diagnostic || st.state === "error") return errorSummary(st.diagnostic ?? st.error, "realtimevoicechange");
  const code = String(st.message_code || "");
  const staleBoot =
    BOOT_CODES.has(code) && st.state !== "starting";
  // 加载/切换时优先展示分阶段说明，不要被延迟读数盖掉。
  if (!staleBoot && isLoadPhase(st) && st.message) {
    return String(st.message).slice(0, 80);
  }
  if (String(st.message_code || "") === "vc.swap_failed" && st.message) {
    return String(st.message).slice(0, 80);
  }
  // 变声跑起来之后，副标题的位置留给延迟读数 —— 标题那行已经写着「变声中」，
  // 再把 message 重复一遍就是浪费。status.json 是合并写的，message 会一直
  // 停在最后一次设置的值上，所以这条必须排在 message 前面，否则延迟永远
  // 显示不出来。
  // Live reading: device + capture block + wait until the last written
  // block starts + recent infer. Silence skips do not pull it down;
  // falling behind (leftover previous block / infer spike) pushes it up.
  const delay = Number(st.real_delay_ms || st.delay_ms || 0);
  const infer = Number(st.infer_ms || 0);
  if (st.state === "running" && (delay > 0 || infer > 0)) {
    return tStatic(isDspOnly(st) ? "dock.delayLineDsp" : "dock.delayLine", {
      delay,
      infer,
    });
  }
  // Prefer shell-localized message (worker message_code resolved in Rust).
  // Fallback to raw message / error / idle labels.
  // Skip duplicate "engine ready" as subtitle — title already says it.
  if (st.message && !staleBoot) {
    const msg = String(st.message).slice(0, 80);
    if (
      st.state !== "running" &&
      st.state !== "error" &&
      st.worker_alive &&
      !st.message_code
    ) {
      return tStatic("dock.engineIdle");
    }
    return msg;
  }
  if (st.state === "error" && st.error) return String(st.error).slice(0, 80);
  if (st.worker_alive) return tStatic("dock.engineIdle");
  return tStatic("dock.waitStart");
}
