import { expect, it } from "vitest";
import { announcementText, compareVersions, paragraphs, sortAnnouncements, type Announcement } from "./announcements";

const base: Announcement = {
  id: "a",
  productId: "com.turingmirror.rvcfabric",
  level: "notice",
  minVersion: null,
  maxVersion: null,
  startsAt: "2026-12-01T00:00:00.000Z",
  endsAt: null,
  actionUrl: null,
  content: { "zh-CN": { title: "中文", body: "" } },
  createdAt: "2026-12-01T00:00:00.000Z",
  updatedAt: "2026-12-01T00:00:00.000Z",
};

it("falls back from Traditional Chinese to Simplified Chinese and from other languages to English first", () => {
  const both = { ...base, content: { "zh-CN": { title: "中文", body: "" }, "en-US": { title: "English", body: "" } } };
  expect(announcementText(both, "zh-TW").title).toBe("中文");
  expect(announcementText(both, "ja-JP").title).toBe("English");
  expect(announcementText(base, "ja-JP").title).toBe("中文");
  const blankEnglish = { ...base, content: { ...base.content, "en-US": { title: "  ", body: "x" } } };
  expect(announcementText(blankEnglish, "fr-FR").title).toBe("中文");
});

it("puts important announcements first, then the newest", () => {
  const older = { ...base, id: "older", startsAt: "2026-11-01T00:00:00.000Z" };
  const newer = { ...base, id: "newer", startsAt: "2026-12-05T00:00:00.000Z" };
  const important = { ...base, id: "important", level: "important" as const, startsAt: "2026-10-01T00:00:00.000Z" };
  expect(sortAnnouncements([older, newer, important]).map((item) => item.id)).toEqual(["important", "newer", "older"]);
});

it("splits the body on blank lines and keeps single line breaks inside a paragraph", () => {
  expect(paragraphs("第一段\n第二行\n\n  \n第二段\n")).toEqual(["第一段\n第二行", "第二段"]);
});

it("compares three-part versions numerically", () => {
  expect(compareVersions("1.9.10", "1.9.4")).toBe(1);
  expect(compareVersions("1.9.4", "1.9.4")).toBe(0);
  expect(compareVersions("1.8.9", "1.9.0")).toBe(-1);
});
