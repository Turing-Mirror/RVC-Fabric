import { useEffect, useState } from "react";
import { Empty, Field, Filters, QueueList, Switch, TextArea, Workbench, WorkbenchDetail, WorkbenchItem, useNotify } from "trm-ui";
import { useI18n } from "../../i18n";
import { publicationError, validUrl } from "../../lib/communityPublication";
import { admin, type Claim, type Paged, type Report } from "../../lib/communityReview";
import { openExternal } from "../../lib/plaza";
import { Btn } from "../ui";
import { t as translate } from "../../i18n/t";
import { REPORT_REASONS } from "../CommunityReportDialog";
import { Pager } from "../Pager";

type Kind = "reports" | "claims";
const STATES: Record<Kind, readonly string[]> = { reports: ["open", "resolved", "dismissed"], claims: ["pending", "approved", "rejected"] };
const PAGE_SIZE = 20;

/** Reasons sent by the apps are codes with labels; other text is shown as written. */
function reasonLabel(reason: string) {
  return (REPORT_REASONS as readonly string[]).includes(reason) ? translate(`community.reason.${reason}`) : reason;
}

/** Reports and author claims: the open ones first, each decided with a written reason. */
export function ReviewModeration({ kind, onOpenModel }: { kind: Kind; onOpenModel: (id: string, title: string) => void }) {
  const { t, locale } = useI18n();
  const { tip } = useNotify();
  const states = STATES[kind];
  const [state, setState] = useState(states[0]);
  const [page, setPage] = useState(1);
  const [data, setData] = useState<Paged<Report | Claim>>();
  const [selected, setSelected] = useState<string | null>(null);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let current = true;
    void admin<Paged<Report | Claim>>("GET", [kind], { query: { state, page, limit: PAGE_SIZE } })
      .then((value) => { if (current) setData(value); })
      .catch((error) => { if (current) tip(publicationError(error, "list")); });
    return () => { current = false; };
  }, [kind, state, page, reload, tip]);

  const items = data?.items ?? [];
  const current = items.find((item) => item.id === selected);
  const date = (value: string) => new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(new Date(value));
  const done = () => { setSelected(null); setReload((n) => n + 1); };

  return <div className="h-[min(720px,calc(100vh-210px))] min-h-[420px]">
    <Workbench selected={selected} order={items.map((item) => item.id)} onBack={() => setSelected(null)}
      empty={<Empty icon="check" title={t("review.choose")} />}
      listHead={<>
        <div className="trm-workbench-heading"><h3>{t(`review.state.${state}`)}</h3></div>
        <div className="trm-workbench-filters">
          <Filters value={state} onChange={(next) => { setState(next); setPage(1); setSelected(null); }}
            options={states.map((id) => ({ id, label: t(`review.state.${id}`) }))} />
        </div>
      </>}
      pager={(data?.totalPages ?? 1) > 1 ? <Pager className="" page={data?.page ?? page} pages={data?.totalPages ?? 1} onChange={setPage} /> : undefined}
      list={<QueueList scope={`${kind}:${state}`} page={page} order={states} className="trm-workbench-rows" items={items} keyOf={(item) => item.id}
        render={(item) => <WorkbenchItem selected={selected === item.id} onClick={() => setSelected(item.id)}
          title={kind === "reports" ? reasonLabel((item as Report).reason) : (item as Claim).upstreamUrl}
          meta={date(item.createdAt)} preview={"assetTitle" in item ? item.assetTitle : item.assetId} />}
        empty={<Empty icon="check" title={t("review.empty")} />} />}
      detail={current ? kind === "reports"
        ? <ReportDetail item={current as Report} onOpenModel={onOpenModel} onDone={done} />
        : <ClaimDetail item={current as Claim} onOpenModel={onOpenModel} onDone={done} /> : null} />
  </div>;
}

function ReportDetail({ item, onOpenModel, onDone }: { item: Report; onOpenModel: (id: string, title: string) => void; onDone: () => void }) {
  const { t } = useI18n();
  const { tip } = useNotify();
  const [resolution, setResolution] = useState("");
  const [withdraw, setWithdraw] = useState(false);
  const [busy, setBusy] = useState(false);
  const open = item.state === "open";

  async function decide(state: "resolved" | "dismissed") {
    setBusy(true);
    try {
      await admin("POST", ["reports", item.id, "review"], { body: { state, resolution: resolution.trim(), withdrawAsset: state === "resolved" && withdraw } });
      tip(t("review.saved"));
      onDone();
    } catch (error) {
      tip(publicationError(error, "list"));
    } finally {
      setBusy(false);
    }
  }

  return <WorkbenchDetail title={item.assetTitle || item.assetId} sub={[t(`review.state.${item.state}`)]}
    actions={<Btn text onClick={() => onOpenModel(item.assetId, item.assetTitle || item.assetId)}>{t("review.openAsset")}</Btn>}
    footMode="inline" foot={open ? <>
      <Btn primary busy={busy} disabled={busy || !resolution.trim()} onClick={() => void decide("resolved")}>{t("review.resolve")}</Btn>
      <Btn busy={busy} disabled={busy || !resolution.trim()} onClick={() => void decide("dismissed")}>{t("review.dismiss")}</Btn>
    </> : undefined}>
    <div className="max-w-[var(--page-w-read)] space-y-4 text-[13px]">
      <p className="m-0 font-medium">{reasonLabel(item.reason)}</p>
      {item.details && <p className="m-0 whitespace-pre-wrap break-words">{item.details}</p>}
      {item.resolution && <p className="m-0 whitespace-pre-wrap break-words text-[var(--help)]">{item.resolution}</p>}
      {open && <>
        <Field label={t("review.reason")} control={<TextArea aria-label={t("review.reason")} value={resolution} onChange={setResolution} rows={3} maxLength={10000} />} />
        <Switch checked={withdraw} onChange={setWithdraw} label={t("review.withdrawAsset")} disabled={busy} />
      </>}
    </div>
  </WorkbenchDetail>;
}

function ClaimDetail({ item, onOpenModel, onDone }: { item: Claim; onOpenModel: (id: string, title: string) => void; onDone: () => void }) {
  const { t } = useI18n();
  const { tip } = useNotify();
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = item.state === "pending";

  async function decide(action: "approve" | "reject") {
    setBusy(true);
    try {
      await admin("POST", ["claims", item.id, "review"], { body: { action, reason: reason.trim() } });
      tip(t("review.saved"));
      onDone();
    } catch (error) {
      tip(publicationError(error, "list"));
    } finally {
      setBusy(false);
    }
  }

  return <WorkbenchDetail title={item.upstreamUrl} sub={[t(`review.state.${item.state}`)]}
    actions={<Btn text onClick={() => onOpenModel(item.assetId, item.assetId)}>{t("review.openAsset")}</Btn>}
    footMode="inline" foot={pending ? <>
      <Btn primary busy={busy} disabled={busy || !reason.trim()} onClick={() => void decide("approve")}>{t("review.approveClaim")}</Btn>
      <Btn danger busy={busy} disabled={busy || !reason.trim()} onClick={() => void decide("reject")}>{t("review.reject")}</Btn>
    </> : undefined}>
    <div className="max-w-[var(--page-w-read)] space-y-4 text-[13px]">
      <dl className="m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5">
        <dt className="text-[var(--meta)]">{t("review.claimant")}</dt><dd className="m-0 break-all">{item.claimantId}</dd>
      </dl>
      {validUrl(item.upstreamUrl) && <Btn text onClick={() => void openExternal(item.upstreamUrl)}>{t("community.claimUrl")}</Btn>}
      <p className="m-0 whitespace-pre-wrap break-words">{item.evidence}</p>
      {item.reason && <p className="m-0 whitespace-pre-wrap break-words text-[var(--help)]">{item.reason}</p>}
      {pending && <Field label={t("review.reason")} control={<TextArea aria-label={t("review.reason")} value={reason} onChange={setReason} rows={3} maxLength={10000} />} />}
    </div>
  </WorkbenchDetail>;
}
