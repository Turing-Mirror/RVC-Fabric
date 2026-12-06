import { useEffect, useState } from "react";
import { ConfirmDialog, Field, Group, SegmentControl, Tag, TextArea, TextInput, useNotify } from "trm-ui";
import { useI18n } from "../../i18n";
import { admin, type Badge, type SourceCheck } from "../../lib/communityReview";
import { Btn } from "../ui";
import { useCommunityError } from "./useReviewPage";

const SOURCE_STATES = ["source_changed", "unavailable", "auth_required", "rate_limited"];

/** Downloads whose source stopped working. Opening one shows the work. */
export function ReviewSources({ onOpenModel }: { onOpenModel: (id: string, title: string) => void }) {
  const { t, locale } = useI18n();
  const fail = useCommunityError();
  const [items, setItems] = useState<SourceCheck[]>();
  const [reload, setReload] = useState(0);
  useEffect(() => {
    let current = true;
    void admin<{ items: SourceCheck[] }>("GET", ["source-checks"])
      .then((value) => { if (current) setItems(value.items); })
      .catch((error) => { if (current) fail(error); });
    return () => { current = false; };
  }, [reload, fail]);
  const refresh = <div className="mb-2 flex justify-end"><Btn text onClick={() => setReload((n) => n + 1)}>{t("s.38108eaa1d")}</Btn></div>;
  if (!items) return refresh;
  if (!items.length) return <>{refresh}<p className="py-6 text-[13px] text-[var(--help)]">{t("review.empty")}</p></>;
  return <>{refresh}<Group>
    <div className="divide-y divide-[var(--hairline)]">
      {items.map((item) => <div key={item.sourceId} className="flex flex-wrap items-center gap-3 py-3 text-[13px]">
        <strong className="min-w-0 flex-1 truncate">{item.title}</strong>
        <Tag tone="warn">{t(`review.sourceState.${SOURCE_STATES.includes(item.state) ? item.state : "unavailable"}`)}</Tag>
        {item.checkedAt && <span className="text-[11.5px] text-[var(--meta)]">
          {new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(new Date(item.checkedAt))}
        </span>}
        <Btn text onClick={() => onOpenModel(item.assetId, item.title)}>{t("review.openAsset")}</Btn>
      </div>)}
    </div>
  </Group></>;
}

type BadgeKind = Badge["kind"];
type Pending = { kind: "revoke" | "avatar"; userId: string };

/** Verification badges and avatar removal, both by account id. */
export function ReviewAccounts() {
  const { t } = useI18n();
  const { tip } = useNotify();
  const fail = useCommunityError();
  const [badges, setBadges] = useState<Badge[]>();
  const [reload, setReload] = useState(0);
  const [userId, setUserId] = useState("");
  const [kind, setKind] = useState<BadgeKind>("verified");
  const [organization, setOrganization] = useState("");
  const [organizationEn, setOrganizationEn] = useState("");
  const [avatarUser, setAvatarUser] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState<"grant" | "confirm">();
  const [pending, setPending] = useState<Pending>();

  useEffect(() => {
    let current = true;
    void admin<{ items: Badge[] }>("GET", ["badges"])
      .then((value) => { if (current) setBadges(value.items); })
      .catch((error) => { if (current) fail(error); });
    return () => { current = false; };
  }, [reload, fail]);

  async function run(step: "grant" | "confirm", action: () => Promise<unknown>, done: string) {
    setBusy(step);
    try {
      await action();
      tip(t(done));
      setReload((n) => n + 1);
      setPending(undefined);
    } catch (error) {
      fail(error);
    } finally {
      setBusy(undefined);
    }
  }
  const id = userId.trim();
  const confirmText = pending?.kind === "avatar"
    ? t("review.removeAvatarText", { id: pending.userId })
    : t("review.revokeBadgeText", { id: pending?.userId ?? "" });

  return <div className="max-w-[var(--page-w-read)] space-y-6">
    <Group>
      <div className="space-y-4 py-4">
        <Field label={t("review.accountId")} control={<TextInput aria-label={t("review.accountId")} value={userId} onChange={setUserId} maxLength={200} disabled={Boolean(busy)} />} />
        <Field label={t("review.badgeKind")} control={<SegmentControl value={kind} onChange={setKind}
          options={(["verified", "affiliate"] as const).map((value) => ({ id: value, label: t(`review.badge.${value}`) }))} />} />
        <Field label={t("review.organization")} control={<TextInput aria-label={t("review.organization")} value={organization} onChange={setOrganization} maxLength={200} disabled={Boolean(busy)} />} />
        <Field label={t("review.organizationEn")} control={<TextInput aria-label={t("review.organizationEn")} value={organizationEn} onChange={setOrganizationEn} maxLength={200} disabled={Boolean(busy)} />} />
        <Btn primary busy={busy === "grant"} disabled={Boolean(busy) || !id || !organization.trim()} onClick={() => void run("grant", () => admin("PUT", ["badges", id], {
          body: { kind, organization: organization.trim(), organizationEn: organizationEn.trim() || undefined },
        }), "review.saved")}>{t("review.grantBadge")}</Btn>
      </div>
    </Group>
    <div className="flex justify-end"><Btn text onClick={() => setReload((n) => n + 1)}>{t("s.38108eaa1d")}</Btn></div>
    {badges && <Group>
      <div className="divide-y divide-[var(--hairline)]">
        {badges.map((badge) => <div key={badge.userId} className="flex flex-wrap items-center gap-3 py-3 text-[13px]">
          <Tag tone="accent">{t(`review.badge.${badge.kind}`)}</Tag>
          <strong className="min-w-0 flex-1 truncate">{badge.organization}</strong>
          <span className="break-all text-[11.5px] text-[var(--meta)]">{badge.userId}</span>
          <Btn text danger onClick={() => setPending({ kind: "revoke", userId: badge.userId })}>{t("review.revokeBadge")}</Btn>
        </div>)}
        {!badges.length && <p className="py-3 text-[13px] text-[var(--help)]">{t("review.noBadges")}</p>}
      </div>
    </Group>}
    <Group>
      <div className="space-y-4 py-4">
        <Field label={t("review.accountId")} control={<TextInput aria-label={t("review.accountId")} value={avatarUser} onChange={setAvatarUser} maxLength={200} disabled={Boolean(busy)} />} />
        <Field label={t("review.reason")} control={<TextArea aria-label={t("review.reason")} value={reason} onChange={setReason} rows={2} maxLength={1000} disabled={Boolean(busy)} />} />
        <Btn danger disabled={Boolean(busy) || !avatarUser.trim() || !reason.trim()}
          onClick={() => setPending({ kind: "avatar", userId: avatarUser.trim() })}>{t("review.removeAvatar")}</Btn>
      </div>
    </Group>
    <ConfirmDialog open={Boolean(pending)} title={t(pending?.kind === "avatar" ? "review.removeAvatar" : "review.revokeBadge")}
      text={confirmText} danger busy={busy === "confirm"} confirm={t(pending?.kind === "avatar" ? "review.removeAvatar" : "review.revokeBadge")}
      onClose={() => setPending(undefined)}
      onConfirm={() => {
        const target = pending!;
        void run("confirm", () => target.kind === "avatar"
          ? admin("DELETE", ["avatars", target.userId], { body: { reason: reason.trim() } })
          : admin("DELETE", ["badges", target.userId]), target.kind === "avatar" ? "review.avatarRemoved" : "review.saved");
      }} />
  </div>;
}

type Inventory = { assetIds: string[]; submissionIds: string[]; uploads: unknown[]; reportIds: string[]; claimIds: string[] };

/** Removes one acceptance test batch after showing what it contains. */
export function ReviewAcceptance() {
  const { t } = useI18n();
  const { tip } = useNotify();
  const fail = useCommunityError();
  const [batch, setBatch] = useState("");
  const [inventory, setInventory] = useState<Inventory>();
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const id = batch.trim();
  const count = inventory
    ? inventory.assetIds.length + inventory.submissionIds.length + inventory.uploads.length + inventory.reportIds.length + inventory.claimIds.length
    : 0;

  async function load(remove: boolean) {
    setBusy(true);
    try {
      const result = await admin<Inventory>(remove ? "POST" : "GET", remove ? ["acceptance", id, "cleanup"] : ["acceptance", id]);
      setInventory(remove ? undefined : result);
      if (remove) {
        setConfirming(false);
        tip(t("review.cleaned"));
      }
    } catch (error) {
      fail(error);
    } finally {
      setBusy(false);
    }
  }

  return <div className="max-w-[var(--page-w-read)]">
    <Group>
      <div className="space-y-4 py-4">
        <Field label={t("review.batchId")} control={<TextInput aria-label={t("review.batchId")} value={batch}
          onChange={(value) => { setBatch(value); setInventory(undefined); }} maxLength={64} disabled={busy} />} />
        <Btn busy={busy && !inventory} disabled={busy || !id} onClick={() => void load(false)}>{t("review.preview")}</Btn>
        {inventory && <>
          <p className="m-0 text-[13px]">{t("review.inventory", {
            assets: inventory.assetIds.length, submissions: inventory.submissionIds.length, uploads: inventory.uploads.length,
            reports: inventory.reportIds.length, claims: inventory.claimIds.length,
          })}</p>
          <Btn danger disabled={busy || !count} onClick={() => setConfirming(true)}>{t("review.cleanup")}</Btn>
        </>}
      </div>
    </Group>
    <ConfirmDialog open={confirming} title={t("review.cleanup")} text={t("review.cleanupText", { id })} danger busy={busy}
      confirm={t("review.cleanup")} onClose={() => setConfirming(false)} onConfirm={() => void load(true)} />
  </div>;
}
