import { useState } from "react";
import {
  useI18n as useUiI18n, Empty, Field, Filters, Group, Modal, QueueList, Roll, Tag, TextArea, Workbench, WorkbenchDetail, WorkbenchItem,
  copyText, useNotify,
} from "trm-ui";
import { useI18n } from "../../i18n";
import { validUrl } from "../../lib/communityPublication";
import { admin, hashDownload, needsHash, type ReviewResult, type ReviewSubmission } from "../../lib/communityReview";
import { openExternal } from "../../lib/external";
import { useSubmissionCover } from "../../hooks/useSubmissionCover";
import { Btn } from "../ui";
import { Pager } from "../Pager";
import { useCommunityError, useItemState, useReviewPage } from "./useReviewPage";

const STATES = ["pending", "published", "rejected"] as const;
type State = (typeof STATES)[number];
const PAGE_SIZE = 20;

/** Submissions of this product for review: one list, one detail, and batch decisions for the page. */
export function ReviewSubmissions({ family }: { family: string }) {
  const { t, locale } = useI18n();
  const [state, setState] = useState<State>("pending");
  const list = useReviewPage<ReviewSubmission>("submissions", state, { state, family, limit: PAGE_SIZE });
  const [selected, setSelected] = useState<string | null>(null);
  const [batch, setBatch] = useState(0);
  const [batchOpen, setBatchOpen] = useState(false);

  const { shown, items } = list;
  const current = items.find((item) => item.id === selected);
  const title = (item: ReviewSubmission) => item.asset.metadata?.nameI18n?.[locale] || item.asset.title || t("publication.untitled");
  const done = (id: string) => { setSelected((value) => (value === id ? null : value)); list.refresh(); };

  return <div className="h-[min(720px,calc(100dvh-210px))] min-h-[420px]">
    <Workbench selected={current ? current.id : null} order={items.map((item) => item.id)} onBack={() => setSelected(null)}
      empty={<Empty icon="check" title={t("review.choose")} />}
      listHead={<>
        <div className="trm-workbench-heading">
          <h3><Roll value={t(`review.state.${state}`)} /></h3>
          <span className="flex items-center gap-1">
            {shown?.filter === "pending" && items.length > 0 && <Btn text onClick={() => { setBatch((n) => n + 1); setBatchOpen(true); }}>{t("review.batch")}</Btn>}
            <Btn text onClick={list.refresh}>{t("s.38108eaa1d")}</Btn>
          </span>
        </div>
        <div className="trm-workbench-filters">
          <Filters value={state} onChange={(next) => { setState(next); setSelected(null); }}
            options={STATES.map((id) => ({ id, label: t(`review.state.${id}`) }))} />
        </div>
      </>}
      pager={(shown?.data.totalPages ?? 1) > 1 ? <Pager className="" page={shown?.page ?? 1} pages={shown?.data.totalPages ?? 1}
        onChange={(next) => { setSelected(null); list.setPage(next); }} /> : undefined}
      list={<QueueList scope={shown?.filter ?? state} page={shown?.page ?? 1} order={STATES} className="trm-workbench-rows" items={items} keyOf={(item) => item.id}
        render={(item) => <WorkbenchItem title={title(item)} meta={item.version.label}
          preview={item.asset.originalAuthor} tag={item.operation ? <Tag>{t(`review.operation.${item.operation}`)}</Tag> : undefined}
          selected={selected === item.id} onClick={() => setSelected(item.id)} />}
        empty={shown ? <Empty icon="check" title={t("review.empty")} /> : null} />}
      detail={current ? <SubmissionDetail item={current} title={title(current)} onDone={done} /> : null} />
    <BatchReview key={batch} open={batchOpen} items={items} title={title} onChanged={list.refresh}
      onClose={() => setBatchOpen(false)} onDone={() => { setBatchOpen(false); setSelected(null); list.refresh(); }} />
  </div>;
}

function SubmissionDetail({ item, title, onDone }: { item: ReviewSubmission; title: string; onDone: (id: string) => void }) {
  const { t, locale } = useI18n();
  const { tip } = useNotify();
  const fail = useCommunityError();
  const [reason, setReason] = useItemState(item.id, "");
  // File ids are unique across submissions, so one map keeps every check while items switch.
  const [hashes, setHashes] = useState<Record<string, "checking" | "match" | "mismatch">>({});
  const [busy, setBusy] = useItemState<"publish" | "reject" | undefined>(item.id, undefined);
  const privateCover = useSubmissionCover(item.coverUrl ? undefined : item.coverUploadId);
  const cover = item.coverUrl || privateCover;
  const pending = item.state === "pending";
  const missing = item.version.files.filter((file) => needsHash(file) && hashes[file.id] !== "match");

  async function check(fileId: string, url: string, expected: string) {
    setHashes((value) => ({ ...value, [fileId]: "checking" }));
    try {
      const { sha256 } = await hashDownload(url);
      setHashes((value) => ({ ...value, [fileId]: sha256 === expected.toLowerCase() ? "match" : "mismatch" }));
    } catch (error) {
      setHashes((value) => { const next = { ...value }; delete next[fileId]; return next; });
      fail(error);
    }
  }

  async function decide(action: "publish" | "reject") {
    setBusy(action);
    try {
      const computedHashes = item.version.files.filter((file) => hashes[file.id] === "match").map((file) => ({ fileId: file.id, sha256: file.sha256 }));
      await admin("POST", ["submissions", item.id, "review"], { body: { action, reason: reason.trim(), computedHashes } });
      tip(t(action === "publish" ? "review.publishDone" : "review.rejectDone"));
      onDone(item.id);
    } catch (error) {
      fail(error);
    } finally {
      setBusy(undefined);
    }
  }

  return <WorkbenchDetail title={title} sub={[t(`review.state.${item.state}`), item.version.label]}
    footMode="inline" foot={pending ? <>
      <Btn primary busy={busy === "publish"} disabled={Boolean(busy) || !reason.trim() || missing.length > 0} onClick={() => void decide("publish")}>
        {t("review.publish")}
      </Btn>
      <Btn danger busy={busy === "reject"} disabled={Boolean(busy) || !reason.trim()} onClick={() => void decide("reject")}>{t("review.reject")}</Btn>
    </> : undefined}>
    <div className="max-w-[var(--page-w-read)] space-y-4 text-[13px]">
      {cover && <img src={cover} alt="" draggable={false} className="w-full max-w-[280px] aspect-[4/3] rounded-[var(--rs)] object-cover" />}
      <dl className="m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5">
        <dt className="text-[var(--meta)]">{t("publication.author")}</dt><dd className="m-0 break-words">{item.asset.originalAuthor}</dd>
        <dt className="text-[var(--meta)]">{t("publication.publisherRole")}</dt>
        <dd className="m-0">{t(item.asset.publisherRole === "original_author" ? "publication.author" : `publication.${item.asset.publisherRole}`)}</dd>
        <dt className="text-[var(--meta)]">{t("review.publisher")}</dt><dd className="m-0 break-all">{item.publisherId}</dd>
        <dt className="text-[var(--meta)]">{t("community.license")}</dt>
        <dd className="m-0 whitespace-pre-wrap break-words">{[item.asset.license.id, item.asset.license.url, item.asset.license.text].filter(Boolean).join("\n")}</dd>
      </dl>
      {item.asset.description && <p className="m-0 whitespace-pre-wrap break-words">{item.asset.description}</p>}
      {item.version.files.map((file) => {
        const source = file.sources.find((entry) => validUrl(entry.downloadUrl));
        const state = hashes[file.id];
        return <section key={file.id} className="space-y-1.5 rounded-[var(--rs)] p-3 shadow-[inset_0_0_0_1px_var(--line)]">
          <div className="flex flex-wrap items-center gap-2"><strong className="break-all">{file.path}</strong>
            {needsHash(file) && <Tag tone={state === "match" ? "ok" : state === "mismatch" ? "danger" : "warn"}>
              {t(state === "match" ? "review.hashMatch" : state === "mismatch" ? "review.hashMismatch" : "review.hashNeeded")}
            </Tag>}
          </div>
          <div className="break-all text-[11.5px] text-[var(--help)]">{file.sha256}</div>
          <div className="flex flex-wrap gap-3">
            {source && validUrl(source.canonicalUrl) && <Btn text onClick={() => void openExternal(source.canonicalUrl)}>{t("s.voiceLinkSource")}</Btn>}
            <Btn text onClick={() => void copyText(file.sha256).then((ok) => tip(t(ok ? "publication.hashCopied" : "publication.copyFailed")))}>{t("publication.copyHash")}</Btn>
            {pending && needsHash(file) && source && <Btn text busy={state === "checking"} disabled={state === "checking"}
              onClick={() => void check(file.id, source.downloadUrl, file.sha256)}>{t("review.checkHash")}</Btn>}
          </div>
        </section>;
      })}
      {!pending && item.reviews.length > 0 && <section>
        <h4 className="mb-2 mt-0 font-medium">{t("publication.reviewHistory")}</h4>
        <Group>
          <div className="divide-y divide-[var(--hairline)]">
            {item.reviews.map((entry, index) => <div key={entry.createdAt ?? index} className="py-3">
              {entry.createdAt && <time className="text-[11.5px] text-[var(--help)]" dateTime={entry.createdAt}>
                {new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(new Date(entry.createdAt))}
              </time>}
              {entry.reason && <p className="mb-0 mt-1 whitespace-pre-wrap break-words">{entry.reason}</p>}
            </div>)}
          </div>
        </Group>
      </section>}
      {pending && <Field label={t("review.reason")} control={<TextArea aria-label={t("review.reason")} value={reason} onChange={setReason} rows={3} maxLength={10000} />} />}
    </div>
  </WorkbenchDetail>;
}

/** Applies one decision with one reason to the chosen submissions of the current page. */
function BatchReview({ open, items, title, onChanged, onClose, onDone }: {
  open: boolean;
  items: ReviewSubmission[];
  title: (item: ReviewSubmission) => string;
  onChanged: () => void;
  onClose: () => void;
  onDone: () => void;
}) {
  const { t } = useI18n();
  const { t: uiText } = useUiI18n();
  const fail = useCommunityError();
  const [chosen, setChosen] = useState<string[]>([]);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string[]>([]);
  const visible = chosen.filter((id) => items.some((item) => item.id === id));

  async function send(action: "publish" | "reject") {
    setBusy(true);
    try {
      const reply = await admin<{ items: ReviewResult[] }>("POST", ["submissions", "batch-review"], {
        body: { items: visible.map((id) => ({ id, action, reason: reason.trim() })) },
      });
      const errors = reply.items.filter((entry) => entry.error);
      if (!errors.length) return onDone();
      // Decided items leave the list; the rest stay chosen and are opened one by one for the reason.
      setFailed(errors.map((entry) => entry.id));
      setChosen(errors.map((entry) => entry.id));
      if (errors.length < reply.items.length) onChanged();
      fail(errors[0].error, t("review.batchPartial", { done: reply.items.length - errors.length, failed: errors.length }));
    } catch (error) {
      fail(error);
    } finally {
      setBusy(false);
    }
  }

  return <Modal open={open} onClose={() => { if (!busy) onClose(); }} width={520} label={t("review.batch")}>
    <div className="space-y-4 p-6">
      <h2 className="m-0 text-xl font-semibold">{t("review.batch")}</h2>
      <div className="max-h-[40vh] space-y-1 overflow-y-auto">
        {items.map((item) => <label key={item.id} className="flex items-center gap-2 text-[13px]">
          <input type="checkbox" className="trm-check" checked={visible.includes(item.id)} disabled={busy}
            onChange={(event) => setChosen((value) => event.target.checked ? [...value, item.id] : value.filter((id) => id !== item.id))} />
          <span className="min-w-0 flex-1 truncate">{title(item)}</span>
          {failed.includes(item.id) && <Tag tone="danger">{t("review.failed")}</Tag>}
        </label>)}
      </div>
      <Field label={t("review.reason")} control={<TextArea aria-label={t("review.reason")} value={reason} onChange={setReason} rows={3} maxLength={10000} />} />
      <div className="flex justify-end gap-2">
        <Btn disabled={busy} onClick={onClose}>{uiText("ui.common.cancel")}</Btn>
        <Btn danger busy={busy} disabled={busy || !visible.length || !reason.trim()} onClick={() => void send("reject")}>{t("review.reject")}</Btn>
        <Btn primary busy={busy} disabled={busy || !visible.length || !reason.trim()} onClick={() => void send("publish")}>{t("review.publish")}</Btn>
      </div>
    </div>
  </Modal>;
}
