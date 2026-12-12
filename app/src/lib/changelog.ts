import { invoke } from "./invoke";
import { t } from "../i18n/t";

/** One release. Mirrors `release_feed::ChangelogEntry`. */
export type ChangelogEntry = {
  version: string;
  date: string;
  title: string;
  notes: string[];
};

export type ChangelogFeed = {
  changelog: ChangelogEntry[];
  errors: string[];
  app_version: string;
};

export const EMPTY_CHANGELOG: ChangelogFeed = { changelog: [], errors: [], app_version: "" };

function isTauri(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

export async function fetchChangelog(): Promise<ChangelogFeed> {
  if (!isTauri()) return { ...EMPTY_CHANGELOG, errors: [t("s.bea562b0a7")] };
  return invoke<ChangelogFeed>("changelog_fetch");
}

/** `260730` → `2026-07-30`. The feed stores the compact form. */
export function formatDate(yymmdd: string): string {
  if (!/^\d{6}$/.test(yymmdd)) return yymmdd;
  return `20${yymmdd.slice(0, 2)}-${yymmdd.slice(2, 4)}-${yymmdd.slice(4, 6)}`;
}
