import { contentFor } from "../lib/diagnostics";
import { useEffect, useMemo, useState } from "react";
import { DownloadList, type DownloadListItem } from "trm-ui";
import { useI18n } from "../i18n";
import {
  cancelEngineCoreDownload,
  cancelExtraDownload,
  dismissFinished,
  dismissJob,
  useExtraJobs,
  type DownloadJob,
} from "../lib/extraJobs";
import { cancelStoreJob, storeJobLabel, useStoreJobs } from "../lib/storeJobs";

type Props = {
  activePage: string;
  orbSlot?: number;
  onOpenCommunityPage: () => void;
  onOpenDownloads: () => void;
};

const STORE_PREFIX = "store:";
const EXTRA_PREFIX = "extra:";

function jobItem(job: DownloadJob): DownloadListItem {
  const percent = job.percent ?? (job.total ? ((job.done ?? 0) / job.total) * 100 : undefined);
  return {
    id: job.id,
    title: job.label,
    status: job.phase,
    percent,
    message: job.phase === "error" ? contentFor(job.error || "", "download").title : job.message,
  };
}

/**
 * 下载列表小球。社区页之外有下载时停在左下角，点开列出引擎资源、附加资源和
 * 角色包的全部下载，每项单独取消。全部成功结束后自动收起；有失败时留在原地
 * 并亮红点，直到用户移除。
 */
export function CommunityDownloadOrb({
  activePage,
  orbSlot = 0,
  onOpenCommunityPage,
  onOpenDownloads,
}: Props) {
  useI18n();
  const store = useStoreJobs();
  const extras = useExtraJobs();
  const [minimized, setMinimized] = useState(true);

  const items = useMemo<DownloadListItem[]>(() => {
    const list = extras.jobs.map(jobItem);
    for (const id of store.running) {
      const p = store.prog[id];
      list.push({
        id: STORE_PREFIX + id,
        title: storeJobLabel(id),
        status: "run",
        percent: p?.percent,
        message: p?.message,
      });
    }
    for (const id of store.queued) {
      list.push({ id: STORE_PREFIX + id, title: storeJobLabel(id), status: "queued" });
    }
    return list;
  }, [extras.jobs, store.running, store.queued, store.prog]);

  const running = items.some((item) => item.status === "run" || item.status === "queued" || item.status === "cancelling");
  const failed = items.some((item) => item.status === "error");

  // 全部成功结束：自动清掉，小球随之收起。有失败的留着给用户看。
  useEffect(() => {
    if (!running && !failed && extras.jobs.length > 0) dismissFinished();
  }, [running, failed, extras.jobs.length]);

  const open = activePage !== "community" && items.length > 0;

  const cancel = (id: string) => {
    if (id.startsWith(STORE_PREFIX)) cancelStoreJob(id.slice(STORE_PREFIX.length));
    else if (id === "core") cancelEngineCoreDownload();
    else if (id.startsWith(EXTRA_PREFIX)) cancelExtraDownload(id.slice(EXTRA_PREFIX.length));
  };

  const hasExtras = extras.jobs.length > 0;
  return (
    <DownloadList
      open={open}
      items={items}
      minimized={minimized}
      onMinimizedChange={setMinimized}
      onCancel={cancel}
      onDismiss={dismissJob}
      onClearFinished={dismissFinished}
      onOpenPage={() => {
        setMinimized(true);
        if (hasExtras) onOpenDownloads();
        else onOpenCommunityPage();
      }}
      slot={orbSlot}
      bottom={92}
    />
  );
}
