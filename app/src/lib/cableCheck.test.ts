import { describe, expect, it } from "vitest";
import { CABLE_IDLE, stepCable, type CableState } from "./cableCheck";

function run(frames: { micDb: number | null; cableDb: number | null; dt: number }[], running = true): CableState {
  return frames.reduce((s, f) => stepCable(s, { running, ...f }), CABLE_IDLE);
}

describe("stepCable", () => {
  it("stays hidden when not running or when there is no probe", () => {
    expect(run([{ micDb: -20, cableDb: -20, dt: 500 }], false).verdict).toBe("none");
    expect(run([{ micDb: -20, cableDb: null, dt: 500 }]).verdict).toBe("none");
  });

  it("waits while nobody speaks", () => {
    const s = run(Array.from({ length: 20 }, () => ({ micDb: -70, cableDb: -90, dt: 500 })));
    expect(s.verdict).toBe("waiting");
  });

  it("reports ok once a signal arrives and keeps it through silence", () => {
    const s = run([
      { micDb: -20, cableDb: -30, dt: 500 },
      { micDb: -70, cableDb: -90, dt: 500 },
    ]);
    expect(s.verdict).toBe("ok");
  });

  it("reports silent after three seconds of speech without a signal", () => {
    const frames = Array.from({ length: 6 }, () => ({ micDb: -20, cableDb: -90, dt: 500 }));
    expect(run(frames.slice(0, 5)).verdict).toBe("waiting");
    expect(run(frames).verdict).toBe("silent");
  });

  it("resets after stopping", () => {
    const s = stepCable({ verdict: "ok", speechMs: 0 }, { running: false, micDb: null, cableDb: null, dt: 0 });
    expect(s).toEqual(CABLE_IDLE);
  });
});
