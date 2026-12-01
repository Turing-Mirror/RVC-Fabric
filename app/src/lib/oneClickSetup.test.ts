import { describe, expect, it, vi } from "vitest";
import { pickMonitorDevice } from "./deviceSetup";
import { runOneClickSetup, type OneClickDeps } from "./oneClickSetup";

const MIC = "麦克风 (Realtek Audio)";
const PHONES = "耳机 (Realtek Audio)";
const CABLE_IN = "CABLE Input (VB-Audio Virtual Cable)";
const CABLE_OUT = "CABLE Output (VB-Audio Virtual Cable)";

const before = { input_devices: [MIC], output_devices: [PHONES], hostapis: ["MME"] };
const after = { input_devices: [MIC, CABLE_OUT], output_devices: [PHONES, CABLE_IN], hostapis: ["MME"] };

function deps(over: Partial<OneClickDeps>): OneClickDeps & { written: Record<string, unknown> } {
  const written: Record<string, unknown> = {};
  return {
    cfg: {},
    status: before,
    set: (k, v) => {
      written[k] = v;
    },
    save: async () => {},
    reload: async () => after,
    installCable: async () => true,
    cableInstalled: false,
    waitMs: 0,
    ...over,
    written,
  };
}

describe("runOneClickSetup", () => {
  it("installs the cable, waits for it, then picks input, output and monitor", async () => {
    const install = vi.fn(async () => true);
    const d = deps({ installCable: install });
    const res = await runOneClickSetup(d);
    expect(install).toHaveBeenCalledOnce();
    expect(res.ok).toBe(true);
    expect(d.written).toMatchObject({
      sg_hostapi: "MME",
      sg_input_device: MIC,
      sg_output_device: CABLE_IN,
      monitor_device: PHONES,
    });
  });

  it("does not install when a virtual cable is already listed", async () => {
    const install = vi.fn(async () => true);
    const d = deps({ status: after, installCable: install, cableInstalled: true });
    const res = await runOneClickSetup(d);
    expect(install).not.toHaveBeenCalled();
    expect(res.ok).toBe(true);
    expect(d.written.sg_output_device).toBe(CABLE_IN);
  });

  it("asks for a restart when the installed cable never appears", async () => {
    const d = deps({ cableInstalled: true, reload: async () => before, tries: 2 });
    const res = await runOneClickSetup(d);
    expect(res).toEqual({ ok: false, reasons: ["s.oneClick.notListed"] });
    expect(d.written).toEqual({});
  });

  it("reports success only after the save settles, and passes save errors on", async () => {
    let finish!: () => void;
    const d = deps({ status: after, cableInstalled: true, save: () => new Promise<void>((r) => (finish = r)) });
    let done = false;
    const run = runOneClickSetup(d).then(() => (done = true));
    await new Promise((r) => setTimeout(r, 0));
    expect(done).toBe(false);
    finish();
    await run;
    expect(done).toBe(true);

    const failing = deps({ status: after, cableInstalled: true, save: () => Promise.reject(new Error("disk")) });
    await expect(runOneClickSetup(failing)).rejects.toThrow("disk");
  });

  it("saves even when nothing needs changing, so an earlier failed write is retried", async () => {
    const save = vi.fn(async () => {});
    const cfg = { sg_hostapi: "MME", sg_input_device: MIC, sg_output_device: CABLE_IN, monitor_device: "" };
    const d = deps({ status: { ...after, output_devices: [CABLE_IN] }, cfg, cableInstalled: true, save });
    const res = await runOneClickSetup(d);
    expect(res.ok).toBe(true);
    expect(save).toHaveBeenCalledOnce();
  });

  it("stops without writing when the install fails", async () => {
    const d = deps({ installCable: async () => false });
    const res = await runOneClickSetup(d);
    expect(res.ok).toBe(false);
    expect(d.written).toEqual({});
  });

  it("keeps a valid user choice", async () => {
    const cfg = { sg_hostapi: "MME", sg_input_device: MIC, sg_output_device: CABLE_IN, monitor_device: PHONES };
    const d = deps({ cfg, status: after, cableInstalled: true });
    const res = await runOneClickSetup(d);
    expect(res.ok).toBe(true);
    expect(d.written).toEqual({});
  });
});

describe("pickMonitorDevice", () => {
  it("replaces an empty or virtual monitor device with headphones", () => {
    expect(pickMonitorDevice({}, after)).toBe(PHONES);
    expect(pickMonitorDevice({ monitor_device: CABLE_IN }, after)).toBe(PHONES);
  });

  it("leaves a valid physical device alone", () => {
    expect(pickMonitorDevice({ monitor_device: PHONES }, after)).toBeUndefined();
  });
});
