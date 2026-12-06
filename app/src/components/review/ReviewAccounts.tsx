import { useEffect, useState } from "react";
import { ConfirmDialog, Field, Group, SegmentControl, Tag, TextArea, TextInput, useNotify } from "trm-ui";
import { useI18n } from "../../i18n";
import { publicationError } from "../../lib/communityPublication";
import { admin, type Badge, type SourceCheck } from "../../lib/communityReview";
import { Btn } from "../ui";

/** Downloads whose source stopped working. Opening one shows the voice. */
export function ReviewSources({ onOpenModel }: { onOpenModel: (id: string, title: string) => void }) {
  const { t, locale } = useI18n();
  const { tip } = useNotify();
  const [items, setItems] = useState<SourceCheck[]>();
  useEffect(() => {
    let current = true;
    void admin<{ items: SourceCheck[] }>("GET", ["source-checks"])
      .then((value) => { if (current) setItems(value.items); })
      .catch((error) => { if (current) tip(publicationError(error, "list")); });
    return () => { current = false; };
  }, [tip]);
  if (items && !items.length) return <p className="py-6 text-[13px] text-[var(--help)]">{t("review.empty")}</p>;
  return <Group>
    <div className="divide-y divide-[var(--hairline)]">
      {(items ?? []).map((item) => <div key={item.sourceId} className="flex flex-wrap items-center gap-3 py-3 text-[13px]">
        <strong className="min-w-0 flex-1 truncate">{item.title}</strong>
        <Tag tone="warn">{item.error || item.state}</Tag>
        {item.checkedAt && <span className="text-[11.5px] text-[var(--meta)]">
          {new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(new Date(item.checkedAt))}
        </span>}
        <Btn text onClick={() => onOpenModel(item.assetId, item.title)}>{t("review.openAsset")}</Btn>
      </div>)}
    </div>
  </Group>;
}

type BadgeKind = Badge["kind"];

/** Verification badges and avatar removal, both by account id. */
export function ReviewAccounts() {
  const { t } = useI18n();
  const { tip } = useNotify();
  const [badges, setBadges] = useState<Badge[]>([]);
  const [reload, setReload] = useState(0);
  const [userId, setUserId] = useState("");
  const [kind, setKind] = useState<BadgeKind>("verified");
  const [organization, setOrganization] = useState("");
  const [organizationEn, setOrganizationEn] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [revoking, setRevoking] = useState<string>();

  useEffect(() => {
    let current = true;
    void admin<{ items: Badge[] }>("GET", ["badges"])
      .then((value) => { if (current) setBadges(value.items); })
      .catch((error) => { if (current) tip(publicationError(error, "list")); });
    return () => { current = false; };
  }, [reload, tip]);

  async function run(action: () => Promise<unknown>, done: string) {
    setBusy(true);
    try {
      await action();
      tip(t(done));
      setReload((n) => n + 1);
    } catch (error) {
      tip(publicationError(error, "list"));
    } finally {
      setBusy(false);
    }
  }
  const id = userId.trim();

  return <div className="space-y-6">
    <Group>
      <div className="space-y-4 py-4">
        <Field label={t("review.accountId")} control={<TextInput aria-label={t("review.accountId")} value={userId} onChange={setUserId} maxLength={200} disabled={busy} />} />
        <Field label={t("review.badgeKind")} control={<SegmentControl value={kind} onChange={setKind}
          options={(["verified", "affiliate"] as const).map((value) => ({ id: value, label: t(`review.badge.${value}`) }))} />} />
        <Field label={t("review.organization")} control={<TextInput aria-label={t("review.organization")} value={organization} onChange={setOrganization} maxLength={200} disabled={busy} />} />
        <Field label={t("review.organizationEn")} control={<TextInput aria-label={t("review.organizationEn")} value={organizationEn} onChange={setOrganizationEn} maxLength={200} disabled={busy} />} />
        <Btn primary busy={busy} disabled={busy || !id || !organization.trim()} onClick={() => void run(() => admin("PUT", ["badges", id], {
          body: { kind, organization: organization.trim(), organizationEn: organizationEn.trim() || undefined },
        }), "review.saved")}>{t("review.grantBadge")}</Btn>
        <Field label={t("review.reason")} control={<TextArea aria-label={t("review.reason")} value={reason} onChange={setReason} rows={2} maxLength={1000} disabled={busy} />} />
        <Btn danger busy={busy} disabled={busy || !id || !reason.trim()} onClick={() => void run(() => admin("DELETE", ["avatars", id], {
          body: { reason: reason.trim() },
        }), "review.avatarRemoved")}>{t("review.removeAvatar")}</Btn>
      </div>
    </Group>
    <Group>
      <div className="divide-y divide-[var(--hairline)]">
        {badges.map((badge) => <div key={badge.userId} className="flex flex-wrap items-center gap-3 py-3 text-[13px]">
          <Tag tone="accent">{t(`review.badge.${badge.kind}`)}</Tag>
          <strong className="min-w-0 flex-1 truncate">{badge.organization}</strong>
          <span className="break-all text-[11.5px] text-[var(--meta)]">{badge.userId}</span>
          <Btn text danger onClick={() => setRevoking(badge.userId)}>{t("review.revokeBadge")}</Btn>
        </div>)}
        {!badges.length && <p className="py-3 text-[13px] text-[var(--help)]">{t("review.noBadges")}</p>}
      </div>
    </Group>
    <ConfirmDialog open={Boolean(revoking)} title={t("review.revokeBadge")} text={revoking ?? ""} danger busy={busy}
      confirm={t("review.revokeBadge")} onClose={() => setRevoking(undefined)}
      onConfirm={() => { const target = revoking!; setRevoking(undefined); void run(() => admin("DELETE", ["badges", target]), "review.saved"); }} />
  </div>;
}

type Inventory = { assetIds: string[]; submissionIds: string[]; uploads: unknown[]; reportIds: string[]; claimIds: string[] };

/** Removes one acceptance test batch after showing what it contains. */
export function ReviewAcceptance() {
  const { t } = useI18n();
  const { tip } = useNotify();
  const [batch, setBatch] = useState("");
  const [inventory, setInventory] = useState<Inventory>();
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const id = batch.trim();

  async function load(remove: boolean) {
    setBusy(true);
    try {
      const result = await admin<Inventory>(remove ? "POST" : "GET", remove ? ["acceptance", id, "cleanup"] : ["acceptance", id]);
      setInventory(remove ? undefined : result);
      if (remove) tip(t("review.cleaned"));
    } catch (error) {
      tip(publicationError(error, "list"));
    } finally {
      setBusy(false);
    }
  }

  return <Group>
    <div className="space-y-4 py-4">
      <Field label={t("review.batchId")} control={<TextInput aria-label={t("review.batchId")} value={batch}
        onChange={(value) => { setBatch(value); setInventory(undefined); }} maxLength={64} disabled={busy} />} />
      <Btn busy={busy && !inventory} disabled={busy || !id} onClick={() => void load(false)}>{t("review.preview")}</Btn>
      {inventory && <>
        <p className="m-0 text-[13px]">{t("review.inventory", {
          assets: inventory.assetIds.length, submissions: inventory.submissionIds.length, uploads: inventory.uploads.length,
        })}</p>
        <Btn danger busy={busy} disabled={busy || !inventory.assetIds.length} onClick={() => setConfirming(true)}>{t("review.cleanup")}</Btn>
      </>}
    </div>
    <ConfirmDialog open={confirming} title={t("review.cleanup")} text={id} danger busy={busy}
      confirm={t("review.cleanup")} onClose={() => setConfirming(false)}
      onConfirm={() => { setConfirming(false); void load(true); }} />
  </Group>;
}
