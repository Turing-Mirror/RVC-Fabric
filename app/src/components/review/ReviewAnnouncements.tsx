import { useState } from "react";
import { Calendar, ConfirmDialog, Field, Group, SegmentControl, Select, Tag, TextArea, TextInput, Toggle, dayKey, useAnchoredPop, useNotify } from "trm-ui";
import { useI18n } from "../../i18n";
import { LOCALES, type LocaleCode } from "../../i18n/types";
import { admin } from "../../lib/communityReview";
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
});

function draftOf(item: AdminAnnouncement, copy: boolean): Draft {
  return {
    id: copy ? null : item.id,
    level: item.level,
    products: [item.productId],
    content: item.content,
    actionUrl: item.actionUrl ?? "",
    minVersion: item.minVersion ?? "",
    maxVersion: item.maxVersion ?? "",
    startDay: copy ? null : dayKey(item.startsAt),
    endDay: item.endsAt ? dayKey(item.endsAt) : null,
  };
}

const startOfDay = (day: string) => new Date(`${day}T00:00:00`).toISOString();
const endOfDay = (day: string) => new Date(`${day}T23:59:59`).toISOString();

/** Locales with a title; empty ones are left out of the request. */
function filledContent(content: Draft["content"]) {
  return Object.fromEntries(
    Object.entries(content)
      .filter(([, text]) => text?.title.trim())
      .map(([code, text]) => [code, {
        title: text!.title.trim(),
        body: text!.body.trim(),
        ...(text!.actionLabel?.trim() ? { actionLabel: text!.actionLabel.trim() } : {}),
      }]),
  );
}

/** The first problem in the draft, as a translation key; empty when it can be published. */
function problem(draft: Draft): string {
  if (!draft.content["zh-CN"]?.title.trim()) return "announcements.editor.needTitle";
  const url = draft.actionUrl.trim();
  if (url && !/^https:\/\/[^\s/]+/.test(url)) return "announcements.editor.badUrl";
  const min = draft.minVersion.trim();
  const max = draft.maxVersion.trim();
  if ((min && !VERSION_PATTERN.test(min)) || (max && !VERSION_PATTERN.test(max))) return "announcements.editor.badVersion";
  if (min && max && compareVersions(min, max) > 0) return "announcements.editor.versionOrder";
  if (draft.startDay && draft.endDay && draft.endDay < draft.startDay) return "announcements.editor.dayOrder";
  return "";
}

/** The request body shared by publishing and editing. */
function payload(draft: Draft) {
  const single = draft.products.length === 1;
  return {
    level: draft.level,
    content: filledContent(draft.content),
    actionUrl: draft.actionUrl.trim() || null,
    minVersion: single ? draft.minVersion.trim() || null : null,
    maxVersion: single ? draft.maxVersion.trim() || null : null,
    startsAt: draft.startDay ? startOfDay(draft.startDay) : null,
    endsAt: draft.endDay ? endOfDay(draft.endDay) : null,
  };
}

/** What the draft looks like to a user, in the language being edited. */
function previewOf(draft: Draft, locale: LocaleCode): Announcement {
  const now = new Date().toISOString();
  return {
    id: "preview",
    productId: draft.products[0] ?? OWN_PRODUCT,
    level: draft.level,
    minVersion: null,
    maxVersion: null,
    startsAt: draft.startDay ? startOfDay(draft.startDay) : now,
    endsAt: null,
    actionUrl: draft.actionUrl.trim() || null,
    content: { [locale]: draft.content[locale] ?? draft.content["zh-CN"] ?? { title: "", body: "" } },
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

/** Publish, edit and withdraw announcements. Only accounts with the announcer role see this area. */
export function ReviewAnnouncements() {
  const { t, locale: uiLocale } = useI18n();
  const { tip } = useNotify();
  const fail = useCommunityError();
  const [draft, setDraft] = useState<Draft>(emptyDraft);
  const [locale, setLocale] = useState<LocaleCode>("zh-CN");
  const [preview, setPreview] = useState<"notice" | "dialog">();
  const [busy, setBusy] = useState<"save" | "withdraw">();
  const [withdrawing, setWithdrawing] = useState<AdminAnnouncement>();
  const [product, setProduct] = useState<string>(OWN_PRODUCT);
  const list = useReviewPage<AdminAnnouncement>("announcements", product, { productId: product });

  const text = draft.content[locale] ?? { title: "", body: "" };
  const single = draft.products.length === 1;
  const issue = problem(draft);
  const filled = LOCALES.filter((l) => draft.content[l.id]?.title.trim()).map((l) => t(l.labelKey));
  const update = (next: Partial<Draft>) => {
    setDraft((current) => ({ ...current, ...next }));
    setPreview(undefined);
  };
  const updateText = (next: Partial<AnnouncementText>) =>
    update({ content: { ...draft.content, [locale]: { ...text, ...next } } });
  const toggleProduct = (id: string, on: boolean) => {
    const products = on ? [...draft.products, id] : draft.products.filter((p) => p !== id);
    if (products.length) update({ products, ...(products.length > 1 ? { minVersion: "", maxVersion: "" } : {}) });
  };
  const reset = () => {
    setDraft(emptyDraft());
    setLocale("zh-CN");
    setPreview(undefined);
  };

  async function save() {
    setBusy("save");
    try {
      if (draft.id) {
        await admin("PUT", ["announcements", draft.id], { body: payload(draft) });
      } else {
        // One app per request; the second app is only tried after the first succeeds.
        for (const productId of draft.products) {
          await admin("POST", ["announcements"], { body: { productId, ...payload(draft) } });
        }
      }
      tip(t(draft.id ? "announcements.editor.saved" : "announcements.editor.published"));
      reset();
      list.refresh();
    } catch (error) {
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
    } catch (error) {
      fail(error);
    } finally {
      setBusy(undefined);
    }
  }

  const sample = previewOf(draft, locale);
  return <div className="max-w-[var(--page-w-read)] space-y-6">
    <Group>
      <div className="space-y-4 py-4">
        {draft.id ? <p className="m-0 text-[13px] text-[var(--help)]">{t("announcements.editor.editing")}</p> : null}
        <Field label={t("announcements.editor.level")} control={<SegmentControl<AnnouncementLevel> value={draft.level}
          onChange={(level) => update({ level })}
          options={[
            { id: "notice", label: t("announcements.editor.notice") },
            { id: "important", label: t("announcements.editor.importantLevel") },
          ]} />}
          desc={t(draft.level === "notice" ? "announcements.editor.noticeDesc" : "announcements.editor.importantDesc")} />
        <Field label={t("announcements.editor.products")} control={<div className="flex flex-wrap gap-x-5 gap-y-2">
          {ANNOUNCEMENT_PRODUCTS.map((p) => <Toggle key={p.id} label={p.name} checked={draft.products.includes(p.id)}
            disabled={Boolean(draft.id) || Boolean(busy)} onChange={(on) => toggleProduct(p.id, on)} />)}
        </div>} />
        <Field label={t("announcements.editor.language")}
          note={filled.length ? t("announcements.editor.filled", { list: filled.join(t("announcements.editor.listSeparator")) }) : undefined}
          control={<Select value={locale} onChange={(code) => { setLocale(code as LocaleCode); setPreview(undefined); }}
            ariaLabel={t("announcements.editor.language")}
            options={LOCALES.map((l) => ({ id: l.id, label: t(l.labelKey) }))} />} />
        <Field label={t("announcements.editor.title")} control={<TextInput aria-label={t("announcements.editor.title")}
          value={text.title} onChange={(title) => updateText({ title })} maxLength={TITLE_MAX} disabled={Boolean(busy)} />} />
        <Field label={t("announcements.editor.body")} desc={t("announcements.editor.bodyDesc")} control={<TextArea
          aria-label={t("announcements.editor.body")} value={text.body} onChange={(body) => updateText({ body })}
          rows={6} maxLength={BODY_MAX} disabled={Boolean(busy)} />} />
        <Field label={t("announcements.editor.link")} control={<TextInput aria-label={t("announcements.editor.link")}
          value={draft.actionUrl} onChange={(actionUrl) => update({ actionUrl })} placeholder="https://" maxLength={2000} disabled={Boolean(busy)} />} />
        {draft.actionUrl.trim() ? <Field label={t("announcements.editor.linkLabel")} control={<TextInput
          aria-label={t("announcements.editor.linkLabel")} value={text.actionLabel ?? ""} onChange={(actionLabel) => updateText({ actionLabel })}
          placeholder={t("announcements.openLink")} maxLength={LABEL_MAX} disabled={Boolean(busy)} />} /> : null}
        <Field label={t("announcements.editor.versions")}
          desc={t(single ? "announcements.editor.versionsDesc" : "announcements.editor.versionsBoth")}
          control={<div className="flex flex-wrap items-center gap-2">
            <TextInput aria-label={t("announcements.editor.minVersion")} placeholder={t("announcements.editor.minVersion")} fit
              value={draft.minVersion} onChange={(minVersion) => update({ minVersion })} maxLength={20} disabled={!single || Boolean(busy)} />
            <TextInput aria-label={t("announcements.editor.maxVersion")} placeholder={t("announcements.editor.maxVersion")} fit
              value={draft.maxVersion} onChange={(maxVersion) => update({ maxVersion })} maxLength={20} disabled={!single || Boolean(busy)} />
          </div>} />
        <Field label={t("announcements.editor.days")} control={<div className="flex flex-wrap items-center gap-2">
          <DayField label={t("announcements.editor.start")} empty={t("announcements.editor.startNow")} value={draft.startDay}
            onChange={(startDay) => update({ startDay })} disabled={Boolean(busy)} />
          <DayField label={t("announcements.editor.end")} empty={t("announcements.editor.noEnd")} value={draft.endDay}
            onChange={(endDay) => update({ endDay })} disabled={Boolean(busy)} />
        </div>} />
        {issue && (text.title || draft.content["zh-CN"]) ? <p className="m-0 text-[12.5px] text-[var(--warn-ink)]">{t(issue)}</p> : null}
        <div className="flex flex-wrap items-center gap-2">
          <Btn primary busy={busy === "save"} disabled={Boolean(busy) || Boolean(issue)} onClick={() => void save()}>
            {t(draft.id ? "announcements.editor.save" : "announcements.editor.publish")}
          </Btn>
          <Btn disabled={!text.title.trim() && !draft.content["zh-CN"]?.title.trim()}
            onClick={() => setPreview(draft.level === "important" ? "dialog" : preview === "notice" ? undefined : "notice")}>
            {t("announcements.editor.preview")}
          </Btn>
          {draft.id || draft.content["zh-CN"] ? <Btn text disabled={Boolean(busy)} onClick={reset}>{t("announcements.editor.discard")}</Btn> : null}
        </div>
        {preview === "notice" ? <div className="-mx-[30px] max-[720px]:-mx-4">
          <AnnouncementNudge item={sample} onDismiss={() => setPreview(undefined)} onDetail={() => setPreview("dialog")} />
        </div> : null}
      </div>
    </Group>

    <div className="flex flex-wrap items-center gap-3">
      <SegmentControl<string> value={product} onChange={setProduct}
        options={ANNOUNCEMENT_PRODUCTS.map((p) => ({ id: p.id, label: p.name }))} />
      <span className="ml-auto"><Btn text onClick={list.refresh}>{t("s.38108eaa1d")}</Btn></span>
    </div>
    {list.shown ? <Group>
      <div className="divide-y divide-[var(--hairline)]">
        {list.items.map((item) => <Row key={item.id} item={item} locale={uiLocale}
          onEdit={() => { setDraft(draftOf(item, false)); setLocale("zh-CN"); setPreview(undefined); }}
          onCopy={() => { setDraft(draftOf(item, true)); setLocale("zh-CN"); setPreview(undefined); }}
          onWithdraw={() => setWithdrawing(item)} />)}
        {!list.items.length ? <p className="py-3 m-0 text-[13px] text-[var(--help)]">{t("announcements.editor.none")}</p> : null}
      </div>
    </Group> : null}
    {(list.shown?.data.totalPages ?? 1) > 1 ? <Pager page={list.shown?.page ?? 1} pages={list.shown?.data.totalPages ?? 1} onChange={list.setPage} /> : null}

    <AnnouncementDialog item={preview === "dialog" ? sample : null} onClose={() => setPreview(undefined)} />
    <ConfirmDialog open={Boolean(withdrawing)} title={t("announcements.editor.withdraw")}
      text={t("announcements.editor.withdrawText", { title: withdrawing ? announcementText(withdrawing, "zh-CN").title : "" })}
      danger busy={busy === "withdraw"} confirm={t("announcements.editor.withdraw")}
      onClose={() => setWithdrawing(undefined)} onConfirm={() => { if (withdrawing) void withdraw(withdrawing); }} />
  </div>;
}

function Row({ item, locale, onEdit, onCopy, onWithdraw }: {
  item: AdminAnnouncement;
  locale: LocaleCode;
  onEdit: () => void;
  onCopy: () => void;
  onWithdraw: () => void;
}) {
  const { t } = useI18n();
  const live = item.state === "published" && item.status !== "expired";
  const range = [
    item.minVersion ? t("announcements.editor.fromVersion", { v: item.minVersion }) : "",
    item.maxVersion ? t("announcements.editor.toVersion", { v: item.maxVersion }) : "",
  ].filter(Boolean);
  return <div className="py-3 text-[13px]">
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <strong className="min-w-0 flex-1 truncate">{announcementText(item, locale).title}</strong>
      {item.level === "important" ? <Tag tone="warn">{t("announcements.important")}</Tag> : null}
      <Tag tone={STATUS_TONE[item.status]}>{t(`announcements.status.${item.status}`)}</Tag>
    </div>
    <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11.5px] text-[var(--meta)]">
      <span>{item.endsAt
        ? t("announcements.editor.period", { from: announcementDate(item.startsAt), to: announcementDate(item.endsAt) })
        : t("announcements.editor.since", { from: announcementDate(item.startsAt) })}</span>
      {range.length ? <span>{range.join(t("announcements.editor.listSeparator"))}</span> : null}
      <span className="ml-auto flex gap-1">
        {live ? <Btn text onClick={onEdit}>{t("announcements.editor.edit")}</Btn> : null}
        <Btn text onClick={onCopy}>{t("announcements.editor.copy")}</Btn>
        {live ? <Btn text danger onClick={onWithdraw}>{t("announcements.editor.withdraw")}</Btn> : null}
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
  const pop = useAnchoredPop();
  return <div ref={pop.box} className="relative inline-flex items-center gap-1">
    <Btn disabled={disabled} onClick={() => pop.setOpen(!pop.open)}>
      {`${label}：${value ?? empty}`}
    </Btn>
    {pop.mounted ? <div className={`absolute left-0 top-full mt-1.5 z-10 rounded-[var(--r)] bg-[var(--surface)] shadow-[var(--pop-shadow)] ${pop.leaving ? "pop-out" : "pop-in"}`}>
      <Calendar value={value} onChange={(day) => { onChange(day); pop.setOpen(false); }} />
      {value ? <div className="px-3 pb-3 flex justify-end">
        <Btn text onClick={() => { onChange(null); pop.setOpen(false); }}>{t("announcements.editor.clearDay")}</Btn>
      </div> : null}
    </div> : null}
  </div>;
}
