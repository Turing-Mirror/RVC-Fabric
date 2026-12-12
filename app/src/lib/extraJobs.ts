/**
 * Extra-asset and engine-core downloads, kept off the community page.
 *
 * Same reason as storeJobs: leaving the community page unmounts ExtrasPanel, and a
 * download that only exists in that component looks cancelled even though
 * Rust is still writing the file.
 */
import { useEffect, useState } from "react";
import { invoke } from "./invoke";
import { listen } from "./listen";
import { isCancelledError } from "./diagnostics";
import { t } from "../i18n/t";

export type ExtraProgress = {
  key: string;
  phase: "run" | "done" | "error" | "cancelled";
  done?: number;
  total?: number;
  message?: string;
};

export type CoreProgress = {
  phase?: string;
  done?: number;
  total?: number;
  percent?: number;
  message?: string;
  speed_label?: string;
};

export type ExtraJobsSnap = {
  jobs: DownloadJob[];
  busyKeys: Record<string, true>;
  coreBusy: boolean;
  progByKey: Record<string, ExtraProgress>;
  coreProg: CoreProgress | null;
  msg: string;
  hasError: boolean;
  generation: number;
};

export type DownloadJob = {
  id: string;
  kind: "extra" | "core";
  key?: string;
  label: string;
  phase: "run" | "cancelling" | "done" | "error" | "cancelled";
  done?: number;
  total?: number;
  percent?: number;
  message?: string;
  error?: string;
  startedAt: number;
};

function isTauri(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

// Each attempt has its own identity: a late cancel reply cannot alter a retry.
const activeRuns = new Map<string, object>();
let jobs: Record<string, DownloadJob> = {};
let busyKeys: Record<string, true> = {};
let coreBusy = false;
let progByKey: Record<string, ExtraProgress> = {};
let coreProg: CoreProgress | null = null;
let msg = "";
let hasError = false;
let generation = 0;
let listening = false;
const listeners = new Set<() => void>();

function snap(): ExtraJobsSnap {
  return {
    jobs: Object.values(jobs).sort((a, b) => a.startedAt - b.startedAt),
    busyKeys, coreBusy, progByKey, coreProg, msg, hasError, generation,
  };
}

export function getExtraJobs(): ExtraJobsSnap { return snap(); }

function updateJob(id: string, patch: Partial<DownloadJob>) {
  if (jobs[id]) jobs = { ...jobs, [id]: { ...jobs[id], ...patch } };
}

function finished(job: DownloadJob): boolean {
  return job.phase === "done" || job.phase === "error" || job.phase === "cancelled";
}

function progressPatch(job: DownloadJob, p: CoreProgress): Partial<DownloadJob> {
  const done = p.done ?? job.done;
  const total = p.total ?? job.total;
  const percent = p.percent ?? (done != null && total != null && total > 0 ? done / total * 100 : undefined);
  return {
    done, total,
    percent: percent != null && Number.isFinite(percent) ? Math.min(100, Math.max(0, percent)) : undefined,
    message: p.message ?? job.message,
  };
}

function emit() {
  for (const fn of listeners) fn();
}

function ensureListen() {
  if (listening || !isTauri()) return;
  listening = true;
  void listen<ExtraProgress>("extra-progress", (ev) => {
    const p = ev.payload;
    if (!p?.key) return;
    const id = `extra:${p.key}`;
    // A completed/dismissed attempt must not reappear on a late progress event.
    if (jobs[id] && (!activeRuns.has(id) || finished(jobs[id]))) return;
    const cancelled = p.phase === "cancelled" || (p.phase === "error" && isCancelledError(p.message));
    progByKey = { ...progByKey, [p.key]: cancelled ? { ...p, phase: "cancelled" } : p };
    const job = jobs[id];
    if (job && !finished(job)) {
      updateJob(id, {
        ...progressPatch(job, p),
        phase: cancelled ? "cancelled" : p.phase === "run" ? job.phase : p.phase,
        error: p.phase === "error" && !cancelled ? p.message || t("s.e0dab22b1a") : undefined,
      });
    }
    if (cancelled) {
      msg = t("s.a5ffdc95ee");
      hasError = false;
    } else if (p.phase === "error") {
      msg = p.message || t("s.e0dab22b1a");
      hasError = true;
    }
    emit();
  }).catch(() => {
    listening = false;
  });
  void listen<CoreProgress>("provision-progress", (ev) => {
    if (ev.payload?.phase === "engine-core" || String(ev.payload?.phase || "").includes("engine")) {
      coreProg = ev.payload;
      if (coreBusy && jobs.core && !finished(jobs.core)) updateJob("core", progressPatch(jobs.core, ev.payload));
      emit();
    }
  }).catch(() => undefined);
}

function runJob(job: DownloadJob, command: string, args?: { key: string }): void {
  const attempt = {};
  activeRuns.set(job.id, attempt);
  jobs = { ...jobs, [job.id]: job };
  msg = "";
  hasError = false;
  emit();
  void (async () => {
    try {
      await invoke(command, args);
      generation += 1;
      msg = t(job.kind === "core" ? "s.33dadd8dd6" : "s.4bbcf94739");
      hasError = false;
      updateJob(job.id, { phase: "done", percent: 100, message: msg, error: undefined });
      if (job.kind === "core") coreProg = null;
    } catch (e) {
      const cancelled = isCancelledError(e);
      msg = cancelled ? t("s.a5ffdc95ee") : String(e);
      hasError = !cancelled;
      updateJob(job.id, {
        phase: cancelled ? "cancelled" : "error",
        message: msg, error: cancelled ? undefined : msg,
      });
    } finally {
      activeRuns.delete(job.id);
      if (job.kind === "extra") {
        const next = { ...busyKeys };
        delete next[job.key!];
        busyKeys = next;
      } else {
        coreBusy = false;
      }
      emit();
    }
  })();
}

export function startExtraDownload(key: string, label?: string): void {
  ensureListen();
  if (busyKeys[key]) return;
  busyKeys = { ...busyKeys, [key]: true };
  progByKey = { ...progByKey, [key]: { key, phase: "run", done: 0 } };
  runJob({
    id: `extra:${key}`, kind: "extra", key, label: label ?? key,
    phase: "run", done: 0, startedAt: Date.now(),
  }, "extra_download", { key });
}

export function startEngineCoreDownload(label?: string): void {
  ensureListen();
  if (coreBusy) return;
  coreBusy = true;
  coreProg = {
    phase: "engine-core",
    done: 0,
    total: 1,
    percent: 0,
    message: t("s.c7ea0cf156"),
  };
  runJob({
    id: "core", kind: "core", label: label ?? t("extras.engineTitle"),
    phase: "run", done: 0, percent: 0, message: coreProg.message, startedAt: Date.now(),
  }, "assets_ensure_engine_core");
}

function cancelJob(id: string, command: string, args?: { key: string }): void {
  const attempt = activeRuns.get(id);
  if (!attempt || jobs[id]?.phase !== "run") return;
  updateJob(id, { phase: "cancelling" });
  emit();
  // The cancel IPC only acknowledges the request. The download promise decides
  // whether it really stopped, finished first, or encountered a different error.
  void invoke(command, args).catch((e) => {
    if (activeRuns.get(id) !== attempt || jobs[id]?.phase !== "cancelling") return;
    msg = String(e);
    hasError = true;
    updateJob(id, { phase: "run" });
    emit();
  });
}

export function cancelExtraDownload(key: string): void {
  cancelJob(`extra:${key}`, "extra_cancel", { key });
}

export function cancelEngineCoreDownload(): void {
  cancelJob("core", "assets_cancel_engine_core");
}

export function dismissJob(id: string): void {
  if (!jobs[id] || !finished(jobs[id]) || activeRuns.has(id)) return;
  const next = { ...jobs };
  delete next[id];
  jobs = next;
  emit();
}

export function dismissFinished(): void {
  jobs = Object.fromEntries(Object.entries(jobs).filter(([id, job]) => !finished(job) || activeRuns.has(id)));
  emit();
}

export function subscribeExtraJobs(fn: () => void): () => void {
  ensureListen();
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

export function useExtraJobs(): ExtraJobsSnap {
  const [s, setS] = useState(snap);
  useEffect(() => subscribeExtraJobs(() => setS(snap())), []);
  return s;
}
