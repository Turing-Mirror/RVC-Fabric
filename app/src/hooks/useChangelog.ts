import { useCallback, useEffect, useState } from "react";
import { EMPTY_CHANGELOG, fetchChangelog, type ChangelogFeed } from "../lib/changelog";
import { useI18n } from "../i18n";

/** Release notes, fetched once by App and again when the language changes. */
export function useChangelog() {
  const { locale } = useI18n();
  const [feed, setFeed] = useState<ChangelogFeed>(EMPTY_CHANGELOG);
  const [loading, setLoading] = useState(true);

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      setFeed(await fetchChangelog());
    } catch (e) {
      setFeed({ ...EMPTY_CHANGELOG, errors: [String(e)] });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload, locale]);

  return { feed, loading, reload };
}
