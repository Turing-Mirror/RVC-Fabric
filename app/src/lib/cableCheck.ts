/**
 * 判断「对方那一侧」有没有收到变声。
 *
 * 引擎在输出是虚拟声卡时读它录音端的电平（cable_db）。不说话时那里本来就没声，
 * 所以只有在麦克风持续有人声、录音端却一直没有信号时，才判为「暂无输出信号」。
 * 一旦收到过信号，本次变声期间都算正常。
 */
import { useEffect, useRef, useState } from "react";

/** 录音端电平高于它即算收到声音。 */
export const CABLE_HEARD_DB = -60;
/** 麦克风电平高于它即算在说话。 */
export const SPEECH_DB = -45;
/** 说话累计这么久仍没有信号，判为暂无输出。 */
export const SILENT_AFTER_MS = 3000;

export type CableVerdict = "none" | "waiting" | "ok" | "silent";

export type CableState = { verdict: CableVerdict; speechMs: number };

export const CABLE_IDLE: CableState = { verdict: "none", speechMs: 0 };

/** 每次收到一帧状态时推进一次。dt 是距上一帧的毫秒数。 */
export function stepCable(
  prev: CableState,
  sample: { running: boolean; micDb: number | null; cableDb: number | null; dt: number },
): CableState {
  if (!sample.running || sample.cableDb === null) return CABLE_IDLE;
  if (prev.verdict === "ok" || sample.cableDb > CABLE_HEARD_DB) return { verdict: "ok", speechMs: prev.speechMs };
  const speaking = sample.micDb !== null && sample.micDb > SPEECH_DB;
  const speechMs = prev.speechMs + (speaking ? Math.max(0, sample.dt) : 0);
  return { verdict: speechMs >= SILENT_AFTER_MS ? "silent" : "waiting", speechMs };
}

/** 判定按固定间隔推进，不依赖电平数值是否变化。 */
export const CABLE_TICK_MS = 250;

export function useCableCheck(running: boolean, micDb: number | null | undefined, cableDb: number | null | undefined): CableVerdict {
  const [state, setState] = useState<CableState>(CABLE_IDLE);
  const levels = useRef({ micDb: micDb ?? null, cableDb: cableDb ?? null });
  levels.current = { micDb: micDb ?? null, cableDb: cableDb ?? null };
  useEffect(() => {
    if (!running) {
      setState(CABLE_IDLE);
      return;
    }
    let last = Date.now();
    const tick = () => {
      const now = Date.now();
      const dt = now - last;
      last = now;
      setState((prev) => stepCable(prev, { running: true, ...levels.current, dt }));
    };
    tick();
    const id = window.setInterval(tick, CABLE_TICK_MS);
    return () => window.clearInterval(id);
  }, [running]);
  return state.verdict;
}
