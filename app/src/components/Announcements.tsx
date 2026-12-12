import { useLayoutEffect, useRef, useState } from "react";
import { Modal, Tag, useLatest } from "trm-ui";
import { Btn } from "./ui";
import { Nudge } from "./Nudge";
import { useI18n } from "../i18n";
import { openExternal } from "../lib/external";
import {
  announcementDate,
  announcementText,
  paragraphs,
  type Announcement,
} from "../lib/announcements";

function useText(item: Announcement) {
  const { locale } = useI18n();
  return announcementText(item, locale);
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
    <div className={`text-[13px] text-[var(--ink-muted)] leading-relaxed space-y-2 ${className}`}>
      {paragraphs(text).map((part, i) => (
        <p key={i} className="m-0 whitespace-pre-line [overflow-wrap:anywhere]">{part}</p>
      ))}
    </div>
  );
}

function LinkButton({ item, primary = false }: { item: Announcement; primary?: boolean }) {
  const { t } = useI18n();
  const text = useText(item);
  if (!item.actionUrl) return null;
  const url = item.actionUrl;
  return (
    <Btn primary={primary} onClick={() => void openExternal(url)}>
      {text.actionLabel?.trim() || t("announcements.openLink")}
    </Btn>
  );
}

/** The whole announcement in a dialog: important ones at startup, others from "查看详情". */
export function AnnouncementDialog({ item, onClose }: { item: Announcement | null; onClose: () => void }) {
  const { t, locale } = useI18n();
  // Keep the content while the dialog plays its closing animation.
  const shown = useLatest(item);
  const text = shown ? announcementText(shown, locale) : null;
  return (
    <Modal open={Boolean(item)} onClose={onClose} label={text?.title ?? ""} width={480}>
      {shown && text ? (
        <div className="p-6" inert={!item}>
          <h2 className="m-0 text-[15px] font-semibold text-[var(--ink)] [overflow-wrap:anywhere]">{text.title}</h2>
          <div className="mt-2">
            <Meta item={shown} />
          </div>
          {text.body ? <Body text={text.body} className="mt-4" /> : null}
          <div className="mt-6 flex justify-end gap-2 flex-wrap">
            <LinkButton item={shown} />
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
  onDismiss,
  onDetail,
}: {
  item: Announcement;
  onDismiss: () => void;
  onDetail: () => void;
}) {
  const { t } = useI18n();
  const text = useText(item);
  const bodyRef = useRef<HTMLDivElement>(null);
  const [clipped, setClipped] = useState(false);
  useLayoutEffect(() => {
    const el = bodyRef.current;
    if (!el) return;
    const measure = () => setClipped(el.scrollHeight > el.clientHeight + 1);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [text.body]);
  return (
    <Nudge
      title={text.title}
      actions={
        <>
          <Btn onClick={onDismiss}>{t("announcements.gotIt")}</Btn>
          {clipped ? (
            <Btn primary onClick={onDetail}>{t("announcements.detail")}</Btn>
          ) : (
            <LinkButton item={item} primary />
          )}
        </>
      }
    >
      <div ref={bodyRef} className="line-clamp-2 whitespace-pre-line [overflow-wrap:anywhere]">
        {paragraphs(text.body).join("\n")}
      </div>
    </Nudge>
  );
}

/** One row of the community page list: everything inline, nothing to open. */
export function AnnouncementRow({ item }: { item: Announcement }) {
  const text = useText(item);
  return (
    <div className="py-3">
      <div className="flex items-center gap-x-2.5 gap-y-1 flex-wrap">
        <span className="text-[15px] font-semibold [overflow-wrap:anywhere]">{text.title}</span>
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
