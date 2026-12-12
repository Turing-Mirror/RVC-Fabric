// @vitest-environment happy-dom
import { act } from "react";
import { beforeEach, expect, it, vi } from "vitest";
import { createRoot } from "react-dom/client";
import type { DownloadJob } from "../lib/extraJobs";

const storeState = vi.hoisted(() => ({
  running: [] as string[],
  queued: [] as string[],
  prog: {} as Record<string, { percent?: number; message?: string }>,
}));

const extraState = vi.hoisted(() => ({ jobs: [] as DownloadJob[] }));

const calls = vi.hoisted(() => ({
  cancelStore: vi.fn(),
  cancelCore: vi.fn(),
  cancelExtra: vi.fn(),
  dismissJob: vi.fn(),
  dismissFinished: vi.fn(),
}));

vi.mock("../lib/storeJobs", () => ({
  useStoreJobs: () => storeState,
  storeJobLabel: (id: string) => `Voice ${id}`,
  cancelStoreJob: calls.cancelStore,
}));
vi.mock("../lib/extraJobs", () => ({
  useExtraJobs: () => extraState,
  cancelEngineCoreDownload: calls.cancelCore,
  cancelExtraDownload: calls.cancelExtra,
  dismissJob: calls.dismissJob,
  dismissFinished: calls.dismissFinished,
}));

import { CommunityDownloadOrb } from "./CommunityDownloadOrb";

function job(id: string, phase: DownloadJob["phase"], extra: Partial<DownloadJob> = {}): DownloadJob {
  const kind = id === "core" ? "core" : "extra";
  return { id, kind, key: kind === "extra" ? id.slice(6) : undefined, label: id, phase, startedAt: 1, ...extra };
}

beforeEach(() => {
  storeState.running = [];
  storeState.queued = [];
  storeState.prog = {};
  extraState.jobs = [];
  for (const fn of Object.values(calls)) fn.mockReset();
});

it("lists every download off the community page, cancels each one separately, and keeps failures", async () => {
  const onOpenCommunityPage = vi.fn();
  const onOpenDownloads = vi.fn();
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);

  const renderAt = async (page: string) => {
    await act(async () => {
      root.render(
        <CommunityDownloadOrb activePage={page} onOpenCommunityPage={onOpenCommunityPage} onOpenDownloads={onOpenDownloads} />,
      );
    });
  };
  const orb = () => document.body.querySelector("button.trm-orb") as HTMLButtonElement | null;

  try {
    storeState.running = ["voice-1"];
    storeState.prog = { "voice-1": { percent: 40 } };
    extraState.jobs = [job("core", "run", { label: "Engine", percent: 20 }), job("extra:uvr5", "run", { label: "UVR5" })];

    await renderAt("community");
    expect(orb()).toBeNull();

    await renderAt("home");
    expect(orb()).not.toBeNull();
    expect(orb()!.textContent).toContain("30");

    await act(async () => orb()!.click());
    const text = document.body.textContent || "";
    expect(text).toContain("Engine");
    expect(text).toContain("UVR5");
    expect(text).toContain("Voice voice-1");

    const rowCancel = (title: string) => {
      const row = [...document.body.querySelectorAll("div.flex.items-start")].find((el) => el.textContent?.includes(title));
      return row?.querySelector("button") as HTMLButtonElement;
    };
    await act(async () => rowCancel("Engine").click());
    await act(async () => rowCancel("UVR5").click());
    await act(async () => rowCancel("Voice voice-1").click());
    expect(calls.cancelCore).toHaveBeenCalledOnce();
    expect(calls.cancelExtra).toHaveBeenCalledWith("uvr5");
    expect(calls.cancelStore).toHaveBeenCalledWith("voice-1");

    // All finished without failure: finished entries are cleared automatically.
    storeState.running = [];
    storeState.prog = {};
    extraState.jobs = [job("core", "done"), job("extra:uvr5", "cancelled")];
    await renderAt("home");
    expect(calls.dismissFinished).toHaveBeenCalled();

    // A failure stays until the user removes it.
    calls.dismissFinished.mockReset();
    extraState.jobs = [job("extra:uvr5", "error", { label: "UVR5 failed", error: "{}" })];
    await renderAt("home");
    expect(calls.dismissFinished).not.toHaveBeenCalled();
    expect(document.body.textContent).toContain("UVR5 failed");
  } finally {
    act(() => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  }
});
