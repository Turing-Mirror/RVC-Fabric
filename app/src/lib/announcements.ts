import { invoke } from "./invoke";
import type { LocaleCode } from "../i18n/types";

export type AnnouncementLevel = "notice" | "important";

export type AnnouncementText = {
  title: string;
  body: string;
  actionLabel?: string;
};

/** One announcement as the Community service returns it. */
export type Announcement = {
  id: string;
  productId: string;
  level: AnnouncementLevel;
  minVersion: string | null;
  maxVersion: string | null;
  startsAt: string;
  endsAt: string | null;
  actionUrl: string | null;
  content: Partial<Record<LocaleCode, AnnouncementText>>;
  createdAt: string;
  updatedAt: string;
};

export type AnnouncementFeed = {
  /** Live announcements for this version, already filtered by the shell. */
  items: Announcement[];
  /** Ids this install has already shown. */
  seen: string[];
};

export const EMPTY_ANNOUNCEMENTS: AnnouncementFeed = { items: [], seen: [] };

function isTauri(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

export async function fetchAnnouncements(): Promise<AnnouncementFeed> {
  if (!isTauri()) return EMPTY_ANNOUNCEMENTS;
  return invoke<AnnouncementFeed>("announcements_fetch");
}

export async function markAnnouncementSeen(id: string): Promise<void> {
  if (!isTauri()) return;
  await invoke("announcements_mark_seen", { id });
}

/**
 * The publisher writes Chinese; other languages are optional.
 * Traditional Chinese falls back to Simplified Chinese, every other language
 * to English first and then to Simplified Chinese.
 */
export function announcementText(item: Announcement, locale: LocaleCode): AnnouncementText {
  const chain: LocaleCode[] = locale === "zh-TW" ? ["zh-TW", "zh-CN"] : [locale, "en-US", "zh-CN"];
  for (const code of chain) {
    const text = item.content[code];
    if (text?.title.trim()) return text;
  }
  return { title: "", body: "" };
}

/** Important first, then the newest. */
export function sortAnnouncements(items: Announcement[]): Announcement[] {
  return [...items].sort((a, b) => {
    if (a.level !== b.level) return a.level === "important" ? -1 : 1;
    return Date.parse(b.startsAt) - Date.parse(a.startsAt);
  });
}

/** Body paragraphs are separated by blank lines. */
export function paragraphs(body: string): string[] {
  return body
    .split(/\n\s*\n/)
    .map((part) => part.trim())
    .filter(Boolean);
}

/** `2026-12-12T08:00:00.000Z` → `2026-12-12` in local time. */
export function announcementDate(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** The apps an announcement can be published to. Product names are not translated. */
export const ANNOUNCEMENT_PRODUCTS = [
  { id: "com.turingmirror.rvcfabric", name: "RVC Fabric" },
  { id: "com.turingmirror.gpt-sovits-fabric", name: "GPT-SoVITS Fabric" },
] as const;

/** This app. */
export const OWN_PRODUCT = "com.turingmirror.rvcfabric";

export type AnnouncementStatus = "scheduled" | "active" | "expired" | "withdrawn";

/** What the announcer sees: every announcement of a product, with its state. */
export type AdminAnnouncement = Announcement & {
  state: "published" | "withdrawn";
  status: AnnouncementStatus;
};

/** The version format the Community service accepts: three numbers. */
export const VERSION_PATTERN = /^\d+\.\d+\.\d+$/;

export function compareVersions(a: string, b: string): number {
  const x = a.split(".").map(Number);
  const y = b.split(".").map(Number);
  for (let i = 0; i < 3; i++) {
    if (x[i] !== y[i]) return x[i] < y[i] ? -1 : 1;
  }
  return 0;
}
