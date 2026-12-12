import { useState } from "react";
import { PageHead, PagePad, Tabs } from "trm-ui";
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
  return <PagePad width="wide">
    <div className={READ}>
      <PageHead title={areas.length === 1 ? t(`review.area.${area}`) : t("community.review")} back={onBack} />
      {areas.length > 1 ? <div className="mb-4 mt-3">
        <Tabs value={area} onChange={setArea} options={areas.map((id) => ({ id, label: t(`review.area.${id}`) }))} />
      </div> : null}
    </div>
    <CatalogTransition scope={area} order={areas}>
      <div className={WORKBENCHES.includes(area) ? undefined : READ}>
        {area === "submissions" && <ReviewSubmissions family={FAMILY} />}
        {(area === "reports" || area === "claims") && <ReviewModeration key={area} kind={area} onOpenModel={onOpenModel} />}
        {area === "sources" && <ReviewSources onOpenModel={onOpenModel} />}
        {area === "accounts" && <ReviewAccounts />}
        {area === "acceptance" && <ReviewAcceptance />}
        {area === "announcements" && <ReviewAnnouncements onChanged={onAnnouncementsChanged} />}
      </div>
    </CatalogTransition>
  </PagePad>;
}
