import { useCallback, useEffect, useRef, useState } from "react";
import {
  EMPTY_ANNOUNCEMENTS,
  fetchAnnouncements,
  markAnnouncementSeen,
  sortAnnouncements,
  type Announcement,
} from "../lib/announcements";

/** Read after the update check, so startup work and the update prompt come first. */
const FIRST_READ_MS = 5_000;
/** Long sessions (streaming, overnight training) still see new announcements. */
const REFRESH_MS = 6 * 60 * 60 * 1000;

/**
 * One owner for the announcements: the bottom bar, the startup dialog and the
 * community page list all read this. A failed read keeps the last list and
 * says nothing; announcements are never worth an error notice.
 */
export function useAnnouncements() {
  const [items, setItems] = useState<Announcement[]>([]);
  const [seen, setSeen] = useState<ReadonlySet<string>>(new Set());
  const [loaded, setLoaded] = useState(false);
  const request = useRef(0);

  const reload = useCallback(async () => {
    const id = ++request.current;
    const feed = await fetchAnnouncements().catch(() => null);
    if (id !== request.current) return;
    const next = feed ?? EMPTY_ANNOUNCEMENTS;
    if (feed) setItems(sortAnnouncements(next.items));
    setSeen((current) => new Set([...current, ...next.seen]));
    setLoaded(true);
  }, []);

  useEffect(() => {
    const first = window.setTimeout(() => void reload(), FIRST_READ_MS);
    const refresh = window.setInterval(() => void reload(), REFRESH_MS);
    return () => {
      window.clearTimeout(first);
      window.clearInterval(refresh);
    };
  }, [reload]);

  const markSeen = useCallback((id: string) => {
    setSeen((current) => (current.has(id) ? current : new Set([...current, id])));
    void markAnnouncementSeen(id).catch(() => {});
  }, []);

  return { items, seen, loaded, reload, markSeen };
}
