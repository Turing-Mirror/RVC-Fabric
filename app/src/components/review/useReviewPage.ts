import { useCallback, useEffect, useState } from "react";
import { useErrorNotice } from "../ErrorNote";
import { publicationError } from "../../lib/communityPublication";
import { admin, type Paged } from "../../lib/communityReview";

/** Community requests that fail show in the app's error notice, never as a short tip. */
export function useCommunityError() {
  const { report } = useErrorNotice();
  return useCallback((error: unknown, text?: string) => {
    report({ key: "community-review", text: text ?? publicationError(error, "list"), feature: "store" });
  }, [report]);
}

/** A draft kept per list item, so switching items in a Workbench neither carries nor drops it. */
export function useItemState<T>(id: string, initial: T) {
  const [values, setValues] = useState<Record<string, T>>({});
  const set = useCallback((value: T) => setValues((all) => ({ ...all, [id]: value })), [id]);
  return [id in values ? values[id] : initial, set] as const;
}

/**
 * One page of a review list under a filter. The last loaded page stays on screen until the
 * next one arrives, and a page past the end after a decision moves back to the last page.
 */
export function useReviewPage<T>(path: string, filter: string, query: Record<string, string | number>) {
  const fail = useCommunityError();
  const [page, setPage] = useState(1);
  const [reload, setReload] = useState(0);
  const [lastFilter, setLastFilter] = useState(filter);
  const [shown, setShown] = useState<{ filter: string; page: number; data: Paged<T> }>();
  if (filter !== lastFilter) {
    setLastFilter(filter);
    setPage(1);
  }
  const queryKey = JSON.stringify(query);

  useEffect(() => {
    let current = true;
    void admin<Paged<T>>("GET", path.split("/"), { query: { ...JSON.parse(queryKey) as Record<string, string | number>, page } })
      .then((data) => {
        if (!current) return;
        if (data.totalPages >= 1 && page > data.totalPages) setPage(data.totalPages);
        else setShown({ filter, page: data.page || page, data });
      })
      .catch((error) => { if (current) fail(error); });
    return () => { current = false; };
  }, [path, filter, queryKey, page, reload, fail]);

  return {
    page,
    setPage,
    refresh: () => setReload((n) => n + 1),
    /** Undefined until the first page arrives, so an empty state is never shown while loading. */
    shown,
    items: shown?.data.items ?? [],
  };
}
