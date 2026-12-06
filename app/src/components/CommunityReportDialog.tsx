import { useRef, useState, type FormEvent } from "react";
import { useI18n as useUiI18n, Field, Modal, Select, TextArea, TextInput, useLatest, useNotify } from "trm-ui";
import { useI18n } from "../i18n";
import { publication, validUrl } from "../lib/communityPublication";
import { useCommunityError } from "./review/useReviewPage";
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
  const fail = useCommunityError();
  const form = useRef<HTMLFormElement>(null);
  // The form keeps its content while the dialog plays its closing motion.
  const shown = useLatest(kind) ?? "report";
  const [opened, setOpened] = useState(kind);
  const [reason, setReason] = useState<ReportReason>(REPORT_REASONS[0]);
  const [details, setDetails] = useState("");
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [pendingText, setPendingText] = useState("");
  if (kind !== opened) {
    setOpened(kind);
    if (kind) {
      setReason(REPORT_REASONS[0]);
      setDetails("");
      setUrl("");
      setPendingText("");
    }
  }
  const title = t(shown === "claim" ? "community.claim" : "community.report");
  const badUrl = Boolean(url.trim()) && !validUrl(url.trim());
  const ready = shown === "claim" ? validUrl(url.trim()) && Boolean(details.trim()) : true;

  async function send(event: FormEvent) {
    event.preventDefault();
    if (!ready || busy) return;
    setBusy(true);
    setPendingText("");
    try {
      await publication(shown === "claim"
        ? { action: "claim", assetId, upstreamUrl: url.trim(), evidence: details.trim() }
        : { action: "report", assetId, versionId, reason, details: details.trim() });
      tip(t(shown === "claim" ? "community.claimSent" : "community.reportSent"));
      onClose();
    } catch (cause) {
      const code = typeof cause === "object" && cause && "code" in cause ? cause.code : undefined;
      if (code === "conflict") setPendingText(t(shown === "claim" ? "community.claimPending" : "community.reportPending"));
      else fail(cause);
    } finally {
      setBusy(false);
    }
  }

  return <Modal open={Boolean(kind)} onClose={() => { if (!busy) onClose(); }} width={480} label={title}>
    <form className="space-y-4 p-6" ref={form} onSubmit={(event) => void send(event)}>
      <h2 className="m-0 text-xl font-semibold">{title}</h2>
      {shown === "claim" ? <>
        <Field label={t("community.claimUrl")} error={badUrl ? t("community.claimUrlInvalid") : undefined}
          control={<TextInput aria-label={t("community.claimUrl")} value={url} onChange={setUrl} maxLength={2048} disabled={busy} placeholder="https://" />} />
        <Field label={t("community.claimEvidence")} control={<TextArea aria-label={t("community.claimEvidence")} value={details}
          onChange={setDetails} maxLength={20000} rows={5} disabled={busy} />} />
      </> : <>
        <Field label={t("community.reportReason")} control={<Select full value={reason} ariaLabel={t("community.reportReason")}
          onChange={(value) => setReason(value as ReportReason)} disabled={busy}
          options={REPORT_REASONS.map((id) => ({ id, label: t(`community.reason.${id}`) }))} />} />
        <Field label={t("community.reportDetails")} control={<TextArea aria-label={t("community.reportDetails")} value={details}
          onChange={setDetails} maxLength={10000} rows={4} disabled={busy} />} />
      </>}
      {pendingText && <p role="status" className="m-0 text-[12.5px] text-[var(--help)]">{pendingText}</p>}
      <button type="submit" hidden aria-hidden="true" />
      <div className="flex justify-end gap-2">
        <Btn disabled={busy} onClick={onClose}>{uiText("ui.common.cancel")}</Btn>
        <Btn primary busy={busy} disabled={!ready} onClick={() => form.current?.requestSubmit()}>{t("community.send")}</Btn>
      </div>
    </form>
  </Modal>;
}
