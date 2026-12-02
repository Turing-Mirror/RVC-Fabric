import { useCallback, useEffect, useRef, useSyncExternalStore } from "react";
import { PUBLICATION_PAGE_SIZE, REVIEW_STATES, publication, publicationError, type ReviewState, type Submission, type SubmissionPage, type SubmissionsOverview } from "./communityPublication";

export const SUBMISSIONS_CACHE_MAX_AGE_MS = 60_000;
const RETRY_DELAY_MS = 450;
type RemoteState = ReviewState | "overview";

function emptyCache(account: string | null) {
  return {
    account,
    pages: new Map<string, SubmissionPage>(),
    stalePages: new Set<string>(),
    counts: new Map<string, SubmissionsOverview["counts"]>(),
    fetchedAt: new Map<string, number>(),
    pending: new Map<string, Promise<void>>(),
    errors: new Map<string, string>(),
    recent: undefined as Submission | undefined,
  };
}

let cache = emptyCache(null);
let revision = 0;
const listeners = new Set<() => void>();
const batchKey = (batch?: string) => JSON.stringify(batch ?? null);
const pageKey = (state: RemoteState, page: number, batch?: string) => JSON.stringify([state, page, batch ?? null]);
const getSnapshot = () => revision;
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
};
function emit() {
  revision++;
  listeners.forEach(listener => listener());
}

/** Called by account actions even when My Submissions is not mounted. */
export function submissionsAccount(account?: { signedIn: boolean; authorId: string | null; email: string | null }) {
  return account?.signedIn ? account.authorId ?? account.email ?? "" : null;
}

export function setSubmissionsAccount(account: string | null) {
  if (cache.account === account) return;
  cache = emptyCache(account);
  emit();
}

export function loadSubmissions(account: string, state: RemoteState, page = 1, batch?: string, force = false): Promise<void> {
  const target = cache;
  if (target.account !== account) return Promise.resolve();
  const key = pageKey(state, page, batch);
  const scope = batchKey(batch);
  const overviewAtStart = target.counts.get(scope);
  const overviewKey = pageKey("overview", 1, batch);
  const existing = target.pending.get(key);
  if (existing) return existing;
  if (!force && (target.errors.has(key) || (state === "overview" ? target.counts.has(scope) : target.pages.has(key) && !target.stalePages.has(key)))) return Promise.resolve();
  // A first page already being loaded by Overview must not make a second request.
  if (state !== "overview" && page === 1 && target.pending.has(overviewKey)) return target.pending.get(overviewKey)!;
  target.errors.delete(key);

  async function read<T>() {
    const send = () => state === "overview"
      ? publication<T>({ action: "overview", limit: PUBLICATION_PAGE_SIZE, batch })
      : publication<T>({ action: "mine", state, page, limit: PUBLICATION_PAGE_SIZE, batch });
    try { return await send(); }
    catch (error) {
      if (target !== cache || typeof error !== "object" || error === null || !("code" in error) || error.code !== "unavailable") throw error;
      await new Promise<void>(resolve => window.setTimeout(resolve, RETRY_DELAY_MS));
      if (target !== cache) throw error;
      return send();
    }
  }

  const pending = (async () => {
    try {
      if (state === "overview") {
        const result = await read<SubmissionsOverview>();
        if (target !== cache) return;
        // Keep later pages visible, but reload them when shown after the first pages change.
        for (const [key, entry] of target.pages) {
          if (entry.page > 1 && JSON.parse(key)[2] === (batch ?? null)) target.stalePages.add(key);
        }
        for (const key of target.errors.keys()) {
          if (JSON.parse(key)[2] === (batch ?? null)) target.errors.delete(key);
        }
        for (const state of REVIEW_STATES) {
          const firstPage = pageKey(state, 1, batch);
          target.pages.set(firstPage, result.states[state]);
          target.errors.delete(firstPage);
        }
        target.counts.set(scope, result.counts);
      } else {
        const result = await read<SubmissionPage>();
        if (target !== cache) return;
        const receivedKey = pageKey(state, result.page, batch);
        const newerOverview = overviewAtStart !== target.counts.get(scope);
        const received = newerOverview && result.page === 1 ? target.pages.get(receivedKey) ?? result : result;
        target.pages.set(key, received);
        target.pages.set(receivedKey, received);
        for (const entryKey of [key, receivedKey]) {
          if (newerOverview && result.page > 1) target.stalePages.add(entryKey);
          else target.stalePages.delete(entryKey);
        }
      }
      if (state === "overview" || !target.fetchedAt.has(scope)) target.fetchedAt.set(scope, Date.now());
    } catch (error) {
      if (target === cache) target.errors.set(key, publicationError(error, "list"));
    } finally {
      target.pending.delete(key);
      if (target === cache) emit();
    }
  })();
  target.pending.set(key, pending);
  emit();
  return pending;
}

function refreshAfterChange(account: string, batch?: string) {
  const target = cache;
  const pending = target.pending.get(pageKey("overview", 1, batch));
  const refresh = () => target === cache ? loadSubmissions(account, "overview", 1, batch, true) : Promise.resolve();
  // A response requested before the mutation may contain the previous server state.
  return pending ? pending.then(refresh) : refresh();
}

export function useSubmissionsCache({ account, active, state, page, batch, recent }: {
  account: string | null;
  active: boolean;
  state?: RemoteState;
  page: number;
  batch?: string;
  recent?: Submission;
}) {
  const cacheRevision = useSyncExternalStore(subscribe, getSnapshot);
  const previous = useRef<{ active: boolean; account: string | null }>({ active: false, account });

  useEffect(() => { setSubmissionsAccount(account); }, [account]);
  useEffect(() => {
    const entered = active && (!previous.current.active || previous.current.account !== account);
    previous.current = { active, account };
    if (!active || account === null) return;
    if (recent && cache.recent !== recent) {
      cache.recent = recent;
      void refreshAfterChange(account, recent.batchId);
      return;
    }
    const fetchedAt = cache.fetchedAt.get(batchKey(batch));
    if (entered && fetchedAt !== undefined && Date.now() - fetchedAt > SUBMISSIONS_CACHE_MAX_AGE_MS) {
      void loadSubmissions(account, "overview", 1, batch, true);
      return;
    }
    if (state) void loadSubmissions(account, state, page, batch);
  }, [account, active, state, page, batch, recent, cacheRevision]);

  const refresh = useCallback(() => account === null ? Promise.resolve()
    : loadSubmissions(account, "overview", 1, batch, true), [account, batch]);
  const changed = useCallback(() => account === null ? Promise.resolve()
    : refreshAfterChange(account, batch), [account, batch]);
  const current = cache.account === account ? cache : undefined;
  const key = state && pageKey(state, state === "overview" ? 1 : page, batch);
  const overviewKey = pageKey("overview", 1, batch);
  return {
    entry: key ? current?.pages.get(key) : undefined,
    rejected: current?.pages.get(pageKey("rejected", 1, batch)),
    counts: current?.counts.get(batchKey(batch)),
    busy: Boolean((key && current?.pending.has(key)) || current?.pending.has(overviewKey)),
    error: (key && current?.errors.get(key)) || current?.errors.get(overviewKey) || "",
    refresh,
    changed,
  };
}
