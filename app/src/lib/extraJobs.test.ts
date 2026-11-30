// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const tauri = vi.hoisted(() => ({
  invoke: vi.fn<(cmd: string, args?: { key?: string }) => Promise<unknown>>(),
  handlers: new Map<string, (event: { payload: unknown }) => void>(),
}));
vi.mock("@tauri-apps/api/core", () => ({ invoke: tauri.invoke }));
vi.mock("@tauri-apps/api/event", () => ({
  listen: vi.fn((event: string, handler: (event: { payload: unknown }) => void) => {
    tauri.handlers.set(event, handler);
    return Promise.resolve(() => tauri.handlers.delete(event));
  }),
}));

function deferred() {
  let resolve!: (value?: unknown) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<unknown>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

let api: typeof import("./extraJobs");
let diagnostics: typeof import("./diagnostics");
let t: typeof import("../i18n/t").t;
const requests = new Map<string, ReturnType<typeof deferred>>();
function pending(id: string) {
  const request = deferred();
  requests.set(id, request);
  return request;
}
function job(id: string) { return api.getExtraJobs().jobs.find(j => j.id === id); }
function progress(event: string, payload: unknown) { tauri.handlers.get(event)?.({ payload }); }

beforeEach(async () => {
  vi.resetModules();
  tauri.invoke.mockReset();
  tauri.handlers.clear();
  requests.clear();
  (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
  tauri.invoke.mockImplementation((command, args) => {
    const id = command === "extra_download" ? `extra:${args?.key}` : command;
    return requests.get(id)?.promise ?? Promise.resolve({ ok: true });
  });
  api = await import("./extraJobs");
  diagnostics = await import("./diagnostics");
  ({ t } = await import("../i18n/t"));
});
afterEach(() => {
  vi.restoreAllMocks();
  delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
});

it("runs two extras and core together, preserving labels, start order and single-flight", () => {
  pending("extra:a"); pending("extra:b"); pending("assets_ensure_engine_core");
  const now = vi.spyOn(Date, "now").mockReturnValue(100);
  api.startExtraDownload("a", "模型 A");
  now.mockReturnValue(200);
  api.startEngineCoreDownload("引擎");
  now.mockReturnValue(300);
  api.startExtraDownload("b", "模型 B");
  api.startExtraDownload("a");
  api.startEngineCoreDownload();
  expect(tauri.invoke).toHaveBeenCalledTimes(3);
  expect(api.getExtraJobs()).toMatchObject({ busyKeys: { a: true, b: true }, coreBusy: true });
  expect(api.getExtraJobs().jobs.map(j => [j.id, j.label, j.startedAt])).toEqual([
    ["extra:a", "模型 A", 100], ["core", "引擎", 200], ["extra:b", "模型 B", 300],
  ]);
});

it("cancels only the requested extra and waits for its download to settle", async () => {
  const a = pending("extra:a"); pending("extra:b");
  api.startExtraDownload("a"); api.startExtraDownload("b");
  api.cancelExtraDownload("a"); api.cancelExtraDownload("a");
  expect(tauri.invoke.mock.calls.filter(([cmd]) => cmd === "extra_cancel")).toEqual([["extra_cancel", { key: "a" }]]);
  progress("extra-progress", { key: "a", phase: "run", done: 25, total: 100 });
  expect(job("extra:a")).toMatchObject({ phase: "cancelling", percent: 25 });
  expect(job("extra:b")?.phase).toBe("run");
  await Promise.resolve();
  expect(api.getExtraJobs().busyKeys).toEqual({ a: true, b: true });
  // Legacy error-shaped cancellation events must also avoid the error UI.
  progress("extra-progress", { key: "a", phase: "error", message: t("s.a5ffdc95ee") });
  expect(api.getExtraJobs().hasError).toBe(false);
  a.reject(t("s.a5ffdc95ee"));
  await vi.waitFor(() => expect(api.getExtraJobs().busyKeys).toEqual({ b: true }));
  expect(job("extra:a")).toMatchObject({ phase: "cancelled", error: undefined });
  expect(api.getExtraJobs()).toMatchObject({ hasError: false, generation: 0 });
});

it("cancels core independently and recognizes structured cancellation diagnostics", async () => {
  const core = pending("assets_ensure_engine_core"); pending("extra:a");
  api.startEngineCoreDownload(); api.startExtraDownload("a");
  api.cancelEngineCoreDownload();
  expect(tauri.invoke).toHaveBeenCalledWith("assets_cancel_engine_core", undefined);
  expect(job("core")?.phase).toBe("cancelling");
  const diagnostic = { ...diagnostics.legacyDiagnostic("stopped", "provision"), code: "diag.cancelled" };
  core.reject({ diagnostic });
  await vi.waitFor(() => expect(api.getExtraJobs().coreBusy).toBe(false));
  expect(job("core")).toMatchObject({ phase: "cancelled", error: undefined });
  expect(api.getExtraJobs()).toMatchObject({ busyKeys: { a: true }, hasError: false, generation: 0 });
});

it("keeps a successful completion when it wins the race with cancellation", async () => {
  const a = pending("extra:a");
  api.startExtraDownload("a"); api.cancelExtraDownload("a");
  a.resolve();
  await vi.waitFor(() => expect(job("extra:a")?.phase).toBe("done"));
  expect(api.getExtraJobs()).toMatchObject({ generation: 1, hasError: false, busyKeys: {} });
});

it("does not hide an actual download failure just because cancellation was requested", async () => {
  const a = pending("extra:a");
  api.startExtraDownload("a"); api.cancelExtraDownload("a");
  a.reject("disk full");
  await vi.waitFor(() => expect(job("extra:a")?.phase).toBe("error"));
  expect(job("extra:a")?.error).toBe(api.getExtraJobs().msg);
  expect(diagnostics.diagnosticOf(job("extra:a")?.error)?.detail.text).toBe("disk full");
  expect(api.getExtraJobs().hasError).toBe(true);
});

it("restores a running job when the cancel command itself fails", async () => {
  const a = pending("extra:a");
  const cancel = pending("extra_cancel");
  api.startExtraDownload("a"); api.cancelExtraDownload("a");
  cancel.reject("IPC failed");
  await vi.waitFor(() => expect(job("extra:a")?.phase).toBe("run"));
  expect(api.getExtraJobs()).toMatchObject({ hasError: true, busyKeys: { a: true } });
  a.resolve();
  await vi.waitFor(() => expect(job("extra:a")?.phase).toBe("done"));
  expect(api.getExtraJobs().hasError).toBe(false);
});

it("ignores a late cancel reply from a previous attempt", async () => {
  const first = pending("extra:a");
  const cancel = pending("extra_cancel");
  api.startExtraDownload("a"); api.cancelExtraDownload("a");
  first.reject(t("s.a5ffdc95ee"));
  await vi.waitFor(() => expect(api.getExtraJobs().busyKeys).toEqual({}));
  pending("extra:a");
  pending("extra_cancel");
  api.startExtraDownload("a", "重试"); api.cancelExtraDownload("a");
  cancel.reject("old cancel failed");
  await new Promise(resolve => setTimeout(resolve, 0));
  expect(job("extra:a")?.phase).toBe("cancelling");
  expect(api.getExtraJobs().hasError).toBe(false);
  expect(job("extra:a")?.label).toBe("重试");
});

it("retains finished jobs and dismisses only terminal, settled entries", async () => {
  const a = pending("extra:a"); const b = pending("extra:b");
  const c = pending("extra:c"); pending("assets_ensure_engine_core");
  api.startExtraDownload("a"); api.startExtraDownload("b"); api.startExtraDownload("c");
  api.startEngineCoreDownload(); api.cancelEngineCoreDownload();
  api.dismissJob("extra:a"); api.dismissFinished();
  expect(api.getExtraJobs().jobs).toHaveLength(4);
  a.resolve(); b.reject("network failure"); c.reject(t("s.a5ffdc95ee"));
  await vi.waitFor(() => expect(api.getExtraJobs().busyKeys).toEqual({}));
  expect(api.getExtraJobs().jobs).toHaveLength(4);
  api.dismissJob("extra:a");
  expect(job("extra:a")).toBeUndefined();
  progress("extra-progress", { key: "a", phase: "run", done: 1 });
  expect(job("extra:a")).toBeUndefined();
  api.dismissFinished();
  expect(api.getExtraJobs().jobs.map(j => [j.id, j.phase])).toEqual([["core", "cancelling"]]);
  expect(api.getExtraJobs().coreBusy).toBe(true);
});

it("publishes per-job progress and keeps terminal progress from being overwritten", async () => {
  const a = pending("extra:a"); const core = pending("assets_ensure_engine_core");
  api.startExtraDownload("a"); api.startEngineCoreDownload();
  progress("extra-progress", { key: "a", phase: "run", done: 10, total: 0 });
  expect(job("extra:a")?.percent).toBeUndefined();
  progress("extra-progress", { key: "a", phase: "run", done: 200, total: 100 });
  progress("provision-progress", { phase: "engine-core", done: 30, total: 100, message: "download" });
  expect(job("extra:a")?.percent).toBe(100);
  expect(job("core")).toMatchObject({ percent: 30, message: "download" });
  a.resolve(); core.resolve();
  await vi.waitFor(() => expect(api.getExtraJobs().generation).toBe(2));
  expect(api.getExtraJobs().coreProg).toBeNull();
  progress("extra-progress", { key: "a", phase: "error", message: "late" });
  progress("provision-progress", { phase: "engine-core", done: 0, total: 100 });
  expect(job("extra:a")?.phase).toBe("done");
  expect(job("core")?.percent).toBe(100);
  expect(api.getExtraJobs().hasError).toBe(false);
});

it("keeps legacy core progress available for downloads started by other callers", () => {
  const unsubscribe = api.subscribeExtraJobs(() => {});
  progress("provision-progress", { phase: "engine-core", done: 40, total: 100 });
  expect(api.getExtraJobs()).toMatchObject({
    coreBusy: false, coreProg: { done: 40, total: 100 }, jobs: [],
  });
  unsubscribe();
});
