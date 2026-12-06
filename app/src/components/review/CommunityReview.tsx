import { useState } from "react";
import { PageHead, PagePad, SegmentControl } from "trm-ui";
import { useI18n } from "../../i18n";
import { FAMILY } from "../../lib/communityReviewScope";
import { ReviewSubmissions } from "./ReviewSubmissions";
import { ReviewModeration } from "./ReviewModeration";
import { ReviewAcceptance, ReviewAccounts, ReviewSources } from "./ReviewAccounts";

const AREAS = ["submissions", "reports", "claims", "sources", "accounts", "acceptance"] as const;
type Area = (typeof AREAS)[number];

/** The reviewer workspace. Only accounts the Community marks as reviewers see the entry. */
export function CommunityReview({ onBack, onOpenModel }: { onBack: () => void; onOpenModel: (id: string, title: string) => void }) {
  const { t } = useI18n();
  const [area, setArea] = useState<Area>("submissions");
  return <PagePad width="wide">
    <PageHead title={t("community.review")} back={onBack} />
    <SegmentControl className="mb-4 mt-3" value={area} onChange={setArea}
      options={AREAS.map((id) => ({ id, label: t(`review.area.${id}`) }))} />
    {area === "submissions" && <ReviewSubmissions family={FAMILY} />}
    {(area === "reports" || area === "claims") && <ReviewModeration key={area} kind={area} onOpenModel={onOpenModel} />}
    {area === "sources" && <ReviewSources onOpenModel={onOpenModel} />}
    {area === "accounts" && <ReviewAccounts />}
    {area === "acceptance" && <ReviewAcceptance />}
  </PagePad>;
}
