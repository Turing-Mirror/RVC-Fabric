import { useEffect, useState } from "react";
import { invoke } from "../lib/invoke";
import { setSubmissionsAccount, submissionsAccount } from "../lib/submissionsCache";
import { Avatar, ConfirmDialog, useMenu, useNotify, type MenuItem } from "trm-ui";
import { dataUrlBytes, publication, publicationError, type Permissions } from "../lib/communityPublication";
import { useCommunityError } from "./review/useReviewPage";
import { CommunityAvatarDialog, useAvatarPicker } from "./CommunityAvatarDialog";
import { useI18n } from "../i18n";
import { openExternal } from "../lib/external";
import { Btn } from "./ui";

type CommunityLinks = { enabled: boolean; accountUrl: string | null };
type AccountStatus = {
  signedIn: boolean;
  authorId: string | null;
  displayName: string | null;
  email: string | null;
  offline: boolean;
};
type AccountAction = "sign_in" | "sign_out";

export function useCommunityAccount() {
  const [links, setLinks] = useState<CommunityLinks>();
  const [account, setAccount] = useState<AccountStatus>();
  const [loading, setLoading] = useState(true);
  const [action, setAction] = useState<AccountAction>();
  const [permissions, setPermissions] = useState<Permissions>();
  const { t } = useI18n();
  const { tip } = useNotify();
  const fail = useCommunityError();
  const [permissionsLoad, setPermissionsLoad] = useState(0);
  const signedIn = Boolean(account?.signedIn);
  const authorId = account?.authorId;

  // The reviewer and announcer roles and the avatar belong to the signed-in account; they reset when it changes.
  // A failed read stays silent and is tried again when the community page refreshes.
  useEffect(() => setPermissions(undefined), [signedIn, authorId]);
  useEffect(() => {
    if (!signedIn) return;
    let active = true;
    void publication<Permissions>({ action: "permissions" })
      .then((value) => { if (active) setPermissions(value); })
      .catch(() => {});
    return () => { active = false; };
  }, [signedIn, authorId, permissionsLoad]);

  /** Saves or removes the avatar; failures show in the error notice. Returns whether it succeeded. */
  async function changeAvatar(dataUrl: string | null) {
    try {
      const next = dataUrl
        ? await publication<Permissions>({ action: "avatar", bytes: dataUrlBytes(dataUrl) })
        : await publication<Permissions>({ action: "remove_avatar" });
      setPermissions((value) => value && { ...value, avatarId: next.avatarId ?? null, avatarUrl: next.avatarUrl });
      tip(t(dataUrl ? "community.avatarSaved" : "community.avatarRemoved"));
      return true;
    } catch (error) {
      fail(error, dataUrl ? publicationError(error, "avatar") : undefined);
      return false;
    }
  }

  useEffect(() => {
    if (!("__TAURI_INTERNALS__" in window)) return;
    let active = true;
    async function load() {
      try {
        const next = await invoke<CommunityLinks>("community_links");
        if (!active || !next.enabled) return;
        setLinks(next);
        const status = await invoke<AccountStatus>("community_account_status");
        if (active) {
          setSubmissionsAccount(submissionsAccount(status));
          setAccount(status);
        }
      } catch {
        // A missing session still lets the user sign in.
      } finally {
        if (active) setLoading(false);
      }
    }
    void load();
    return () => { active = false; };
  }, []);

  async function run(next: AccountAction) {
    setAction(next);
    try {
      const status = await invoke<AccountStatus>(next === "sign_in" ? "community_account_sign_in" : "community_account_sign_out");
      setSubmissionsAccount(submissionsAccount(status));
      setAccount(status);
    } catch (error) {
      if (typeof error === "object" && error !== null && "code" in error && error.code === "canceled") return;
      tip(t(next === "sign_in" ? "community.signInFailed" : "community.signOutFailed"));
    } finally {
      setAction(undefined);
    }
  }

  return { links, account, loading, action, run, permissions, changeAvatar, refreshPermissions: () => setPermissionsLoad((n) => n + 1) };
}

export type CommunityAccount = ReturnType<typeof useCommunityAccount>;

export function CommunityActions({ auth, onPublish, onSubmissions, onAuthor, onReview }: {
  auth: CommunityAccount;
  onPublish: () => void;
  onSubmissions: () => void;
  onAuthor: () => void;
  onReview: () => void;
}) {
  const { t } = useI18n();
  const { tip } = useNotify();
  const menu = useMenu();
  const picker = useAvatarPicker();
  const [removing, setRemoving] = useState<"confirm" | "busy">();
  const { links, account, loading, action, run, permissions, changeAvatar } = auth;
  if (!links) return null;

  const name = account?.displayName || account?.email || t("community.account");
  const items: MenuItem[] = [];
  if (account?.email && account.email !== name) {
    items.push({ id: "email", label: account.email, disabled: true });
  }
  items.push({ id: "submissions", label: t("community.submissions"), onSelect: onSubmissions });
  if (account?.authorId) items.push({ id: "author", label: t("s.voiceLinkAuthor"), onSelect: onAuthor });
  if (permissions?.reviewer || permissions?.announcer) items.push({ id: "review", label: t("community.review"), onSelect: onReview });
  if (permissions) {
    items.push({
      id: "avatar", label: t(permissions.avatarId ? "community.changeAvatar" : "community.setAvatar"),
      onSelect: () => void picker.pick().catch(() => tip(t("publication.coverError"))),
    });
    if (permissions.avatarId) items.push({ id: "removeAvatar", label: t("community.removeAvatar"), onSelect: () => setRemoving("confirm") });
  }
  if (links.accountUrl) {
    const url = links.accountUrl;
    items.push({
      id: "account", label: t("community.manageAccount"),
      onSelect: () => void openExternal(url).catch(() => tip(t("community.linkFailed"))),
    });
  }
  items.push({ id: "signOut", label: t("community.signOut"), onSelect: () => void run("sign_out") });

  return (
    <>
      <Btn onClick={onPublish}>{t("community.publish")}</Btn>
      {account?.signedIn ? (
        <Btn busy={action === "sign_out"} ariaLabel={name} onClick={(event) => menu.open(event.currentTarget, items)}>
          <span className="flex items-center gap-2">
            <Avatar name={name} src={permissions?.avatarUrl} size={20} />
            <span className="block max-w-40 truncate" title={name}>{name}</span>
          </span>
        </Btn>
      ) : (
        <Btn disabled={loading} busy={action === "sign_in"} onClick={() => void run("sign_in")}>{t("community.signIn")}</Btn>
      )}
      {menu.node}
      <CommunityAvatarDialog source={picker.source} onClose={picker.close}
        onSave={async (dataUrl) => { if (await changeAvatar(dataUrl)) picker.close(); }} />
      <ConfirmDialog open={Boolean(removing)} title={t("community.removeAvatar")} text={t("community.removeAvatarText")} danger
        busy={removing === "busy"} confirm={t("community.removeAvatar")}
        onClose={() => setRemoving(undefined)}
        onConfirm={() => {
          setRemoving("busy");
          void changeAvatar(null).then((done) => setRemoving(done ? undefined : "confirm"));
        }} />
    </>
  );
}
