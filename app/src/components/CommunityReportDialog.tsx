import { useRef, useState, type FormEvent } from "react";
import { useI18n as useUiI18n, Field, Modal, SegmentControl, TextArea, TextInput, useNotify } from "trm-ui";
import { useI18n } from "../i18n";
import { publication, publicationError, validUrl } from "../lib/communityPublication";
import { Btn } from "./ui";

/** Report reasons are sent as these codes; reviewers see the same labels. */
export const REPORT_REASONS = ["copyright", "content", "broken", "other"] as const;
export type ReportReason = (typeof REPORT_REASONS)[number];
export type ReportKind = "report" | "claim";

/** Report an asset, or claim to be its original author. */
export function CommunityReportDialog({ kind, assetId, versionId, onClose }: {
  kind?: ReportKind;
  assetId: string;
  versionId?: string;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const { t: uiText } = useUiI18n();
  const { tip } = useNotify();
  const form = useRef<HTMLFormElement>(null);
  const [reason, setReason] = useState<ReportReason>(REPORT_REASONS[0]);
  const [details, setDetails] = useState("");
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const title = t(kind === "claim" ? "community.claim" : "community.report");
  const ready = kind === "claim" ? validUrl(url) && Boolean(details.trim()) : true;

  async function send(event: FormEvent) {
    event.preventDefault();
    if (!ready || busy) return;
    setBusy(true);
    setError("");
    try {
      await publication(kind === "claim"
        ? { action: "claim", assetId, upstreamUrl: url.trim(), evidence: details.trim() }
        : { action: "report", assetId, versionId, reason, details: details.trim() });
      tip(t(kind === "claim" ? "community.claimSent" : "community.reportSent"));
      onClose();
    } catch (cause) {
      const code = typeof cause === "object" && cause && "code" in cause ? cause.code : undefined;
      setError(code === "conflict"
        ? t(kind === "claim" ? "community.claimPending" : "community.reportPending")
        : publicationError(cause, "list"));
    } finally {
      setBusy(false);
    }
  }

  return <Modal open={Boolean(kind)} onClose={() => { if (!busy) onClose(); }} width={480} label={title}>
    <form className="space-y-4 p-6" ref={form} onSubmit={(event) => void send(event)}>
      <h2 className="m-0 text-xl font-semibold">{title}</h2>
      {kind === "claim" ? <>
        <Field label={t("community.claimUrl")} control={<TextInput aria-label={t("community.claimUrl")} value={url}
          onChange={setUrl} maxLength={2048} disabled={busy} placeholder="https://" />} />
        <Field label={t("community.claimEvidence")} control={<TextArea aria-label={t("community.claimEvidence")} value={details}
          onChange={setDetails} maxLength={20000} rows={5} disabled={busy} />} />
      </> : <>
        <Field label={t("community.reportReason")} control={<SegmentControl value={reason} onChange={setReason}
          options={REPORT_REASONS.map((id) => ({ id, label: t(`community.reason.${id}`) }))} />} />
        <Field label={t("community.reportDetails")} control={<TextArea aria-label={t("community.reportDetails")} value={details}
          onChange={setDetails} maxLength={10000} rows={4} disabled={busy} />} />
      </>}
      {error && <p role="alert" className="m-0 text-[12.5px] text-[var(--danger-text)]">{error}</p>}
      <button type="submit" hidden aria-hidden="true" />
      <div className="flex justify-end gap-2">
        <Btn disabled={busy} onClick={onClose}>{uiText("ui.common.cancel")}</Btn>
        <Btn primary busy={busy} disabled={!ready} onClick={() => form.current?.requestSubmit()}>{t("community.send")}</Btn>
      </div>
    </form>
  </Modal>;
}
