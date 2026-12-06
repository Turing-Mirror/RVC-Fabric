import { useErrorNoticeEffect } from "./ErrorNote";
import { diagnosticOf, errorSummary } from "../lib/diagnostics";
import { useEffect, useRef, useState } from "react";
import { useI18n as useUiI18n, Modal, SegmentControl, useMenu, useNotify, usePageActive, usePaneOn, type MenuItem } from "trm-ui";
import { useI18n } from "../i18n";
import { PUBLICATION_PAGE_SIZE, publication, publicationError, type CatalogModel, type Draft, type ReviewState, type Submission } from "../lib/communityPublication";
import { submissionsAccount, useSubmissionsCache } from "../lib/submissionsCache";
import type { CommunityAccount } from "./CommunityActions";
import { CatalogTransition } from "./CatalogTransition";
import { Pager } from "./Pager";
import { CommunityModelList, useCommunityModels } from "./CommunityModelList";
import { CommunityPublicationCard, CommunityPublicationCards, publicationGroups } from "./CommunityPublicationCard";
import { useSubmissionCover } from "../hooks/useSubmissionCover";
import { Btn, PageHead, PagePad } from "./ui";

const states = ["overview", "draft", "pending", "rejected", "published", "withdrawn"] as const;
type State = "overview" | "draft" | ReviewState;
const PER_PAGE = PUBLICATION_PAGE_SIZE;

export function CommunitySubmissions({ auth, drafts, recent, onAuthor, onBack, onNew, onBatch, onEdit, onRemove, onRevise, onView, onViewModel, onManage, onOpenPublished }: {
  auth: CommunityAccount;
  drafts: Draft[];
  recent?: Submission;
  onAuthor?: () => void;
  onBack: () => void;
  onNew: () => void;
  onBatch: () => void;
  onEdit: (draft: Draft) => void;
  onRemove: (id: string) => void;
  onRevise: (submission: Submission) => void;
  onView: (submission: Submission) => void;
  onViewModel: (submission: Submission) => void;
  onManage: (item: CatalogModel, action: "listing" | "version") => void;
  onOpenPublished: (item: CatalogModel) => void;
}) {
  const { t, locale } = useI18n();
  const { t: uiText } = useUiI18n();
  const { tip } = useNotify();
  const menu = useMenu();
  const paneActive = usePaneOn();
  const pageActive = usePageActive();
  const active = paneActive && pageActive;
  const account = submissionsAccount(auth.account);
  const [filter, setFilter] = useState<State>(recent ? "pending" : "overview");
  const [page, setPage] = useState(1);
  const [batch, setBatch] = useState<string | undefined>(recent?.batchId);
  const publishedModels = filter === "published" && !batch;
  const ownedModels = useCommunityModels({ account, active: active && publishedModels });
  const [confirm, setConfirm] = useState<{ id: string; kind: "draft" | "withdraw" | "takeDown" }>();
  const [applying, setApplying] = useState(false);
  const { entry: remote, rejected, counts, busy, error, refresh, changed } = useSubmissionsCache({
    account, active, state: filter === "draft" || publishedModels ? undefined : filter, page, batch, recent,
  });
  const lastSubmission = useRef(recent);
  useEffect(() => {
    if (!active || account === null || !recent || recent === lastSubmission.current) return;
    lastSubmission.current = recent;
    setBatch(recent.batchId);
    setFilter("pending");
    setPage(1);
  }, [account, active, recent]);

  const pages = filter === "draft" ? Math.max(1, Math.ceil(drafts.length / PER_PAGE)) : remote?.totalPages ?? 1;
  const current = filter === "draft" ? Math.min(pages, page) : remote?.page ?? page;
  const items = filter === "draft" ? drafts.slice((current - 1) * PER_PAGE, current * PER_PAGE) : remote?.items ?? [];
  const todo = [...(rejected?.items ?? []), ...drafts];
  const labels: Record<State, string> = {
    overview: t("publication.overview"),
    draft: t("publication.drafts"),
    pending: t("publication.pending"),
    rejected: t("publication.rejected"),
    published: t("publication.published"),
    withdrawn: t("publication.withdrawn"),
  };

  function renderCard(item: Draft | Submission) {
    const isDraft = "cover" in item;
    const title = isDraft ? item.title : item.asset.metadata?.nameI18n?.[locale] || item.asset.title;
    const actions: MenuItem[] = [];
    if (isDraft) actions.push({ id: "remove", label: t("publication.removeDraft"), danger: true,
      onSelect: () => setConfirm({ id: item.id, kind: "draft" }) });
    else {
      if (item.batchId && item.batchId !== batch) actions.push({ id: "batch", label: t("publication.batchFilter"),
        onSelect: () => { setBatch(item.batchId); setPage(1); } });
      if (item.state === "pending") actions.push({ id: "withdraw", label: t("publication.withdraw"),
        onSelect: () => setConfirm({ id: item.id, kind: "withdraw" }) });
      if (item.state === "rejected" || item.state === "withdrawn") actions.push({
        id: "revise", label: t("publication.edit"), onSelect: () => onRevise(item),
      });
    }
    return <SubmissionCard key={item.id} item={item} title={title || t("publication.untitled")} actions={<>
      {isDraft ? <Btn text onClick={() => onEdit(item)}>{t("publication.edit")}</Btn> :
        <Btn text onClick={() => item.state === "published" && item.assetId ? onViewModel(item) : onView(item)}>
          {t("s.f7acefd2d4")}
        </Btn>}
      {actions.length > 0 && <Btn text ariaLabel={uiText("ui.common.more")}
        onClick={(event) => menu.open(event.currentTarget, actions)}>⋯</Btn>}
    </>} />;
  }

  async function apply() {
    if (!confirm) return;
    if (confirm.kind === "draft") {
      onRemove(confirm.id);
      setConfirm(undefined);
      return;
    }
    if (account === null) return;
    setApplying(true);
    try {
      if (confirm.kind === "takeDown") {
        await publication({ action: "withdraw_asset", id: confirm.id });
        setConfirm(undefined);
        ownedModels.refresh();
        tip(t("publication.takenDown"));
        return;
      }
      await publication<Submission>({ action: "withdraw", id: confirm.id });
      setConfirm(undefined);
      setFilter("withdrawn");
      setPage(1);
      await changed();
    } catch (error) {
      const msg = publicationError(error, "list");
      tip(diagnosticOf(msg) ? errorSummary(msg, "store") : msg);
    } finally {
      setApplying(false);
    }
  }

  const confirmText = {
    draft: { title: "publication.removeDraft", text: "publication.removeDraftConfirm" },
    withdraw: { title: "publication.withdraw", text: "publication.withdrawConfirm" },
    takeDown: { title: "publication.takeDown", text: "publication.takeDownConfirm" },
  }[confirm?.kind ?? "withdraw"];

  const showError = Boolean(error && account !== null && filter !== "draft" && !publishedModels);
  useErrorNoticeEffect(showError ? error : "", {
    key: "community-submissions",
    feature: "store",
    active,
    extraAction: { label: t("s.38108eaa1d"), run: () => refresh() },
  });

  return (
    <PagePad width="wide">
      <PageHead title={t("community.submissions")} back={onBack} actions={
        <>
          {onAuthor && <Btn onClick={onAuthor}>{t("s.voiceLinkAuthor")}</Btn>}
          {account !== null && filter !== "draft" && <Btn busy={busy || (publishedModels && ownedModels.busy)}
            onClick={() => {
              if (publishedModels) ownedModels.refresh();
              void refresh();
            }}>{t("s.38108eaa1d")}</Btn>}
          {filter === "draft" && <Btn onClick={onBatch}>{t("publication.batch")}</Btn>}
          <Btn primary onClick={onNew}>{t("community.publish")}</Btn>
        </>
      } />
      <SegmentControl className="mb-4 mt-3" value={filter} options={states.map((id) => ({ id, label: labels[id] }))}
        onChange={(next) => { setFilter(next); setPage(1); }} />
      {batch && filter !== "draft" && <Btn onClick={() => { setBatch(undefined); setPage(1); }}>{uiText("ui.common.clear")}</Btn>}
      <CatalogTransition scope={filter} order={states} page={current}>
        {filter !== "draft" && account === null ? (
          <div className="flex items-center gap-3">
            <p className="text-[13px] text-[var(--help)]">{t("publication.signInRequired")}</p>
            <Btn busy={auth.action === "sign_in"} disabled={auth.loading} onClick={() => void auth.run("sign_in")}>{t("community.signIn")}</Btn>
          </div>
        ) : filter === "overview" ? (
          <>
            <div className="mb-4 flex flex-wrap gap-2">
              {states.filter(id => id !== "overview").map(id => (
                <Btn key={id} onClick={() => { setFilter(id); setPage(1); }}>
                  {labels[id]} {id === "draft" ? drafts.length : counts?.[id] ?? "—"}
                </Btn>
              ))}
            </div>
            <h2 className="mb-3 text-[15px] font-medium">{t("publication.todo")}</h2>
            {todo.length ? <CommunityPublicationCards>{todo.map(renderCard)}</CommunityPublicationCards> : (
              <p className="py-6 text-[13px] text-[var(--help)]">
                {busy && !counts ? t("s.f950213ab7") : error && !counts ? null : t("publication.todoEmpty")}
              </p>
            )}
            {(rejected?.totalPages ?? 1) > 1 && <Btn text onClick={() => { setFilter("rejected"); setPage(1); }}>
              {labels.rejected}
            </Btn>}
          </>
        ) : publishedModels ? (
          <CommunityModelList key={account} list={ownedModels} showRetry={false} onManage={onManage} onView={onOpenPublished}
            onWithdraw={(item) => setConfirm({ id: item.id, kind: "takeDown" })} />
        ) : items.length ? (
          <CommunityPublicationCards>
            {items.map(renderCard)}
          </CommunityPublicationCards>
        ) : filter !== "draft" && error ? null : (
          <p className="py-6 text-[13px] text-[var(--help)]">
            {filter === "draft" ? t("publication.noDrafts") : busy ? t("s.f950213ab7") : t("publication.noSubmissions")}
          </p>
        )}
      </CatalogTransition>
      {!publishedModels && pages > 1 && <Pager page={current} pages={pages} onChange={setPage} />}
      {menu.node}
      <Modal open={active && Boolean(confirm)} onClose={() => { if (!applying) setConfirm(undefined); }}
        label={t(confirmText.title)} width={400}>
        <div className="space-y-4 p-6">
          <p className="mt-0 text-[13px]">{t(confirmText.text)}</p>
          <div className="flex justify-end gap-2">
            <Btn disabled={applying} onClick={() => setConfirm(undefined)}>{uiText("ui.common.cancel")}</Btn>
            <Btn primary busy={applying} onClick={() => void apply()}>{t(confirmText.title)}</Btn>
          </div>
        </div>
      </Modal>
    </PagePad>
  );
}

function SubmissionCard({ title, item, actions }: {
  title: string;
  item: Draft | Submission;
  actions: React.ReactNode;
}) {
  const { locale } = useI18n();
  const isDraft = "cover" in item;
  const cover = isDraft ? item.cover || item.currentVersion?.coverUrl : item.coverUrl;
  const privateCover = useSubmissionCover(cover ? undefined : item.coverUploadId);
  return <CommunityPublicationCard id={item.id} title={title} cover={cover || privateCover}
    description={isDraft ? item.description : item.asset.description} date={item.updatedAt}
    groups={isDraft ? [item.series, item.group] : publicationGroups(item.asset.metadata, locale)}
    version={isDraft ? item.label : item.version.label}
    actions={actions} />;
}
