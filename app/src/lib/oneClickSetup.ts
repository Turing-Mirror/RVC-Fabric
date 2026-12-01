/**
 * 一键配置声卡：缺虚拟声卡先装，装完等设备出现，再选好输入、输出和监听设备。
 *
 * 设置页和新手引导共用。写配置走 useConfig 的 set，运行中改了冷参数时
 * 「重启后生效」提示照常出现。
 */
import { useState } from "react";
import { t } from "../i18n/t";
import { assessDevices, hasVirtualInject, pickMonitorDevice } from "./deviceSetup";
import { useVbCable } from "./routes";

type Status = Record<string, unknown> | null | undefined;

export type OneClickDeps = {
  cfg: Record<string, unknown>;
  status: Status;
  /** 写一项配置。 */
  set: (key: string, value: unknown, immediate?: boolean) => Promise<void> | void;
  /** 重新枚举设备，返回最新状态。 */
  reload: () => Promise<Status>;
  installCable: () => Promise<boolean>;
  cableInstalled: boolean;
  /** 两次枚举之间的等待，测试里设为 0。 */
  waitMs?: number;
  /** 装完后最多枚举几次。 */
  tries?: number;
};

export type OneClickResult = { ok: boolean; reasons: string[] };

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function hasDevices(st: Status): boolean {
  return Array.isArray(st?.output_devices) && (st?.output_devices as unknown[]).length > 0;
}

export async function runOneClickSetup(deps: OneClickDeps): Promise<OneClickResult> {
  const waitMs = deps.waitMs ?? 2000;
  const tries = deps.tries ?? 5;
  let st = deps.status;
  if (!hasDevices(st)) st = (await deps.reload()) ?? st;
  if (!hasDevices(st)) return { ok: false, reasons: ["s.devAutoNoList"] };

  if (!hasVirtualInject(st)) {
    if (!deps.cableInstalled) {
      const ok = await deps.installCable();
      if (!ok) return { ok: false, reasons: [] };
    }
    for (let i = 0; i < tries && !hasVirtualInject(st); i++) {
      if (i > 0 || deps.cableInstalled) await sleep(waitMs);
      st = (await deps.reload()) ?? st;
    }
    if (!hasVirtualInject(st)) return { ok: false, reasons: ["s.oneClick.notListed"] };
  }

  const advice = assessDevices(deps.cfg, st);
  const patch: Record<string, unknown> = { ...(advice.patch ?? {}) };
  const monitor = pickMonitorDevice({ ...deps.cfg, ...patch }, st);
  if (monitor) patch.monitor_device = monitor;
  const keys = Object.keys(patch);
  // 最后一次立即写盘会带上前面所有待写项，等它落定再报告成功。
  for (const [i, k] of keys.entries()) {
    const last = i === keys.length - 1;
    const write = deps.set(k, patch[k], last);
    if (last) await write;
  }
  return { ok: true, reasons: advice.reasons };
}

/** 按钮用的状态包装。 */
export function useOneClickSetup(opts: {
  cfg: Record<string, unknown>;
  status: Status;
  set: OneClickDeps["set"];
  reload: () => Promise<Status>;
}) {
  const vb = useVbCable();
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const run = async () => {
    if (busy) return;
    setBusy(true);
    setMsg("");
    try {
      const res = await runOneClickSetup({
        ...opts,
        installCable: vb.install,
        cableInstalled: vb.installed,
      });
      const parts = res.reasons.map((k) => t(k));
      setMsg(parts.join(parts.every((x) => /[。！？]$/.test(x)) ? "" : " "));
    } catch (e) {
      setMsg(String(e));
    } finally {
      setBusy(false);
    }
  };
  // 安装过程的提示与报错来自 useVbCable。
  return { run, busy: busy || !!vb.busy, msg, cableMsg: vb.msg };
}
