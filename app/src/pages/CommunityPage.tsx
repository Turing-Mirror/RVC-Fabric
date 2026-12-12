import { useEffect, useRef, useState, memo, type ReactNode } from "react";
import { Block, Btn, Group, PageHead, PagePad } from "../components/ui";
import { useErrorNoticeEffect } from "../components/ErrorNote";
import { Pane, Panes, useNotify, usePageActive, usePaged, usePaneOn } from "trm-ui";
import { CommunityActions, useCommunityAccount } from "../components/CommunityActions";
import { CommunityBatchPublisher } from "../components/CommunityBatchPublisher";
import { CommunityAuthorModels } from "../components/CommunityModelList";
import { CommunityPublisher } from "../components/CommunityPublisher";
import { CommunityModelDetail } from "../components/CommunityModelDetail";
import { CommunitySubmissionDetail } from "../components/CommunitySubmissionDetail";
import { CommunitySubmissions } from "../components/CommunitySubmissions";
import { CommunityReview } from "../components/review/CommunityReview";
import { diagnosticOf, errorSummary } from "../lib/diagnostics";
import { editListingDraft, loadDrafts, newDraft, newVersionDraft, publication, publicationError, storeDrafts, type CatalogModel, type Draft, type ModelDetail, type PublishedVersion, type Submission } from "../lib/communityPublication";
import { StoreSection } from "../components/StoreSection";
import { Pager } from "../components/Pager";
import { CatalogTransition } from "../components/CatalogTransition";
import { ExtrasPanel, type ExtrasFilter } from "../components/ExtrasDialog";
import { SegmentControl } from "../components/SegmentControl";
import { AnnouncementRow } from "../components/Announcements";
import { t } from "../i18n/t";
import { formatDate, type ChangelogEntry, type ChangelogFeed } from "../lib/changelog";
import type { Announcement } from "../lib/announcements";
import { formatLocalizedList } from "../lib/voiceDisplay";
import { useI18n } from "../i18n";

/** 更新日志与公告二级页每页几条。够看又不至于把滚动条拉成一条线。 */
const PER_PAGE = 5;

/** The list beside the release notes: release notes or announcements. */
type UpdatesTab = "changelog" | "announcements";
const UPDATES_TABS: readonly UpdatesTab[] = ["changelog", "announcements"];

type CommunityProps = {
  changelog: ChangelogFeed;
  loading?: boolean;
  announcements: Announcement[];
  announcementsLoaded: boolean;
  onReload?: () => void;
  downloadReason?: string;
  extrasFilter?: ExtrasFilter;
  scrollToDownloads?: number;
};

const communityPages = ["catalog", "updates", "author", "submissions", "submission", "model", "publish", "batch", "review"] as const;
type CommunityPage = (typeof communityPages)[number];
type ModelOrigin = "catalog" | "author" | "submissions" | "review";

type OpenModel = {
  id: string;
  title: string;
  versionId?: string;
  from: ModelOrigin;
  navigationId: number;
  management?: { account: string | null; owner: true | string };
};

function CommunityPageImpl(props: CommunityProps) {
  const auth = useCommunityAccount();
  const { t } = useI18n();
  const { tip } = useNotify();
  const [page, setPage] = useState<CommunityPage>("catalog");
  const [updatesTab, setUpdatesTab] = useState<UpdatesTab>("changelog");
  const [editor, setEditor] = useState<Draft>();
  const [author, setAuthor] = useState("");
  const [authorReturn, setAuthorReturn] = useState<"catalog" | "model" | "submissions">("catalog");
  const [model, setModel] = useState<OpenModel>();
  const [submission, setSubmission] = useState<Submission>();
  const [editorBack, setEditorBack] = useState<ModelOrigin | "model" | "submission">("catalog");
  const revisionRequest = useRef(0);
  const [batchEntry, setBatchEntry] = useState<{ source?: string; back: "publish" | "submissions" }>({ back: "publish" });
  const [drafts, setDrafts] = useState(loadDrafts);
  const currentDrafts = useRef(drafts);
  const [recent, setRecent] = useState<Submission>();
  const [request, setRequest] = useState(props.scrollToDownloads);
  if (request !== props.scrollToDownloads) {
    setRequest(props.scrollToDownloads);
    if (props.scrollToDownloads) setPage("catalog");
  }

  function persist(update: (previous: Draft[]) => Draft[]) {
    try {
      const next = update(currentDrafts.current);
      storeDrafts(next);
      currentDrafts.current = next;
      setDrafts(next);
      return true;
    } catch {
      tip(t("publication.saveFailed"));
      return false;
    }
  }

  function save(draft: Draft) {
    return persist((previous) => [{ ...draft, updatedAt: new Date().toISOString() }, ...previous.filter((item) => item.id !== draft.id)]);
  }

  function openEditor(draft = newDraft(), back: typeof editorBack = "catalog") {
    ++revisionRequest.current;
    setEditor(draft);
    setEditorBack(back);
    setPage("publish");
  }

  function openAuthor(id: string, back: typeof authorReturn = "catalog") {
    ++revisionRequest.current;
    setAuthor(id);
    setAuthorReturn(back);
    setPage("author");
  }

  const ownAuthorId = auth.account?.signedIn ? auth.account.authorId : null;
  const ownAuthorName = ownAuthorId && ownAuthorId === author ? auth.account?.displayName : undefined;

  function openModel(id: string, title: string, from: ModelOrigin, versionId?: string, owner?: true | string) {
    const navigationId = ++revisionRequest.current;
    const management = owner && auth.account?.signedIn ? { account: auth.account.email, owner } : undefined;
    setModel({ id, title, versionId, from, navigationId, management });
    setPage("model");
  }

  function editVersion(asset: ModelDetail["asset"], version: PublishedVersion, back: "submissions" | "model", metadataOnly = false) {
    const draft = metadataOnly ? editListingDraft(asset, version) : newVersionDraft(asset, version);
    if (draft) openEditor(draft, back);
    else tip(t("publication.noFiles"));
  }

  async function readCurrentVersion(item: CatalogModel, metadataOnly = false) {
    const request = ++revisionRequest.current;
    try {
      const result = await publication<{ asset: ModelDetail["asset"]; version: PublishedVersion }>({
        action: "version", id: item.id, versionId: item.compatibleVersion.id,
      });
      if (request === revisionRequest.current) editVersion(result.asset, result.version, "submissions", metadataOnly);
    } catch (error) {
      if (request === revisionRequest.current) {
        const msg = publicationError(error, "list");
        tip(diagnosticOf(msg) ? errorSummary(msg, "store") : msg);
      }
    }
  }

  function leaveEditor(draft: Draft, next: typeof editorBack) {
    const hasContent = draft.url || draft.title || draft.description || draft.originalAuthor || draft.cover || draft.updatedAt;
    if (draft === editor || !hasContent || save(draft)) setPage(next);
  }

  return (
    <Panes value={page} order={communityPages} transition="slide" keepScroll>
      <Pane id="catalog">
        <Catalog
          {...props}
          onReload={() => { props.onReload?.(); auth.refreshPermissions(); }}
          actions={<CommunityActions auth={auth} onPublish={() => openEditor()} onSubmissions={() => setPage("submissions")}
            onReview={() => setPage("review")}
            onAuthor={() => { if (ownAuthorId) openAuthor(ownAuthorId); }} />}
          onAuthor={openAuthor}
          onOpenModel={(id, title, versionId) => openModel(id, title, "catalog", versionId)}
          updatesTab={updatesTab}
          onUpdatesTab={setUpdatesTab}
          onAllUpdates={() => setPage("updates")}
        />
      </Pane>
      <Pane id="updates">
        <UpdatesPage changelog={props.changelog.changelog} announcements={props.announcements}
          tab={updatesTab} onTab={setUpdatesTab} onBack={() => setPage("catalog")} />
      </Pane>
      <Pane id="publish">
        {editor && (
          <CommunityPublisher
            key={editor.id}
            initial={editor}
            auth={auth}
            onBack={(draft) => leaveEditor(draft, editorBack)}
            onSave={save}
            onMySubmissions={(draft) => leaveEditor(draft, "submissions")}
            onBatch={(draft) => {
              if (!(draft.url || draft.title || draft.updatedAt) || save(draft)) {
                setBatchEntry({ source: draft.url, back: "publish" });
                setPage("batch");
              }
            }}
            onSubmitted={(draft, submission) => {
              persist((previous) => previous.filter((item) => item.id !== draft.id));
              setRecent(submission);
              setPage((current) => current === "publish" ? "submissions" : current);
            }}
          />
        )}
      </Pane>
      <Pane id="batch">
        {page === "batch" && <CommunityBatchPublisher auth={auth} sourceLink={batchEntry.source} onBack={() => setPage(batchEntry.back)}
          onSubmitted={(submission) => { setRecent(submission); setPage("submissions"); }} />}
      </Pane>
      <Pane id="author">
        {author && <PagePad width="wide">
          <CommunityAuthorModels key={author} author={author} own={author === ownAuthorId} ownName={ownAuthorName}
            ownAvatar={author === ownAuthorId && auth.permissions ? auth.permissions.avatarUrl ?? null : undefined}
            onBack={() => setPage(authorReturn)}
            onView={(item) => {
              if (authorReturn === "model" && model?.id === item.id) setPage("model");
              else openModel(item.id, item.title, "author", item.compatibleVersion.id);
            }} />
        </PagePad>}
      </Pane>
      <Pane id="model">
        {model && <CommunityModelDetail key={model.navigationId} id={model.id} title={model.title}
          versionId={model.versionId}
          account={auth.account?.signedIn ? auth.account.authorId : undefined}
          owner={auth.account?.signedIn && model.management?.account === auth.account.email ? model.management?.owner : undefined}
          onBack={() => setPage(model.from)}
          onAuthor={(id) => {
            if (model.from === "author" && author === id) setPage("author");
            else openAuthor(id, model.from === "author" ? "catalog" : "model");
          }}
          onNewVersion={(detail, version) => editVersion(detail.asset, version, "model")}
          onEditListing={(detail, version) => editVersion(detail.asset, version, "model", true)} />}
      </Pane>
      <Pane id="review">
        {auth.permissions && (auth.permissions.reviewer || auth.permissions.announcer) && <CommunityReview
          permissions={auth.permissions} onBack={() => setPage("catalog")}
          onOpenModel={(id, title) => openModel(id, title, "review")} />}
      </Pane>
      <Pane id="submission">
        {submission && <CommunitySubmissionDetail key={submission.id} submission={submission}
          onBack={() => setPage("submissions")} onEdit={() => openEditor(newDraft(submission), "submission")} />}
      </Pane>
      <Pane id="submissions">
        <CommunitySubmissions
          auth={auth}
          drafts={drafts}
          recent={recent}
          onAuthor={ownAuthorId ? () => openAuthor(ownAuthorId, "submissions") : undefined}
          onBack={() => { ++revisionRequest.current; setPage("catalog"); }}
          onNew={() => openEditor(newDraft(), "submissions")}
          onBatch={() => { ++revisionRequest.current; setBatchEntry({ back: "submissions" }); setPage("batch"); }}
          onEdit={(draft) => openEditor(draft, "submissions")}
          onRemove={(id) => persist((previous) => previous.filter((item) => item.id !== id))}
          onRevise={(previous) => openEditor(newDraft(previous), "submissions")}
          onView={(item) => { ++revisionRequest.current; setSubmission(item); setPage("submission"); }}
          onViewModel={(item) => {
            if (item.assetId) openModel(item.assetId, item.asset.title, "submissions", undefined, item.publisherId);
          }}
          onManage={(item, action) => void readCurrentVersion(item, action === "listing")}
          onOpenPublished={(item) => openModel(item.id, item.title, "submissions", item.compatibleVersion.id, true)}
        />
      </Pane>
    </Panes>
  );
}

function Catalog({ changelog: changelogFeed, loading = false, announcements, announcementsLoaded, onReload, downloadReason = "", extrasFilter = "all", scrollToDownloads = 0, actions, updatesTab, onUpdatesTab, onAllUpdates, onAuthor, onOpenModel }: CommunityProps & {
  actions: ReactNode;
  updatesTab: UpdatesTab;
  onUpdatesTab: (tab: UpdatesTab) => void;
  onAllUpdates: () => void;
  onAuthor: (id: string) => void;
  onOpenModel: (id: string, title: string, versionId?: string) => void;
}) {
  useI18n();
  const paneActive = usePaneOn();
  const pageActive = usePageActive();
  const active = paneActive && pageActive;
  // 加一就是「再拉一次音色清单」。父组件不需要拿到 StoreSection 的方法。
  const [reloadToken, setReloadToken] = useState(0);
  // 从别处跳过来找「下载模型」的：这一页很长，不滚过去等于没跳。
  const extrasRef = useRef<HTMLDivElement>(null);
  const lastScroll = useRef(0);
  useEffect(() => {
    if (!active || !scrollToDownloads || lastScroll.current === scrollToDownloads) return;
    const frame = requestAnimationFrame(() => {
      lastScroll.current = scrollToDownloads;
      const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      extrasRef.current?.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
    });
    return () => cancelAnimationFrame(frame);
  }, [active, scrollToDownloads]);

  const changelog = changelogFeed.changelog;
  const feedError = changelogFeed.errors.length ? formatLocalizedList(changelogFeed.errors) : "";
  useErrorNoticeEffect(feedError, {
    key: "changelog-feed",
    feature: "store",
    active,
    extraAction: onReload ? {
      label: t("s.38108eaa1d"),
      run: () => {
        onReload();
        setReloadToken((n) => n + 1);
      },
    } : null,
  });

  const onChangelog = updatesTab === "changelog";
  const total = onChangelog ? changelog.length : announcements.length;
  const note = onChangelog
    ? changelog[0]?.version || changelogFeed.app_version
    : announcements.length ? String(announcements.length) : "";

  return (
    <PagePad>
      <PageHead
        title={t("s.a8776899a4")}
        actions={
          <>
            {actions}
            <Btn
              onClick={() => {
                onReload?.();
                setReloadToken((n) => n + 1);
              }}
              disabled={loading}
            >
              {loading ? t("s.d47379f917") : t("s.38108eaa1d")}
            </Btn>
          </>
        }
      />

      <Block title={t("s.b2be174f0f")}>
        <StoreSection reloadToken={reloadToken} onAuthor={onAuthor} onOpenModel={onOpenModel} />
      </Block>

      <Block title={t("s.1252c81119")}>
        <div id="download-models" ref={extrasRef} className="scroll-mt-4">
          <ExtrasPanel filter={extrasFilter} reason={downloadReason} />
        </div>
      </Block>

      <Block
        extra={<UpdatesSwitch tab={updatesTab} onTab={onUpdatesTab} />}
        note={note}
        action={total > 1 ? <Btn onClick={onAllUpdates}>{t("s.ed2172fd78")}</Btn> : undefined}
      >
        <CatalogTransition scope={updatesTab} order={UPDATES_TABS}>
          <Group>
            {onChangelog ? (
              loading && !changelog.length ? (
                <Quiet>{t("s.f950213ab7")}</Quiet>
              ) : changelog.length ? (
                <Notes entry={changelog[0]} />
              ) : (
                <Quiet>{t("s.0a432092e4")}</Quiet>
              )
            ) : !announcementsLoaded ? (
              <Quiet>{t("s.f950213ab7")}</Quiet>
            ) : announcements.length ? (
              <AnnouncementRow item={announcements[0]} />
            ) : (
              <Quiet>{t("announcements.empty")}</Quiet>
            )}
          </Group>
        </CatalogTransition>
      </Block>

    </PagePad>
  );
}

function UpdatesSwitch({ tab, onTab }: { tab: UpdatesTab; onTab: (tab: UpdatesTab) => void }) {
  return (
    <SegmentControl<UpdatesTab>
      role="tablist"
      value={tab}
      onChange={onTab}
      options={[
        { id: "changelog", label: t("s.185368440e") },
        { id: "announcements", label: t("announcements.tab") },
      ]}
    />
  );
}

function Quiet({ children }: { children: ReactNode }) {
  return <p className="py-3 m-0 text-[13px] text-[var(--help)]">{children}</p>;
}

function UpdatesPage({ changelog, announcements, tab, onTab, onBack }: {
  changelog: ChangelogEntry[];
  announcements: Announcement[];
  tab: UpdatesTab;
  onTab: (tab: UpdatesTab) => void;
  onBack: () => void;
}) {
  useI18n();
  const onChangelog = tab === "changelog";
  const changelogPages = usePaged(changelog, PER_PAGE, tab);
  const announcementPages = usePaged(announcements, PER_PAGE, tab);
  const paged = onChangelog ? changelogPages : announcementPages;
  function back() {
    changelogPages.setPage(1);
    announcementPages.setPage(1);
    onBack();
  }
  return (
    <PagePad>
      <PageHead
        title={onChangelog ? t("s.185368440e") : t("announcements.tab")}
        sub={onChangelog ? t("s.6ca99d2c45", { v0: changelog.length }) : t("announcements.count", { v0: announcements.length })}
        actions={<Btn onClick={back}>{t("s.5b254c438b")}</Btn>}
      />
      <Block
        extra={<UpdatesSwitch tab={tab} onTab={onTab} />}
        note={paged.pages > 1 ? t("s.pageOf", { cur: paged.page, total: paged.pages }) : undefined}
      >
        <CatalogTransition scope={tab} page={paged.page} order={UPDATES_TABS}>
          <Group>
            {onChangelog ? (
              changelogPages.slice.length ? (
                changelogPages.slice.map((e) => <Notes key={e.version} entry={e} />)
              ) : (
                <Quiet>{t("s.0a432092e4")}</Quiet>
              )
            ) : announcementPages.slice.length ? (
              announcementPages.slice.map((item) => <AnnouncementRow key={item.id} item={item} />)
            ) : (
              <Quiet>{t("announcements.empty")}</Quiet>
            )}
          </Group>
        </CatalogTransition>
      </Block>
      <Pager className="py-5" page={paged.page} pages={paged.pages} onChange={paged.setPage} />
    </PagePad>
  );
}

function Notes({ entry }: { entry: ChangelogEntry }) {
  return (
    <div className="py-3">
      <div className="text-[15px] font-semibold">
        {entry.version}
        {entry.date ? (
          <span className="font-normal text-[var(--meta)] text-[12.5px] ml-2.5">
            {formatDate(entry.date)}
          </span>
        ) : null}
      </div>
      {entry.title ? (
        <div className="text-[13px] text-[var(--ink-muted)] mt-1">{entry.title}</div>
      ) : null}
      <ul className="m-2.5 ml-0 p-0 list-none">
        {entry.notes.map((t) => (
          <li
            key={t}
            className="text-[13px] text-[var(--ink-muted)] leading-relaxed pl-[18px] relative before:content-['•'] before:absolute before:left-1.5 before:text-[var(--meta)]"
          >
            {t}
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * Memoised: App re-renders on every engine status tick (2.5x a second while
 * converting). Without this the whole page tree was rebuilt each time for a
 * mic-level change that only the dock cares about.
 */
export const CommunityPage = memo(CommunityPageImpl);
