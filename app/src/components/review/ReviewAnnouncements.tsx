import { useEffect, useRef, useState } from "react";
import { Calendar, ConfirmDialog, Field, Group, Popover, PopupSelect, SegmentControl, Tag, TextArea, TextInput, Toggle, anchorOf, dayKey, useLatest, useNotify, usePresence, type Anchor } from "trm-ui";
import { useI18n } from "../../i18n";
import { LOCALES, type LocaleCode } from "../../i18n/types";
import { admin } from "../../lib/communityReview";
import { validUrl } from "../../lib/communityPublication";
import {
  ANNOUNCEMENT_PRODUCTS,
  OWN_PRODUCT,
  VERSION_PATTERN,
  announcementDate,
  announcementText,
  compareVersions,
  type AdminAnnouncement,
  type Announcement,
  type AnnouncementLevel,
  type AnnouncementStatus,
  type AnnouncementText,
} from "../../lib/announcements";
import { AnnouncementDialog, AnnouncementNudge } from "../Announcements";
import { Pager } from "../Pager";
import { Btn } from "../ui";
import { useCommunityError, useReviewPage } from "./useReviewPage";

const TITLE_MAX = 120;
const BODY_MAX = 4000;
const LABEL_MAX = 24;

type Draft = {
  /** The announcement being edited; null for a new one. */
  id: string | null;
  level: AnnouncementLevel;
  products: string[];
  content: Partial<Record<LocaleCode, AnnouncementText>>;
  actionUrl: string;
  minVersion: string;
  maxVersion: string;
  /** Local days, `YYYY-MM-DD`; null starts now and never ends. */
  startDay: string | null;
  endDay: string | null;
  /** The saved start of the announcement being edited, kept when its day is not changed. */
  savedStart: string | null;
};

const emptyDraft = (): Draft => ({
  id: null,
  level: "notice",
  products: [OWN_PRODUCT],
  content: {},
  actionUrl: "",
  minVersion: "",
  maxVersion: "",
  startDay: null,
  endDay: null,
  savedStart: null,
});

const today = () => dayKey(new Date());

function draftOf(item: AdminAnnouncement, copy: boolean): Draft {
  const endDay = item.endsAt ? dayKey(item.endsAt) : null;
  return {
    id: copy ? null : item.id,
    level: item.level,
    products: [item.productId],
    content: item.content,
    actionUrl: item.actionUrl ?? "",
    minVersion: item.minVersion ?? "",
    maxVersion: item.maxVersion ?? "",
    startDay: copy ? null : dayKey(item.startsAt),
    // A copy of an ended announcement would end before it starts.
    endDay: copy && endDay && endDay < today() ? null : endDay,
    savedStart: copy ? null : item.startsAt,
  };
}

const startOfDay = (day: string) => new Date(`${day}T00:00:00`).toISOString();
const endOfDay = (day: string) => new Date(`${day}T23:59:59`).toISOString();
/** The link button text only counts while the announcement has a link. */
const labelOf = (draft: Draft, text?: AnnouncementText) => (draft.actionUrl.trim() ? text?.actionLabel?.trim() ?? "" : "");
const hasText = (draft: Draft, text?: AnnouncementText) => Boolean(text && (text.title.trim() || text.body.trim() || labelOf(draft, text)));

/** Locales with a title; empty ones are left out of the request. */
function filledContent(draft: Draft) {
  return Object.fromEntries(
    Object.entries(draft.content)
      .filter(([, text]) => text?.title.trim())
      .map(([code, text]) => [code, {
        title: text!.title.trim(),
        body: text!.body.trim(),
        ...(labelOf(draft, text) ? { actionLabel: labelOf(draft, text) } : {}),
      }]),
  );
}

/** Other languages with some text but no title. */
const untitledOf = (draft: Draft) =>
  LOCALES.filter((l) => l.id !== "zh-CN" && hasText(draft, draft.content[l.id]) && !draft.content[l.id]?.title.trim());

/** The draft without empty languages or a link label that has no link, for telling real changes apart. */
function essence(draft: Draft) {
  const content = Object.fromEntries(Object.entries(draft.content)
    .filter(([, text]) => hasText(draft, text))
    .map(([code, text]) => [code, { title: text!.title, body: text!.body, actionLabel: labelOf(draft, text) }]));
  return JSON.stringify({ ...draft, content });
}

type Problems = { title?: string; locales?: string; link?: string; versions?: string; days?: string };

/** Every problem in the draft, by the field it belongs to. */
function problemsOf(draft: Draft, t: (key: string, vars?: Record<string, string>) => string): Problems {
  const problems: Problems = {};
  const untitled = untitledOf(draft);
  if (!draft.content["zh-CN"]?.title.trim()) problems.title = t("announcements.editor.needTitle");
  if (untitled.length) {
    problems.locales = t("announcements.editor.needLocaleTitle", {
      list: untitled.map((l) => t(l.labelKey)).join(t("announcements.editor.listSeparator")),
    });
  }
  const url = draft.actionUrl.trim();
  if (url && !validUrl(url)) problems.link = t("announcements.editor.badUrl");
  const min = draft.minVersion.trim();
  const max = draft.maxVersion.trim();
  if (draft.products.length === 1) {
    if ((min && !VERSION_PATTERN.test(min)) || (max && !VERSION_PATTERN.test(max))) problems.versions = t("announcements.editor.badVersion");
    else if (min && max && compareVersions(min, max) > 0) problems.versions = t("announcements.editor.versionOrder");
  }
  if (draft.endDay && draft.endDay < (draft.startDay ?? today())) {
    problems.days = t(draft.startDay ? "announcements.editor.dayOrder" : "announcements.editor.endPast");
  }
  return problems;
}

/** The request body shared by publishing and editing. */
function payload(draft: Draft) {
  const single = draft.products.length === 1;
  const keepStart = draft.savedStart && draft.startDay === dayKey(draft.savedStart);
  return {
    level: draft.level,
    content: filledContent(draft),
    actionUrl: draft.actionUrl.trim() || null,
    minVersion: single ? draft.minVersion.trim() || null : null,
    maxVersion: single ? draft.maxVersion.trim() || null : null,
    startsAt: keepStart ? draft.savedStart : draft.startDay ? startOfDay(draft.startDay) : null,
    endsAt: draft.endDay ? endOfDay(draft.endDay) : null,
  };
}

/** What the draft looks like to a user. */
function previewOf(draft: Draft): Announcement {
  const now = new Date().toISOString();
  return {
    id: "preview",
    productId: draft.products[0] ?? OWN_PRODUCT,
    level: draft.level,
    minVersion: null,
    maxVersion: null,
    startsAt: draft.startDay ? startOfDay(draft.startDay) : now,
    endsAt: null,
    actionUrl: validUrl(draft.actionUrl.trim()) ? draft.actionUrl.trim() : null,
    content: { "zh-CN": { title: "", body: "" }, ...draft.content },
    createdAt: now,
    updatedAt: now,
  };
}

const STATUS_TONE: Record<AnnouncementStatus, "ok" | "accent" | "muted"> = {
  active: "ok",
  scheduled: "accent",
  expired: "muted",
  withdrawn: "muted",
};

/** The unsaved draft, kept while the announcer visits other review areas or pages. */
let kept: { draft: Draft; base: Draft; locale: LocaleCode } | null = null;

/** Publish, edit and withdraw announcements. Only accounts with the announcer role see this area. */
export function ReviewAnnouncements({ onChanged }: { onChanged?: () => void }) {
  const { t, locale: uiLocale } = useI18n();
  const { tip } = useNotify();
  const fail = useCommunityError();
  const editorRef = useRef<HTMLDivElement>(null);
  const [draft, setDraft] = useState<Draft>(() => kept?.draft ?? emptyDraft());
  /** What the draft was loaded from; changes are measured against it. */
  const [base, setBase] = useState<Draft>(() => kept?.base ?? emptyDraft());
  const [locale, setLocale] = useState<LocaleCode>(() => kept?.locale ?? "zh-CN");
  /** Fields whose problems are shown: those the announcer has left, or all after a publish attempt. */
  const [seen, setSeen] = useState<ReadonlySet<keyof Problems>>(new Set());
  const [attempted, setAttempted] = useState(false);
  /** A draft waiting to replace unsaved changes; null discards them. */
  const [replacing, setReplacing] = useState<Draft | null>();
  const [preview, setPreview] = useState<"notice" | "dialog">();
  const [viewing, setViewing] = useState<AdminAnnouncement | null>(null);
  const [busy, setBusy] = useState<"save" | "withdraw">();
  const [withdrawing, setWithdrawing] = useState<AdminAnnouncement>();
  const [product, setProduct] = useState<string>(OWN_PRODUCT);
  const list = useReviewPage<AdminAnnouncement>("announcements", product, { productId: product });

  const text = draft.content[locale] ?? { title: "", body: "" };
  const single = draft.products.length === 1;
  const problems = problemsOf(draft, t);
  const blocked = Object.values(problems).some(Boolean);
  const changed = essence(draft) !== essence(base);
  const shown = (key: keyof Problems) => (attempted || seen.has(key) ? problems[key] : undefined);
  const see = (key: keyof Problems) => setSeen((current) => new Set(current).add(key));
  const isUntitled = (code: LocaleCode) => untitledOf(draft).some((l) => l.id === code);
  // The current language's own missing title belongs to the title field; the rest to the language field.
  const titleError = locale === "zh-CN" ? shown("title") : isUntitled(locale) ? shown("locales") : undefined;
  const languageError = [locale === "zh-CN" ? undefined : shown("title"), isUntitled(locale) ? undefined : shown("locales")]
    .filter(Boolean).join(" ") || undefined;
  const hasTitle = Boolean(draft.content["zh-CN"]?.title.trim());
  const previewing = preview === "notice" && hasTitle;
  const filled = LOCALES.filter((l) => draft.content[l.id]?.title.trim()).map((l) => t(l.labelKey));
  const min = draft.minVersion.trim();
  const max = draft.maxVersion.trim();
  const misordered = Boolean(min && max && VERSION_PATTERN.test(min) && VERSION_PATTERN.test(max) && compareVersions(min, max) > 0);
  const versionInvalid = (value: string) => Boolean(shown("versions")) && (misordered || Boolean(value && !VERSION_PATTERN.test(value)));
  useEffect(() => {
    kept = changed || draft.id ? { draft, base, locale } : null;
  }, [draft, base, locale, changed]);
  const update = (next: Partial<Draft>) => {
    setDraft((current) => ({ ...current, ...next }));
    if (next.level) setPreview(undefined);
  };
  const updateText = (next: Partial<AnnouncementText>) => {
    update({ content: { ...draft.content, [locale]: { ...text, ...next } } });
    // The preview needs the Simplified Chinese title; without it the preview closes.
    if (locale === "zh-CN" && next.title !== undefined && !next.title.trim()) setPreview(undefined);
  };
  const pickLocale = (code: LocaleCode) => {
    if (isUntitled(locale)) see("locales");
    setLocale(code);
  };
  const toggleProduct = (id: string, on: boolean) => {
    const products = on ? [...draft.products, id] : draft.products.filter((p) => p !== id);
    if (products.length) update({ products });
  };
  const load = (next: Draft, scroll = true) => {
    setDraft(next);
    setBase(next.id ? next : emptyDraft());
    setLocale("zh-CN");
    setPreview(undefined);
    setSeen(new Set());
    setAttempted(false);
    if (scroll) editorRef.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  };
  const reset = () => load(emptyDraft(), false);
  /** Replaces the draft, asking first when it has unsaved changes. */
  const replace = (next: Draft | null) => {
    if (changed) setReplacing(next);
    else load(next ?? emptyDraft(), Boolean(next));
  };

  async function save() {
    setAttempted(true);
    if (blocked) return;
    setBusy("save");
    const done: string[] = [];
    try {
      if (draft.id) {
        await admin("PUT", ["announcements", draft.id], { body: payload(draft) });
      } else {
        // One app per request; the second app is only tried after the first succeeds.
        for (const productId of draft.products) {
          await admin("POST", ["announcements"], { body: { productId, ...payload(draft) } });
          done.push(productId);
        }
      }
      tip(t(draft.id ? "announcements.editor.saved" : "announcements.editor.published"));
      if (!draft.products.includes(product)) setProduct(draft.products[0]);
      reset();
      list.refresh();
      onChanged?.();
    } catch (error) {
      // A retry must not publish again to the apps that already have it.
      if (done.length) {
        setDraft((current) => ({ ...current, products: current.products.filter((p) => !done.includes(p)) }));
        list.refresh();
        onChanged?.();
      }
      fail(error);
    } finally {
      setBusy(undefined);
    }
  }

  async function withdraw(item: AdminAnnouncement) {
    setBusy("withdraw");
    try {
      await admin("POST", ["announcements", item.id, "withdraw"]);
      tip(t("announcements.editor.withdrawn"));
      setWithdrawing(undefined);
      if (draft.id === item.id) reset();
      list.refresh();
      onChanged?.();
    } catch (error) {
      fail(error);
    } finally {
      setBusy(undefined);
    }
  }

  const sample = previewOf(draft);
  const dialogItem = viewing ?? (preview === "dialog" ? sample : null);
  return <div className="space-y-6">
    <div ref={editorRef} className="scroll-mt-4 space-y-4">
      {draft.id ? <p className="m-0 text-[13px] text-[var(--help)]">{t("announcements.editor.editing")}</p> : null}
      <Group>
        <div className="space-y-4 py-4">
          <Field label={t("announcements.editor.language")}
            error={languageError}
            note={filled.length ? t("announcements.editor.filled", { list: filled.join(t("announcements.editor.listSeparator")) }) : undefined}
            control={<PopupSelect value={locale} onChange={(code) => pickLocale(code as LocaleCode)}
              ariaLabel={t("announcements.editor.language")} disabled={Boolean(busy)}
              options={LOCALES.map((l) => ({ id: l.id, label: t(l.labelKey) }))} />} />
          <Field label={t("announcements.editor.title")} error={titleError} control={<TextInput aria-label={t("announcements.editor.title")}
            value={text.title} onChange={(title) => updateText({ title })} onBlur={() => see(locale === "zh-CN" ? "title" : "locales")}
            maxLength={TITLE_MAX} invalid={Boolean(titleError)} disabled={Boolean(busy)} />} />
          <Field label={t("announcements.editor.body")} desc={t("announcements.editor.bodyDesc")} control={<TextArea
            aria-label={t("announcements.editor.body")} value={text.body} onChange={(body) => updateText({ body })}
            rows={6} maxLength={BODY_MAX} disabled={Boolean(busy)} />} />
          <Field label={t("announcements.editor.link")} error={shown("link")} control={<TextInput aria-label={t("announcements.editor.link")}
            value={draft.actionUrl} onChange={(actionUrl) => update({ actionUrl })} onBlur={() => see("link")} placeholder="https://" maxLength={2000}
            invalid={Boolean(shown("link"))} disabled={Boolean(busy)} />} />
          {draft.actionUrl.trim() ? <Field label={t("announcements.editor.linkLabel")} control={<TextInput
            aria-label={t("announcements.editor.linkLabel")} value={text.actionLabel ?? ""} onChange={(actionLabel) => updateText({ actionLabel })}
            placeholder={t("announcements.openLink")} maxLength={LABEL_MAX} disabled={Boolean(busy)} />} /> : null}
        </div>
      </Group>
      <Group>
        <div className="space-y-4 py-4">
          <Field label={t("announcements.editor.level")} control={<SegmentControl<AnnouncementLevel> value={draft.level}
            onChange={(level) => update({ level })}
            options={[
              { id: "notice", label: t("announcements.editor.notice"), disabled: Boolean(busy) },
              { id: "important", label: t("announcements.editor.importantLevel"), disabled: Boolean(busy) },
            ]} />}
            desc={t(draft.level === "notice" ? "announcements.editor.noticeDesc" : "announcements.editor.importantDesc")} />
          <Field label={t("announcements.editor.products")} control={<div className="flex flex-wrap gap-x-5 gap-y-2">
            {ANNOUNCEMENT_PRODUCTS.map((p) => {
              const checked = draft.products.includes(p.id);
              return <Toggle key={p.id} label={p.name} checked={checked}
                disabled={Boolean(draft.id) || Boolean(busy) || (checked && single)} onChange={(on) => toggleProduct(p.id, on)} />;
            })}
          </div>} />
          <Field label={t("announcements.editor.versions")} error={shown("versions")}
            desc={t(single ? "announcements.editor.versionsDesc" : "announcements.editor.versionsBoth")}
            control={<div className="flex flex-wrap items-center gap-2"
              onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) see("versions"); }}>
              <TextInput aria-label={t("announcements.editor.minVersion")} placeholder={t("announcements.editor.minVersion")} fit
                value={draft.minVersion} onChange={(minVersion) => update({ minVersion })} maxLength={20}
                invalid={versionInvalid(min)} disabled={!single || Boolean(busy)} />
              <TextInput aria-label={t("announcements.editor.maxVersion")} placeholder={t("announcements.editor.maxVersion")} fit
                value={draft.maxVersion} onChange={(maxVersion) => update({ maxVersion })} maxLength={20}
                invalid={versionInvalid(max)} disabled={!single || Boolean(busy)} />
            </div>} />
          <Field label={t("announcements.editor.days")} error={shown("days")} control={<div className="flex flex-wrap items-center gap-2">
            <DayField label={t("announcements.editor.start")} empty={t("announcements.editor.startNow")} value={draft.startDay}
              onChange={(startDay) => { update({ startDay }); see("days"); }} disabled={Boolean(busy)} />
            <DayField label={t("announcements.editor.end")} empty={t("announcements.editor.noEnd")} value={draft.endDay}
              onChange={(endDay) => { update({ endDay }); see("days"); }} disabled={Boolean(busy)} />
          </div>} />
        </div>
      </Group>
      <div className="flex flex-wrap items-center gap-2">
        <Btn primary busy={busy === "save"} disabled={Boolean(busy) || (attempted && blocked)} onClick={() => void save()}>
          {t(draft.id ? "announcements.editor.save" : "announcements.editor.publish")}
        </Btn>
        <Btn disabled={!hasTitle} on={previewing}
          onClick={() => setPreview(draft.level === "important" ? "dialog" : preview === "notice" ? undefined : "notice")}>
          {t("announcements.editor.preview")}
        </Btn>
        {changed || draft.id ? <Btn text disabled={Boolean(busy)} onClick={() => replace(null)}>{t("announcements.editor.discard")}</Btn> : null}
      </div>
      {previewing ? <div className="-mx-[30px] max-[1020px]:-mx-[22px] max-[720px]:-mx-4">
        <AnnouncementNudge item={sample} locale={locale}
          onDismiss={() => setPreview(undefined)} onDetail={() => setPreview("dialog")} />
      </div> : null}
    </div>

    <div className="flex flex-wrap items-center gap-3">
      <SegmentControl<string> value={product} onChange={setProduct}
        options={ANNOUNCEMENT_PRODUCTS.map((p) => ({ id: p.id, label: p.name }))} />
      <span className="ml-auto"><Btn text onClick={list.refresh}>{t("s.38108eaa1d")}</Btn></span>
    </div>
    {list.shown ? <Group>
      <div className="divide-y divide-[var(--hairline)]">
        {list.items.map((item) => <Row key={item.id} item={item} locale={uiLocale} editing={draft.id === item.id} busy={Boolean(busy)}
          onView={() => setViewing(item)}
          onEdit={() => replace(draftOf(item, false))}
          onCopy={() => replace(draftOf(item, true))}
          onWithdraw={() => setWithdrawing(item)} />)}
        {!list.items.length ? <p className="py-3 m-0 text-[13px] text-[var(--help)]">{t("announcements.editor.none")}</p> : null}
      </div>
    </Group> : null}
    {(list.shown?.data.totalPages ?? 1) > 1 ? <Pager page={list.shown?.page ?? 1} pages={list.shown?.data.totalPages ?? 1} onChange={list.setPage} /> : null}

    <AnnouncementDialog item={dialogItem} locale={viewing ? uiLocale : locale}
      onClose={() => { if (viewing) setViewing(null); else setPreview(undefined); }} />
    <ConfirmDialog open={Boolean(withdrawing)} title={t("announcements.editor.withdraw")}
      text={t("announcements.editor.withdrawText", { title: withdrawing ? announcementText(withdrawing, uiLocale).title : "" })}
      danger busy={busy === "withdraw"} confirm={t("announcements.editor.withdraw")}
      onClose={() => setWithdrawing(undefined)} onConfirm={() => { if (withdrawing) void withdraw(withdrawing); }} />
    <ConfirmDialog open={replacing !== undefined} title={t("announcements.editor.discard")}
      text={t("announcements.editor.discardText")} danger busy={false} confirm={t("announcements.editor.discard")}
      onClose={() => setReplacing(undefined)}
      onConfirm={() => { if (replacing) load(replacing); else reset(); setReplacing(undefined); }} />
  </div>;
}

function Row({ item, locale, editing, busy, onView, onEdit, onCopy, onWithdraw }: {
  item: AdminAnnouncement;
  locale: LocaleCode;
  editing: boolean;
  busy: boolean;
  onView: () => void;
  onEdit: () => void;
  onCopy: () => void;
  onWithdraw: () => void;
}) {
  const { t } = useI18n();
  const live = item.state === "published" && item.status !== "expired";
  const title = announcementText(item, locale).title;
  const range = [
    item.minVersion ? t("announcements.editor.fromVersion", { v: item.minVersion }) : "",
    item.maxVersion ? t("announcements.editor.toVersion", { v: item.maxVersion }) : "",
  ].filter(Boolean);
  return <div className="py-3 text-[13px]">
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <strong className="min-w-0 flex-1 truncate" title={title}>{title}</strong>
      {editing ? <Tag tone="accent">{t("announcements.editor.editingTag")}</Tag> : null}
      {item.level === "important" ? <Tag tone="warn">{t("announcements.important")}</Tag> : null}
      <Tag tone={STATUS_TONE[item.status]}>{t(`announcements.status.${item.status}`)}</Tag>
    </div>
    <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11.5px] text-[var(--meta)]">
      <span>{item.endsAt
        ? t("announcements.editor.period", { from: announcementDate(item.startsAt), to: announcementDate(item.endsAt) })
        : t("announcements.editor.since", { from: announcementDate(item.startsAt) })}</span>
      {range.length ? <span>{range.join(t("announcements.editor.listSeparator"))}</span> : null}
      <span className="ml-auto flex gap-1">
        <Btn text onClick={onView}>{t("announcements.editor.view")}</Btn>
        {live ? <Btn text disabled={busy} onClick={onEdit}>{t("announcements.editor.edit")}</Btn> : null}
        <Btn text disabled={busy} onClick={onCopy}>{t("announcements.editor.copy")}</Btn>
        {live ? <Btn text danger disabled={busy} onClick={onWithdraw}>{t("announcements.editor.withdraw")}</Btn> : null}
      </span>
    </div>
  </div>;
}

/** A day button that opens a month calendar; the empty state has its own label. */
function DayField({ label, empty, value, onChange, disabled }: {
  label: string;
  empty: string;
  value: string | null;
  onChange: (day: string | null) => void;
  disabled: boolean;
}) {
  const { t } = useI18n();
  const [pop, setPop] = useState<{ anchor: Anchor; trigger: HTMLElement } | null>(null);
  const presence = usePresence(Boolean(pop));
  const popShown = useLatest(pop);
  const pick = (day: string | null) => {
    onChange(day);
    setPop(null);
  };
  return <>
    <Btn disabled={disabled} on={Boolean(pop)}
      onClick={(event) => setPop(pop ? null : { anchor: anchorOf(event.currentTarget), trigger: event.currentTarget })}>
      {t("announcements.editor.dayValue", { label, value: value ?? empty })}
    </Btn>
    {presence.mounted && popShown ? <Popover anchor={popShown.anchor} trigger={popShown.trigger} leaving={!pop}
      label={label} onClose={() => setPop(null)}>
      <Calendar value={value} onChange={pick} />
      {value ? <div className="px-3 pb-3 flex justify-end">
        <Btn text onClick={() => pick(null)}>{t("announcements.editor.clearDay")}</Btn>
      </div> : null}
    </Popover> : null}
  </>;
}
