/**
 * Updates from the published releases (0.6.0, Tauri's official updater).
 *
 * The desktop app asks GitHub for latest.json (printflow-releases), and only
 * installs an update signed with the owner's private key: a changed or fake
 * file is refused. PrintFlow never updates by itself; the Owner/Admin presses
 * "Update now". Without internet the check simply finds nothing.
 */
import { getVersion } from "@tauri-apps/api/app";
import { check, type DownloadEvent, type Update } from "@tauri-apps/plugin-updater";

export interface AvailableUpdate {
  version: string;
  notes: string | null;
  update: Update;
}

export function currentVersion(): Promise<string> {
  return getVersion();
}

/** A newer signed version, or null (none, or no internet: `quiet` hides errors). */
export async function findUpdate({ quiet }: { quiet: boolean }): Promise<AvailableUpdate | null> {
  try {
    const update = await check({ timeout: 15_000 });
    if (!update) return null;
    return { version: update.version, notes: update.body ?? null, update };
  } catch (error) {
    if (quiet) return null;
    console.info("Update check failed", error instanceof Error ? error.message : String(error));
    throw new Error("PrintFlow could not check for updates. Is this PC connected to the internet?");
  }
}

/** Download, check the signature and install; PrintFlow closes and the installer restarts it. */
export async function installUpdate(available: AvailableUpdate, onProgress: (percent: number | null) => void): Promise<void> {
  let total = 0;
  let received = 0;
  await available.update.downloadAndInstall((event: DownloadEvent) => {
    if (event.event === "Started") total = event.data.contentLength ?? 0;
    if (event.event === "Progress") {
      received += event.data.chunkLength;
      onProgress(total ? Math.min(100, Math.round((received / total) * 100)) : null);
    }
    if (event.event === "Finished") onProgress(100);
  });
}
