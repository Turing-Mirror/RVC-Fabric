import { useCallback, useState } from "react";
import { ImageCropDialog, Leave, usePageActive, usePaneOn } from "trm-ui";
import { useI18n } from "../i18n";
import { coverDataUrl, pickCoverImage } from "../lib/voices";

/** The Community accepts avatars up to 256 KB; the dialog encodes a square image below it. */
const AVATAR_MAX_BYTES = 256 * 1024;

/** Picks an image, crops it square and hands the JPEG to `onSave`. Opens when `source` is set. */
export function CommunityAvatarDialog({ source, onClose, onSave }: {
  source?: string;
  onClose: () => void;
  onSave: (dataUrl: string) => Promise<void>;
}) {
  const { t } = useI18n();
  const paneActive = usePaneOn();
  const pageActive = usePageActive();
  const loadImage = useCallback(async () => source ?? "", [source]);
  return (
    <Leave>
      {source && paneActive && pageActive ? (
        <ImageCropDialog
          name={t("community.avatar")}
          ratios={["1:1"]}
          maxBytes={AVATAR_MAX_BYTES}
          pickImage={async () => {
            const path = await pickCoverImage();
            return path ? coverDataUrl(path) : null;
          }}
          loadInitialImage={loadImage}
          onClose={onClose}
          onSave={onSave}
        />
      ) : null}
    </Leave>
  );
}

/** Opens the system picker and returns the chosen image for the dialog, or undefined. */
export function useAvatarPicker() {
  const [source, setSource] = useState<string>();
  async function pick() {
    const path = await pickCoverImage();
    if (path) setSource(await coverDataUrl(path));
  }
  return { source, pick, close: () => setSource(undefined) };
}
