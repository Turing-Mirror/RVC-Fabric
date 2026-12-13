import { useLayoutEffect, useRef, useState, type RefObject } from "react";
import { PageHead, PagePad, Tabs, usePageActive, usePaneOn } from "trm-ui";
import { CatalogTransition } from "../CatalogTransition";
import { useI18n } from "../../i18n";
import type { Permissions } from "../../lib/communityPublication";
import { FAMILY } from "../../lib/communityReviewScope";
import { ReviewSubmissions } from "./ReviewSubmissions";
import { ReviewModeration } from "./ReviewModeration";
import { ReviewAcceptance, ReviewAccounts, ReviewSources } from "./ReviewAccounts";
import { ReviewAnnouncements } from "./ReviewAnnouncements";

const REVIEW_AREAS = ["submissions", "reports", "claims", "sources", "accounts", "acceptance"] as const;
const AREAS = [...REVIEW_AREAS, "announcements"] as const;
type Area = (typeof AREAS)[number];
/** The queues need the wide page; the head and the other areas are centered at the reading width, like Settings. */
const WORKBENCHES: readonly Area[] = ["submissions", "reports", "claims"];
const READ = "mx-auto max-w-[calc(var(--page-w-read)-60px)] max-[1020px]:max-w-[calc(var(--page-w-read)-44px)] max-[720px]:max-w-none";
/** Below this the queue's detail has no room; the page scrolls instead. */
const QUEUE_MIN = 320;
/** Used until the first measurement. */
const QUEUE_FALLBACK = "min(720px, calc(100dvh - 210px))";

/**
 * The height a queue can take from the top of `stage` to the bottom of the page without the page scrolling as well.
 * Measured, because the title bar, the dock and wrapped tabs differ between apps, languages and window sizes.
 * `stage` sits directly in the page padding, and `head` is watched for tabs that wrap.
 */
function useQueueHeight(stage: RefObject<HTMLDivElement | null>, head: RefObject<HTMLDivElement | null>, active: boolean) {
  const [height, setHeight] = useState<number>();
  useLayoutEffect(() => {
    const el = stage.current;
    const pad = el?.parentElement;
    const page = el?.closest<HTMLElement>("[data-page-scroll]");
    if (!el || !pad || !page || !active) return;
    const measure = () => {
      const box = page.getBoundingClientRect();
      if (!box.height || !el.getClientRects().length) return;
      const top = el.getBoundingClientRect().top - box.top + page.scrollTop;
      const bottom = parseFloat(getComputedStyle(pad).paddingBottom) || 0;
      setHeight(Math.floor(Math.max(QUEUE_MIN, box.height - top - bottom)));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(page);
    if (head.current) observer.observe(head.current);
    return () => observer.disconnect();
  }, [stage, head, active]);
  return height;
}

/** The reviewer workspace. Reviewers see the review areas, announcers the announcements. */
export function CommunityReview({ permissions, onBack, onOpenModel, onAnnouncementsChanged }: {
  permissions: Permissions;
  onAnnouncementsChanged?: () => void;
  onBack: () => void;
  onOpenModel: (id: string, title: string) => void;
}) {
  const { t } = useI18n();
  const areas = AREAS.filter((id) => id === "announcements" ? permissions.announcer : permissions.reviewer);
  const [picked, setArea] = useState<Area>(areas[0] ?? "submissions");
  const area = areas.includes(picked) ? picked : areas[0];
  const queue = WORKBENCHES.includes(area);
  const paneOn = usePaneOn();
  const pageActive = usePageActive();
  const stageRef = useRef<HTMLDivElement>(null);
  const headRef = useRef<HTMLDivElement>(null);
  // Measured again whenever the review page comes back into view.
  const queueHeight = useQueueHeight(stageRef, headRef, queue && paneOn && pageActive);
  return <PagePad width="wide">
    <div ref={headRef} className={READ}>
      <PageHead title={areas.length === 1 ? t(`review.area.${area}`) : t("community.review")} back={onBack} />
      {areas.length > 1 ? <div className="mb-4 mt-3">
        <Tabs value={area} onChange={setArea} options={areas.map((id) => ({ id, label: t(`review.area.${id}`) }))} />
      </div> : null}
    </div>
    <div ref={stageRef}><CatalogTransition scope={area} order={areas} still={queue}>
      <div className={queue ? undefined : READ} style={queue ? { height: queueHeight ?? QUEUE_FALLBACK } : undefined}>
        {area === "submissions" && <ReviewSubmissions family={FAMILY} />}
        {(area === "reports" || area === "claims") && <ReviewModeration key={area} kind={area} onOpenModel={onOpenModel} />}
        {area === "sources" && <ReviewSources onOpenModel={onOpenModel} />}
        {area === "accounts" && <ReviewAccounts />}
        {area === "acceptance" && <ReviewAcceptance />}
        {area === "announcements" && <ReviewAnnouncements onChanged={onAnnouncementsChanged} />}
      </div>
    </CatalogTransition></div>
  </PagePad>;
}
