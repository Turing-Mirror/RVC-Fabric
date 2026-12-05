import { useCallback, useEffect, useState } from "react";
import { invoke } from "../lib/invoke";
import { Field } from "./controls";
import { Switch } from "trm-ui";
import { t } from "../i18n/t";
import { askConfirm } from "trm-ui/fabric";
import { openDownloadModels } from "../lib/downloadModels";
import { useExtraJobs } from "../lib/extraJobs";

type IsoState = { models: boolean };

/**
 * 仅本人声音：单行开关，缺模型时开启会提示前往「下载模型」的实时变声分类。
 */
export function VoiceIso({
  checked,
  tip,
  onChange,
}: {
  checked: boolean;
  tip: string;
  onChange: (v: boolean) => void;
}) {
  const [st, setSt] = useState<IsoState | null>(null);
  const { generation } = useExtraJobs();

  const refresh = useCallback(async () => {
    try {
      setSt(await invoke<IsoState>("voice_iso_state"));
    } catch {
      setSt(null);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh, generation]);

  const models = st?.models ?? true;

  const toggle = async (v: boolean) => {
    if (v && !models) {
      if (await askConfirm(t("voiceIso.downloadAsk"))) {
        void openDownloadModels({ filter: "realtime", reason: t("voiceIso.downloadReason") });
      }
      return;
    }
    onChange(v);
  };

  return (
    <Field
      label={t("voiceIso.label")}
      tip={tip}
      inline
      control={
        <Switch
          label={t("voiceIso.label")}
          checked={checked && models}
          onChange={(v) => void toggle(v)}
        />
      }
    />
  );
}
