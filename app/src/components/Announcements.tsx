import { useLayoutEffect, useRef, useState } from "react";
import { Modal, Tag, useLatest, useNotify } from "trm-ui";
import { Btn } from "./ui";
import { Nudge } from "./Nudge";
import { useI18n } from "../i18n";
import type { LocaleCode } from "../i18n/types";
import { openExternal } from "../lib/external";
import {
  announcementDate,
  announcementText,
  paragraphs,
  type Announcement,
} from "../lib/announcements";

/** The text in `locale`, or in the interface language. */
function useText(item: Announcement, locale?: LocaleCode) {
  const { locale: uiLocale } = useI18n();
  return announcementText(item, locale ?? uiLocale);
}

/** The level mark and the date, on one line under or beside the title. */
function Meta({ item }: { item: Announcement }) {
  const { t } = useI18n();
  return (
    <span className="inline-flex items-center gap-2.5">
      {item.level === "important" ? <Tag tone="warn">{t("announcements.important")}</Tag> : null}
      <span className="text-[12.5px] text-[var(--meta)] leading-none">{announcementDate(item.startsAt)}</span>
    </span>
  );
}

function Body({ text, className = "" }: { text: string; className?: string }) {
  return (
    <div className={`text-[13px] text-[var(--ink-muted)] leading-relaxed space-y-2 select-text ${className}`}>
      {paragraphs(text).map((part, i) => (
        <p key={i} className="m-0 whitespace-pre-line [overflow-wrap:anywhere]">{part}</p>
      ))}
    </div>
  );
}

function LinkButton({ item, locale, primary = false, onOpened }: {
  item: Announcement;
  locale?: LocaleCode;
  primary?: boolean;
  onOpened?: () => void;
}) {
  const { t } = useI18n();
  const { tip } = useNotify();
  const text = useText(item, locale);
  if (!item.actionUrl) return null;
  const url = item.actionUrl;
  return (
    <Btn primary={primary} onClick={() => {
      openExternal(url).then(() => onOpened?.(), () => tip(t("community.linkFailed")));
    }}>
      {text.actionLabel?.trim() || t("announcements.openLink")}
    </Btn>
  );
}

/** The whole announcement in a dialog: important ones at startup, others from "查看详情". */
export function AnnouncementDialog({ item, locale, onClose }: {
  item: Announcement | null;
  /** The language to show; defaults to the interface language. */
  locale?: LocaleCode;
  onClose: () => void;
}) {
  const { t, locale: uiLocale } = useI18n();
  // Keep the content while the dialog plays its closing animation.
  const shown = useLatest(item);
  const text = shown ? announcementText(shown, locale ?? uiLocale) : null;
  return (
    <Modal open={Boolean(item)} onClose={onClose} label={text?.title ?? ""} width={480}>
      {shown && text ? (
        <div className="p-6" inert={!item}>
          <h2 className="m-0 text-[15px] font-semibold text-[var(--ink)] select-text [overflow-wrap:anywhere]">{text.title}</h2>
          <div className="mt-2">
            <Meta item={shown} />
          </div>
          {text.body ? (
            <div className="mt-4 max-h-[min(55vh,480px)] overflow-y-auto">
              <Body text={text.body} />
            </div>
          ) : null}
          <div className="mt-6 flex justify-end gap-2 flex-wrap">
            <LinkButton item={shown} locale={locale} />
            <Btn primary onClick={onClose}>{t("announcements.gotIt")}</Btn>
          </div>
        </div>
      ) : null}
    </Modal>
  );
}

/**
 * A notice in the bottom bar. The body shows two lines; when it is longer the
 * main button opens the dialog, otherwise it is the link, if there is one.
 */
export function AnnouncementNudge({
  item,
  locale,
  onDismiss,
  onDetail,
}: {
  item: Announcement;
  /** The language to show; defaults to the interface language. */
  locale?: LocaleCode;
  onDismiss: () => void;
  onDetail: () => void;
}) {
  const { t } = useI18n();
  const text = useText(item, locale);
  const bodyRef = useRef<HTMLDivElement>(null);
  const [clipped, setClipped] = useState(false);
  useLayoutEffect(() => {
    const el = bodyRef.current;
    setClipped(false);
    if (!el) return;
    // Once the body overflows it stays "clipped": the narrower detail button
    // would otherwise give the text room back and swap the buttons forever.
    let locked = false;
    const measure = () => {
      if (el.scrollHeight > el.clientHeight + 1) locked = true;
      setClipped(locked);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [text.body, text.actionLabel, item.actionUrl]);
  return (
    <Nudge
      title={text.title}
      actions={
        <>
          <Btn onClick={onDismiss}>{t("announcements.gotIt")}</Btn>
          {clipped ? (
            <Btn primary onClick={onDetail}>{t("announcements.detail")}</Btn>
          ) : (
            <LinkButton item={item} locale={locale} primary onOpened={onDismiss} />
          )}
        </>
      }
    >
      {text.body ? (
        <div ref={bodyRef} className="line-clamp-2 whitespace-pre-line [overflow-wrap:anywhere]">
          {paragraphs(text.body).join("\n")}
        </div>
      ) : null}
    </Nudge>
  );
}

/** One row of the community page list: everything inline, nothing to open. */
export function AnnouncementRow({ item }: { item: Announcement }) {
  const text = useText(item);
  return (
    <div className="py-3">
      <div className="flex items-center gap-x-2.5 gap-y-1 flex-wrap">
        <span className="text-[15px] font-semibold select-text [overflow-wrap:anywhere]">{text.title}</span>
        <Meta item={item} />
      </div>
      {text.body ? <Body text={text.body} className="mt-2" /> : null}
      {item.actionUrl ? (
        <div className="mt-3">
          <LinkButton item={item} />
        </div>
      ) : null}
    </div>
  );
}
