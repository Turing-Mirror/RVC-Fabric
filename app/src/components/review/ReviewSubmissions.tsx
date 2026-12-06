import { useEffect, useState } from "react";
import {
  Empty, Field, Filters, Modal, QueueList, Tag, TextArea, Workbench, WorkbenchDetail, WorkbenchItem, copyText, useNotify,
} from "trm-ui";
import { useI18n } from "../../i18n";
import { publicationError, validUrl } from "../../lib/communityPublication";
import { admin, hashDownload, needsHash, type Paged, type ReviewResult, type ReviewSubmission } from "../../lib/communityReview";
import { openExternal } from "../../lib/plaza";
import { useSubmissionCover } from "../../hooks/useSubmissionCover";
import { Btn } from "../ui";
import { Pager } from "../Pager";

const STATES = ["pending", "published", "rejected"] as const;
type State = (typeof STATES)[number];
const PAGE_SIZE = 20;

/** Submissions of this product for review: one list, one detail, and batch decisions for the page. */
export function ReviewSubmissions({ family }: { family: string }) {
  const { t, locale } = useI18n();
  const { tip } = useNotify();
  const [state, setState] = useState<State>("pending");
  const [page, setPage] = useState(1);
  const [data, setData] = useState<Paged<ReviewSubmission>>();
  const [selected, setSelected] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [batch, setBatch] = useState(false);

  useEffect(() => {
    let current = true;
    void admin<Paged<ReviewSubmission>>("GET", ["submissions"], { query: { state, family, page, limit: PAGE_SIZE } })
      .then((value) => { if (current) setData(value); })
      .catch((error) => { if (current) tip(publicationError(error, "list")); });
    return () => { current = false; };
  }, [state, family, page, reload, tip]);

  const items = data?.items ?? [];
  const current = items.find((item) => item.id === selected);
  const title = (item: ReviewSubmission) => item.asset.metadata?.nameI18n?.[locale] || item.asset.title || t("publication.untitled");
  const done = () => { setSelected(null); setReload((n) => n + 1); };

  return <div className="h-[min(720px,calc(100vh-210px))] min-h-[420px]">
    <Workbench selected={selected} order={items.map((item) => item.id)} onBack={() => setSelected(null)}
      empty={<Empty icon="check" title={t("review.choose")} />}
      listHead={<>
        <div className="trm-workbench-heading">
          <h3>{t(`review.state.${state}`)}</h3>
          {state === "pending" && items.length > 0 && <Btn text onClick={() => setBatch(true)}>{t("review.batch")}</Btn>}
        </div>
        <div className="trm-workbench-filters">
          <Filters value={state} onChange={(next) => { setState(next); setPage(1); setSelected(null); }}
            options={STATES.map((id) => ({ id, label: t(`review.state.${id}`) }))} />
        </div>
      </>}
      pager={(data?.totalPages ?? 1) > 1 ? <Pager className="" page={data?.page ?? page} pages={data?.totalPages ?? 1} onChange={setPage} /> : undefined}
      list={<QueueList scope={state} page={page} order={STATES} className="trm-workbench-rows" items={items} keyOf={(item) => item.id}
        render={(item) => <WorkbenchItem title={title(item)} meta={item.version.label}
          preview={item.asset.originalAuthor} tag={item.operation ? <Tag>{t(`review.operation.${item.operation}`)}</Tag> : undefined}
          selected={selected === item.id} onClick={() => setSelected(item.id)} />}
        empty={<Empty icon="check" title={t("review.empty")} />} />}
      detail={current ? <SubmissionDetail item={current} title={title(current)} onDone={done} /> : null} />
    <BatchReview open={batch} items={items} title={title} onClose={() => setBatch(false)} onDone={() => { setBatch(false); done(); }} />
  </div>;
}

function SubmissionDetail({ item, title, onDone }: { item: ReviewSubmission; title: string; onDone: () => void }) {
  const { t } = useI18n();
  const { tip } = useNotify();
  const [reason, setReason] = useState("");
  const [hashes, setHashes] = useState<Record<string, "checking" | "match" | "mismatch">>({});
  const [busy, setBusy] = useState<"publish" | "reject">();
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
      tip(publicationError(error, "list"));
    }
  }

  async function decide(action: "publish" | "reject") {
    setBusy(action);
    try {
      const computedHashes = item.version.files.filter((file) => hashes[file.id] === "match").map((file) => ({ fileId: file.id, sha256: file.sha256 }));
      await admin("POST", ["submissions", item.id, "review"], { body: { action, reason: reason.trim(), computedHashes } });
      tip(t(action === "publish" ? "review.publishDone" : "review.rejectDone"));
      onDone();
    } catch (error) {
      tip(publicationError(error, "list"));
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
        <dd className="m-0 break-words">{[item.asset.license.id, item.asset.license.url, item.asset.license.text].filter(Boolean).join("\n")}</dd>
      </dl>
      {item.asset.description && <p className="m-0 whitespace-pre-wrap break-words">{item.asset.description}</p>}
      {item.version.files.map((file) => {
        const source = file.sources.find((entry) => validUrl(entry.downloadUrl));
        const state = hashes[file.id];
        return <section key={file.id} className="space-y-1.5 rounded-[var(--rs)] p-3 shadow-[inset_0_0_0_1px_var(--line)]">
          <div className="flex flex-wrap items-center gap-2"><strong className="break-all">{file.path}</strong><Tag>{file.role}</Tag>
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
      {pending && <Field label={t("review.reason")} control={<TextArea aria-label={t("review.reason")} value={reason} onChange={setReason} rows={3} maxLength={10000} />} />}
    </div>
  </WorkbenchDetail>;
}

/** Applies one decision with one reason to the chosen submissions of the current page. */
function BatchReview({ open, items, title, onClose, onDone }: {
  open: boolean;
  items: ReviewSubmission[];
  title: (item: ReviewSubmission) => string;
  onClose: () => void;
  onDone: () => void;
}) {
  const { t } = useI18n();
  const { tip } = useNotify();
  const [chosen, setChosen] = useState<string[]>([]);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [results, setResults] = useState<ReviewResult[]>();

  async function send(action: "publish" | "reject") {
    setBusy(true);
    try {
      const reply = await admin<{ items: ReviewResult[] }>("POST", ["submissions", "batch-review"], {
        body: { items: chosen.map((id) => ({ id, action, reason: reason.trim() })) },
      });
      setResults(reply.items);
      if (reply.items.every((entry) => entry.submission)) onDone();
    } catch (error) {
      tip(publicationError(error, "list"));
    } finally {
      setBusy(false);
    }
  }
  const failed = new Map((results ?? []).filter((entry) => entry.error).map((entry) => [entry.id, entry.error!.code]));

  return <Modal open={open} onClose={() => { if (!busy) onClose(); }} width={520} label={t("review.batch")}>
    <div className="space-y-4 p-6">
      <h2 className="m-0 text-xl font-semibold">{t("review.batch")}</h2>
      <div className="max-h-[40vh] space-y-1 overflow-y-auto">
        {items.map((item) => <label key={item.id} className="flex items-center gap-2 text-[13px]">
          <input type="checkbox" className="trm-check" checked={chosen.includes(item.id)} disabled={busy}
            onChange={(event) => setChosen((value) => event.target.checked ? [...value, item.id] : value.filter((id) => id !== item.id))} />
          <span className="min-w-0 flex-1 truncate">{title(item)}</span>
          {failed.has(item.id) && <Tag tone="danger">{t("review.failed")}</Tag>}
        </label>)}
      </div>
      <Field label={t("review.reason")} control={<TextArea aria-label={t("review.reason")} value={reason} onChange={setReason} rows={3} maxLength={10000} />} />
      <div className="flex justify-end gap-2">
        <Btn danger busy={busy} disabled={busy || !chosen.length || !reason.trim()} onClick={() => void send("reject")}>{t("review.reject")}</Btn>
        <Btn primary busy={busy} disabled={busy || !chosen.length || !reason.trim()} onClick={() => void send("publish")}>{t("review.publish")}</Btn>
      </div>
    </div>
  </Modal>;
}
