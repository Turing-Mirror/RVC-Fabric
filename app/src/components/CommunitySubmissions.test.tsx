// @vitest-environment happy-dom
import { act, type ComponentProps, type ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { NoticeProvider } from "trm-ui";
import { I18nProvider } from "../i18n";
import { ensurePack } from "../i18n/dict";
import { mount, tick, type Mounted } from "../test/dom";
import { newDraft, PUBLICATION_PAGE_SIZE, publicationError, REVIEW_STATES, type ReviewState, type Submission, type SubmissionsOverview } from "../lib/communityPublication";
import { contentFor } from "../lib/diagnostics";
import { loadSubmissions, setSubmissionsAccount, SUBMISSIONS_CACHE_MAX_AGE_MS, useSubmissionsCache } from "../lib/submissionsCache";
import { useCommunityAccount } from "./CommunityActions";
import { CommunitySubmissions } from "./CommunitySubmissions";

const invoke = vi.hoisted(() => vi.fn());
const activity = vi.hoisted(() => ({ active: true }));
vi.mock("@tauri-apps/api/core", () => ({ invoke, convertFileSrc: (path: string) => path }));
vi.mock("trm-ui", async (original) => ({
  ...await original<typeof import("trm-ui")>(),
  usePageActive: () => activity.active,
  usePaneOn: () => true,
}));
vi.mock("./CatalogTransition", () => ({ CatalogTransition: ({ children }: { children: ReactNode }) => <div>{children}</div> }));

const account = "publisher";
const publisher = { signedIn: true, authorId: account, email: "publisher@example.test", displayName: "Publisher", offline: false };
const guest = { ...publisher, signedIn: false, email: null, authorId: null };
function submission(state: ReviewState, id = state + "-1"): Submission {
  return {
    id, state, asset: { title: id, description: "", originalAuthor: "Publisher", publisherRole: "original_author", license: {} },
    version: { label: "v1", files: [] }, updatedAt: "2026-12-03T00:00:00Z", reviews: [],
  };
}
function overview(): SubmissionsOverview {
  return {
    counts: { pending: 1, rejected: 1, published: 1, withdrawn: 1 },
    states: Object.fromEntries(REVIEW_STATES.map(state => [state, { items: [submission(state)], page: 1, totalPages: 1 }])) as SubmissionsOverview["states"],
  };
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}
const requests = (action?: string) => invoke.mock.calls.filter(([command, args]) => command === "community_publication" && (!action || args.request.action === action)).map(([, args]) => args.request);
let mounted: Mounted | undefined;
type CacheOptions = Parameters<typeof useSubmissionsCache>[0];
let options: CacheOptions;
let pendingFrames: string[];
let view: ReturnType<typeof useSubmissionsCache>;
function CacheView({ options }: { options: CacheOptions }) {
  view = useSubmissionsCache(options);
  const titles = view.entry?.items.map(item => item.asset.title).join(",") ?? "";
  if (options.state === "pending") pendingFrames.push(titles);
  return <div>{titles}</div>;
}
async function openCache(patch: Partial<CacheOptions> = {}) {
  options = { account, active: true, state: "pending", page: 1, ...patch };
  mounted = mount(<CacheView options={options} />);
  await tick();
}
async function changeCache(patch: Partial<CacheOptions>) {
  options = { ...options, ...patch };
  await act(async () => mounted!.root.render(<CacheView options={options} />));
}
let props: ComponentProps<typeof CommunitySubmissions>;
const content = () => <I18nProvider><NoticeProvider><CommunitySubmissions {...props} /></NoticeProvider></I18nProvider>;
async function openPage(patch: Partial<typeof props> = {}) {
  const auth = { account: publisher, links: { enabled: true, accountUrl: null }, loading: false, action: undefined, run: vi.fn(async () => {}), permissions: undefined, changeAvatar: vi.fn(async () => true), refreshPermissions: vi.fn(), error: "", setError: vi.fn() };
  props = {
    auth, drafts: [], onBack: vi.fn(), onNew: vi.fn(), onBatch: vi.fn(), onEdit: vi.fn(), onRemove: vi.fn(),
    onRevise: vi.fn(), onView: vi.fn(), onViewModel: vi.fn(), onManage: vi.fn(), onOpenPublished: vi.fn(), ...patch,
  };
  mounted = mount(content());
  await tick();
}
async function renderPage(patch: Partial<typeof props> = {}) {
  props = { ...props, ...patch };
  await act(async () => mounted!.root.render(content()));
}
function button(label: string, scope: ParentNode = mounted!.container) {
  const found = [...scope.querySelectorAll("button")].find(node => node.textContent?.trim() === label);
  if (!found) throw new Error("Missing button: " + label);
  return found;
}
async function click(label: string, scope?: ParentNode) {
  await act(async () => button(label, scope).click());
}

beforeEach(async () => {
  setSubmissionsAccount(null);
  activity.active = true;
  pendingFrames = [];
  Object.assign(window, { __TAURI_INTERNALS__: {} });
  localStorage.setItem("trm.ui.locale", "en-US");
  await ensurePack("en-US");
  invoke.mockReset().mockImplementation(async (command, args) => {
    if (command === "config_get") return { ui_locale: "en-US", ui_locale_picked: true };
    if (command === "community_links") return { enabled: true, accountUrl: null };
    if (command === "community_account_status") return publisher;
    if (command === "community_account_sign_out") return guest;
    const request = args?.request;
    if (request?.action === "overview") return overview();
    if (request?.action === "mine") return { items: [submission(request.state, request.state + "-" + request.page)], page: request.page, totalPages: 3 };
    if (request?.action === "withdraw") return submission("withdrawn", request.id);
    return {};
  });
});
afterEach(() => {
  mounted?.unmount();
  mounted = undefined;
  setSubmissionsAccount(null);
  vi.useRealTimers();
  vi.restoreAllMocks();
  localStorage.removeItem("trm.ui.locale");
  Reflect.deleteProperty(window, "__TAURI_INTERNALS__");
});

it("reuses Pending after Pending to Needs changes to Pending", async () => {
  await openCache();
  await changeCache({ state: "rejected" });
  expect(requests()).toHaveLength(2);
  await changeCache({ state: "pending" });
  expect(mounted!.container.textContent).toBe("pending-1");
  expect(view.busy).toBe(false);
  expect(requests()).toHaveLength(2);
});

it("loads Overview by default and shares all first pages with the tabs", async () => {
  await openPage();
  expect([...mounted!.container.querySelectorAll('.seg button')].map(node => node.textContent?.trim())).toEqual([
    "Overview", "Drafts", "Under review", "Needs changes", "Published", "Withdrawn",
  ]);
  for (const label of ["Under review", "Needs changes", "Withdrawn", "Under review"]) await click(label);
  expect(requests()).toEqual([{ action: "overview", limit: PUBLICATION_PAGE_SIZE, batch: undefined }]);
  expect(mounted!.container.querySelector("article")?.textContent).toContain("pending-1");
});

it("keeps Pending visible when Pending is loaded before a concurrent Overview", async () => {
  await openCache();
  const waiting = deferred<SubmissionsOverview>();
  invoke.mockImplementationOnce(() => waiting.promise);
  pendingFrames = [];
  let request!: Promise<void>;
  act(() => { request = loadSubmissions(account, "overview"); });
  expect(mounted!.container.textContent).toBe("pending-1");
  await changeCache({ state: "overview" });
  await changeCache({ state: "pending" });
  expect(mounted!.container.textContent).toBe("pending-1");
  expect(pendingFrames).not.toContain("");
  await act(async () => { waiting.resolve(overview()); await request; });
  expect(requests("overview")).toHaveLength(1);
  expect(requests("mine")).toHaveLength(1);
});

it("shares concurrent requests and lets a missing first page await Overview", async () => {
  setSubmissionsAccount(account);
  const waiting = deferred<SubmissionsOverview>();
  invoke.mockImplementationOnce(() => waiting.promise);
  const first = loadSubmissions(account, "overview");
  expect(loadSubmissions(account, "overview")).toBe(first);
  expect(loadSubmissions(account, "pending")).toBe(first);
  waiting.resolve(overview());
  await first;
  await openCache();
  expect(view.entry?.items[0].id).toBe("pending-1");
  expect(requests()).toHaveLength(1);
});

it("caches later pages and keeps batches separate", async () => {
  await openCache();
  await changeCache({ page: 2 });
  await changeCache({ page: 1 });
  await changeCache({ page: 2 });
  expect(requests("mine")).toHaveLength(2);
  expect(view.entry?.page).toBe(2);
  await changeCache({ page: 1, batch: "first" });
  await changeCache({ batch: "second" });
  await changeCache({ batch: "first" });
  expect(requests("mine")).toHaveLength(4);
  expect(requests("mine").slice(-2).map(request => request.batch)).toEqual(["first", "second"]);
});

it("retries unavailable only once and shares that retry", async () => {
  vi.useFakeTimers();
  setSubmissionsAccount(account);
  invoke.mockRejectedValueOnce({ code: "unavailable" }).mockRejectedValueOnce({ code: "unavailable" });
  const first = loadSubmissions(account, "overview");
  expect(loadSubmissions(account, "overview")).toBe(first);
  await vi.advanceTimersByTimeAsync(449);
  expect(requests()).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(1);
  await first;
  expect(requests()).toHaveLength(2);
});

it("keeps a late single-state response from replacing a newer Overview first page", async () => {
  const old = deferred<{ items: Submission[]; page: number; totalPages: number }>();
  invoke.mockImplementationOnce(() => old.promise);
  await openCache();
  await act(async () => { await loadSubmissions(account, "overview"); });
  expect(mounted!.container.textContent).toBe("pending-1");
  await act(async () => old.resolve({ items: [submission("pending", "old-pending")], page: 1, totalPages: 1 }));
  expect(mounted!.container.textContent).toBe("pending-1");
  expect(requests()).toHaveLength(2);
});

it("reloads a previously cached later page after Overview changes without blanking its rows", async () => {
  await openCache({ page: 2 });
  await changeCache({ state: "overview", page: 1 });
  const next = deferred<{ items: Submission[]; page: number; totalPages: number }>();
  invoke.mockImplementationOnce(() => next.promise);
  await changeCache({ state: "pending", page: 2 });
  expect(mounted!.container.textContent).toBe("pending-2");
  expect(view.busy).toBe(true);
  await act(async () => next.resolve({ items: [submission("pending", "updated-page-2")], page: 2, totalPages: 3 }));
  expect(mounted!.container.textContent).toBe("updated-page-2");
  await changeCache({ page: 1 });
  await changeCache({ page: 2 });
  expect(requests("overview")).toHaveLength(1);
  expect(requests("mine")).toHaveLength(2);
});

it("uses one Overview on refresh and retains cached rows while it loads", async () => {
  await openPage();
  await click("Under review");
  const card = mounted!.container.querySelector("article");
  const waiting = deferred<SubmissionsOverview>();
  invoke.mockImplementationOnce(() => waiting.promise);
  await click("Refresh");
  expect(mounted!.container.querySelector("article")).toBe(card);
  expect(card?.textContent).toContain("pending-1");
  expect(requests("overview")).toHaveLength(2);
  await act(async () => waiting.resolve(overview()));
  await click("Needs changes");
  await click("Under review");
  expect(requests("mine")).toHaveLength(0);
  expect(requests("overview")).toHaveLength(2);
});

it("withdraws with one Overview request and no state-list request", async () => {
  await openPage();
  await click("Under review");
  await act(async () => mounted!.container.querySelector<HTMLButtonElement>('article button[aria-label="More"]')!.click());
  await click("Withdraw", document.querySelector('[role="menu"]:not([inert])')!);
  const dialog = document.querySelector('[role="dialog"]')!;
  await act(async () => [...dialog.querySelectorAll("button")].slice(-1)[0]!.click());
  expect(requests("withdraw")).toEqual([{ action: "withdraw", id: "pending-1" }]);
  expect(requests("overview")).toHaveLength(2);
  expect(requests("mine")).toHaveLength(0);
  expect(mounted!.container.querySelector("article")?.textContent).toContain("withdrawn-1");
});

it("refreshes once per created or revised submission and opens its batch under Pending", async () => {
  await openPage();
  const recent = { ...submission("pending", "new-submission"), batchId: "new-batch" };
  await renderPage({ recent });
  expect(requests("overview")).toHaveLength(2);
  expect(requests("overview")[1].batch).toBe("new-batch");
  expect(mounted!.container.querySelector('.seg button[aria-pressed="true"]')?.textContent).toBe("Under review");
  expect(button("Clear")).toBeDefined();
  await renderPage({ recent });
  expect(requests("overview")).toHaveLength(2);
  await renderPage({ recent: submission("pending", "revised-submission") });
  expect(requests("overview")).toHaveLength(3);
  expect(requests("mine")).toHaveLength(0);
});

it("refreshes on re-entry only after 60 seconds, with no polling or tab-switch refresh", async () => {
  let now = 1_000;
  vi.spyOn(Date, "now").mockImplementation(() => now);
  await openCache({ state: "overview" });
  await changeCache({ active: false });
  now += SUBMISSIONS_CACHE_MAX_AGE_MS;
  await changeCache({ active: true });
  expect(requests("overview")).toHaveLength(1);
  await changeCache({ active: false });
  now++;
  await changeCache({ active: true });
  expect(requests("overview")).toHaveLength(2);
  now += SUBMISSIONS_CACHE_MAX_AGE_MS + 1;
  await changeCache({ state: "pending" });
  expect(requests("overview")).toHaveLength(2);
  expect(requests("mine")).toHaveLength(0);
  mounted!.unmount();
  await openCache({ state: "pending" });
  expect(requests("overview")).toHaveLength(3);
});

it("fetches the new submission after an older Overview request finishes", async () => {
  await openCache({ state: "overview" });
  const old = deferred<SubmissionsOverview>();
  invoke.mockImplementationOnce(() => old.promise);
  let refresh!: Promise<void>;
  act(() => { refresh = view.refresh(); });
  await changeCache({ recent: submission("pending", "new-during-refresh"), state: "pending" });
  expect(requests("overview")).toHaveLength(2);
  await act(async () => { old.resolve(overview()); await refresh; });
  expect(requests("overview")).toHaveLength(3);
  expect(requests("mine")).toHaveLength(0);
});

it("survives unmounting and clears on sign-out even while the page is unmounted", async () => {
  await openCache({ state: "overview" });
  mounted!.unmount();
  await openCache();
  expect(requests()).toHaveLength(1);
  mounted!.unmount();
  let auth!: ReturnType<typeof useCommunityAccount>;
  function Account() { auth = useCommunityAccount(); return null; }
  mounted = mount(<I18nProvider><NoticeProvider><Account /></NoticeProvider></I18nProvider>);
  await tick();
  await act(async () => auth.run("sign_out"));
  mounted.unmount();
  await openCache();
  expect(requests("mine")).toHaveLength(1);
  expect(view.counts).toBeUndefined();
});

it("clears on account change and ignores the previous account's late response", async () => {
  const old = deferred<{ items: Submission[]; page: number; totalPages: number }>();
  invoke.mockImplementationOnce(() => old.promise);
  await openCache();
  await changeCache({ account: "other@example.test" });
  expect(requests("mine")).toHaveLength(2);
  await act(async () => old.resolve({ items: [submission("pending", "old-private-item")], page: 1, totalPages: 1 }));
  expect(mounted!.container.textContent).toBe("pending-1");
  await changeCache({ account });
  expect(requests("mine")).toHaveLength(3);
});

it("isolates accounts by their stable identity even when emails match or are missing", async () => {
  await openPage();
  await renderPage({ auth: { ...props.auth, account: { ...publisher, email: null } } });
  expect(requests("overview")).toHaveLength(1);
  await renderPage({ auth: { ...props.auth, account: { ...publisher, authorId: "other", email: null } } });
  expect(requests("overview")).toHaveLength(2);
  await renderPage({ auth: { ...props.auth, account: { ...publisher, authorId: "other" } } });
  expect(requests("overview")).toHaveLength(2);
  await renderPage({ auth: { ...props.auth, account: publisher } });
  expect(requests("overview")).toHaveLength(3);
});

it("shows rejected items before drafts with their existing revise and edit actions", async () => {
  const result = overview();
  result.counts.rejected = 17;
  result.states.rejected.totalPages = 2;
  const send = invoke.getMockImplementation()!;
  invoke.mockImplementation((command, args) => args?.request?.action === "overview" ? Promise.resolve(result) : send(command, args));
  const draft = { ...newDraft(), title: "Local draft" };
  await openPage({ drafts: [draft] });
  const cards = [...mounted!.container.querySelectorAll("article")];
  expect(cards.map(card => card.querySelector("h3")?.textContent)).toEqual(["rejected-1", "Local draft"]);
  expect(button("Drafts 1")).toBeDefined();
  expect(button("Needs changes 17")).toBeDefined();
  await click("Edit", cards[1]);
  expect(props.onEdit).toHaveBeenCalledWith(draft);
  await act(async () => cards[0].querySelector<HTMLButtonElement>('button[aria-label="More"]')!.click());
  await click("Edit", document.querySelector('[role="menu"]:not([inert])')!);
  expect(props.onRevise).toHaveBeenCalledWith(result.states.rejected.items[0]);
  const more = [...mounted!.container.querySelectorAll("button")].filter(node => node.textContent?.trim() === "Needs changes").slice(-1)[0]!;
  await act(async () => more.click());
  expect(requests("mine")).toHaveLength(0);
});

it("uses the existing empty-state pattern when there are no to-do items", async () => {
  const result = overview();
  result.counts.rejected = 0;
  result.states.rejected.items = [];
  const send = invoke.getMockImplementation()!;
  invoke.mockImplementation((command, args) => args?.request?.action === "overview" ? Promise.resolve(result) : send(command, args));
  await openPage();
  expect(mounted!.container.textContent).toContain("No submissions need your attention.");
  expect(mounted!.container.querySelectorAll("article")).toHaveLength(0);
});

it("shows the localized 24-hour avatar limit in the error notice on 429", async () => {
  const send = invoke.getMockImplementation()!;
  invoke.mockImplementation((command, args) => {
    if (command === "community_publication" && args?.request?.action === "avatar") {
      return Promise.reject({ code: "rate_limited", message: "每 24 小时只能更换一次头像。", details: { retryAfter: 86400 } });
    }
    if (command === "community_publication" && args?.request?.action === "remove_avatar") {
      return Promise.reject({ code: "rate_limited", message: "Too many requests." });
    }
    return send(command, args);
  });
  let auth!: ReturnType<typeof useCommunityAccount>;
  function Account() { auth = useCommunityAccount(); return null; }
  mounted = mount(<I18nProvider><Account /></I18nProvider>);
  await tick();

  let saved = true;
  await act(async () => { saved = await auth.changeAvatar("data:image/jpeg;base64,/9j/4A=="); });
  expect(saved).toBe(false);
  const notice = mounted.container.querySelector(".notice-card:not(.notice-out)");
  expect(notice?.textContent).toContain("You can change your avatar once every 24 hours.");
  expect(notice?.textContent).not.toContain("每 24 小时只能更换一次头像。");
  expect(notice?.textContent).not.toContain("Submission is not complete");

  let removed = true;
  await act(async () => { removed = await auth.changeAvatar(null); });
  expect(removed).toBe(false);
  const updated = mounted.container.querySelector(".notice-card:not(.notice-out)");
  expect(updated?.textContent).toContain("Too many requests. Try again later.");
  expect(updated?.textContent).not.toContain("You can change your avatar once every 24 hours.");
  expect(updated?.textContent).not.toContain("Submission is not complete");

  expect(contentFor(publicationError({ code: "rate_limited" }, "avatar"), "store").title)
    .toBe("You can change your avatar once every 24 hours.");
  expect(contentFor(publicationError({ code: "rate_limited" }, "list"), "store").title)
    .toBe("Too many requests. Try again later.");
  expect(contentFor(publicationError({ code: "rate_limited" }, "submit"), "store").title)
    .toBe("Too many requests. Try again later.");
  expect(contentFor(publicationError({ code: "rate_limited" }, "resolve"), "store").title)
    .toBe("The source is busy. Try again later.");
});
