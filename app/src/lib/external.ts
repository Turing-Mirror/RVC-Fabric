import { invoke } from "./invoke";

function isTauri(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

/** Open a link in the user's own browser. */
export async function openExternal(url: string): Promise<void> {
  if (!url) return;
  if (!isTauri()) {
    window.open(url, "_blank", "noopener,noreferrer");
    return;
  }
  await invoke("open_external", { url });
}
