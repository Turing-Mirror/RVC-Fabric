/**
 * 音色选择的「引擎侧应用」判定（B2）。
 *
 * 引擎合约（engine-contract.md）：`engine_swap_model` 只在精确 seq+路径
 * committed 后 resolve，失败/超时/旧 worker 一律 reject —— 壳层的
 * resolve/reject 本身就是结果，前端不再拿 status 字段或「能力标志位」
 * 二次猜。`engine_start_vc` 返回的是 status 对象而不是 reject：失败时
 * 可能是 `state:"error"` 的 resolve，必须显式判。
 */
import { getEngineStatus, isDspOnly, startVc, swapModel, type EngineStatus } from "./engine";
import { t } from "../i18n/t";

/** applyVoiceChange 需要的最小引擎面。 */
export interface VoiceApplyEngine {
  /** 用户亲手发起的变声启动还在等结果（预热/boot 的 starting 不算）。 */
  userStartPending(): boolean;
  /** 等在途的用户启动落定并给出那份结果；没有在途启动时立刻给最近一次的。 */
  awaitUserStart(): Promise<EngineStatus>;
  stopDsp(): Promise<EngineStatus>;
}

/**
 * startVc / 用户启动落定的判定：status 对象里 `state` 才是真结果。
 * `state:"error"` 或没回到 running 都算失败 —— status.json 是合并写的，
 * 里面粘着的旧 model_apply/model_active 字段不参与判定。
 */
export function vcApplyError(st: EngineStatus): string | null {
  if (st.state === "error") {
    return String(st.error || st.message || t("msg.vc.start_failed"));
  }
  if (st.state !== "running") {
    return String(st.error || st.message || t("msg.vc.need_model"));
  }
  return null;
}

/**
 * 把「选了音色」落到引擎上。
 *
 * - 引擎已停止 → "idle"：只记选择，不碰音频流。
 * - 用户的启动在途 → 等它落定：失败/没跑起来抛错；起来后补一次 swap
 *   （合约内同目标是 no-op）把最新选择顶进去 —— 启动时 worker 读到的
 *   可能还是旧 inuse，不补一下界面和声音会岔开。
 * - 在跑的纯 DSP worker → 软停释放音频流，确认后再 startVc 挂模型。
 * - 在跑的 RVC worker → swapModel，resolve 即 committed。
 *
 * 任何一步失败都 reject：调用方保持旧显示、报错、释放 pending。
 */
export async function applyVoiceToEngine(
  eng: VoiceApplyEngine,
  signal?: AbortSignal,
): Promise<"idle" | "applied"> {
  // 启动在途时以启动结果为准。连选音色时重新读状态，界面可能还停在上一次的 DSP。
  const pending = eng.userStartPending();
  const st = pending ? await eng.awaitUserStart() : await getEngineStatus();
  if (signal?.aborted || st.state === "idle" || (pending && !st.state)) return "idle";
  if (!pending && st.state === "stopping") return "idle";

  const err = vcApplyError(st);
  if (err) throw new Error(err);
  if (st.worker_alive === false) return "idle";
  if (!isDspOnly(st)) {
    await swapModel();
    return "applied";
  }

  // startVc 先申请音频输出。必须等 DSP 释放旧流。
  const stopped = await eng.stopDsp();
  if (stopped.state !== "idle") {
    throw new Error(stopped.error || t("msg.vc.stop_failed"));
  }
  if (signal?.aborted) return "idle";
  const startError = vcApplyError(await startVc());
  if (startError) throw new Error(startError);
  return "applied";
}
