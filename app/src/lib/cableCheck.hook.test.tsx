// @vitest-environment happy-dom
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type Mounted } from "../test/dom";
import { useCableCheck } from "./cableCheck";

function Probe(p: { running: boolean; micDb: number | null; cableDb: number | null }) {
  return <i data-v={useCableCheck(p.running, p.micDb, p.cableDb)} />;
}

const mounts: Mounted[] = [];
beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  while (mounts.length) mounts.pop()?.unmount();
  vi.useRealTimers();
});

function verdict(m: Mounted) {
  return m.container.querySelector("i")!.getAttribute("data-v");
}

describe("useCableCheck", () => {
  it("counts steady speech even when the readings do not change", () => {
    const m = mount(<Probe running micDb={-20} cableDb={-90} />);
    mounts.push(m);
    act(() => vi.advanceTimersByTime(4000));
    expect(verdict(m)).toBe("silent");
  });

  it("does not count earlier silence as speech", () => {
    const m = mount(<Probe running micDb={-70} cableDb={-90} />);
    mounts.push(m);
    act(() => vi.advanceTimersByTime(10_000));
    act(() => m.root.render(<Probe running micDb={-20} cableDb={-90} />));
    act(() => vi.advanceTimersByTime(500));
    expect(verdict(m)).toBe("waiting");
  });

  it("resets when stopped", () => {
    const m = mount(<Probe running micDb={-20} cableDb={-20} />);
    mounts.push(m);
    act(() => vi.advanceTimersByTime(500));
    expect(verdict(m)).toBe("ok");
    act(() => m.root.render(<Probe running={false} micDb={-20} cableDb={-20} />));
    expect(verdict(m)).toBe("none");
  });
});
