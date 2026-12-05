import { useState } from "react";
import { invoke } from "../lib/invoke";
import { Btn } from "./ui";
import { Field } from "./controls";
import { Switch } from "trm-ui";
import { ErrorDialog, useErrorNotice } from "./ErrorNote";
import { useI18n } from "../i18n";
import { setConfig, type Config } from "../lib/config";
import { pickAutoDevices } from "../lib/deviceSetup";
import { startVc, type EngineStatus } from "../lib/engine";
import { joinClauses } from "../lib/text";

type Device = { name: string; hostapi: string; direction: string };

async function recover(action: string, enabled?: boolean, device?: Device) {
  const result = await invoke<{ config: Config; status: EngineStatus }>("audio_recover", { action, enabled, device });
  if (action !== "restore") {
    const patch = pickAutoDevices(result.config, result.status);
    if (patch) await setConfig(patch);
  }
}

export function AudioRecoveryBanner({ status }: { status?: EngineStatus }) {
  const { t } = useI18n();
  const { report } = useErrorNotice();
  const [dismissed, setDismissed] = useState("");
  const reason = status?.diagnostic?.error_id ?? "";
  const relevant = status?.diagnostic?.actions.some(action => action.id === "open_device_settings");
  const show = status?.state === "error" && Boolean(relevant) && dismissed !== reason;
  const run = async (action: string) => {
    try {
      await recover(action, true);
      await startVc();
      setDismissed(reason);
    } catch (e) {
      report({ key: "audio-recovery", text: String(e), feature: "settings" });
    }
  };
  return (
    <ErrorDialog
      open={show}
      onClose={() => setDismissed(reason)}
      title={t("neptune.deviceIssueTitle")}
      diagnostic={status?.diagnostic}
      feature="realtimevoicechange"
      extraActions={[
        { label: t("neptune.deviceCompatibility"), run: () => run("compatibility") },
        { label: t("neptune.deviceIgnore"), run: () => run("check") },
      ]}
    />
  );
}

export function AudioRecoverySettings({ config }: { config: Config }) {
  const { t } = useI18n();
  const { report } = useErrorNotice();
  const [busy, setBusy] = useState(false);
  const ignored = (Array.isArray(config.ignored_audio_devices) ? config.ignored_audio_devices : []) as Device[];
  const run = async (action: string, enabled?: boolean, device?: Device) => {
    setBusy(true);
    try {
      await recover(action, enabled, device);
    } catch (e) {
      report({ key: "audio-recovery-settings", text: String(e), feature: "settings" });
    } finally {
      setBusy(false);
    }
  };
  return <div className="my-4 rounded-[var(--r)] bg-[var(--group)] px-5 py-4 flex flex-col gap-3">
    <Field label={t("neptune.deviceCompatibility")} tip={t("neptune.compatibilityHint")} inline
      control={<Switch label={t("neptune.deviceCompatibility")} checked={config.audio_compatibility === true} disabled={busy} onChange={(v) => void run("compatibility", v)} />} />
    {ignored.length > 0 && <>
      <span>{t("neptune.ignoredDevices")}</span>
      <Field label={t("neptune.ignoreEnabled")} tip={t("neptune.ignoredHint")} inline
        control={<Switch label={t("neptune.ignoreEnabled")} checked={config.audio_ignore_enabled === true} disabled={busy} onChange={(v) => void run("ignore", v)} />} />
      {ignored.map((device) => <div key={`${device.hostapi}:${device.name}:${device.direction}`} className="flex items-center justify-between gap-3">
        <span className="min-w-0 break-words">{t("s.labelWithDetail", { v0: device.name, v1: joinClauses([device.hostapi, t(device.direction === "input" ? "neptune.input" : "neptune.output")]) })}</span>
        <Btn disabled={busy} onClick={() => void run("restore", undefined, device)}>{t("neptune.deviceRestore")}</Btn>
      </div>)}
    </>}
  </div>;
}
