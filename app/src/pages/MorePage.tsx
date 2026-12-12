import { useErrorNoticeEffect } from "../components/ErrorNote";
import { diagnosticOf, errorSummary, errorWithTitle } from "../lib/diagnostics";
import { useEffect, useRef, useState } from "react";
import { usePageLeave } from "trm-ui";
import { invoke, invokeFor } from "../lib/invoke";
import { Block, Btn, Group, ListItem, PageHead, PagePad } from "../components/ui";
import { openOverlay, openTool } from "../components/ToolWindow";
import { QrDialog } from "../components/QrDialog";
import { MainGpuPicker, MAIN_GPU_AUTO, mainGpuTip } from "../components/MainGpuPicker";
import { openExternal } from "../lib/external";
import { allLinks } from "../lib/links";
import { tip } from "../lib/glossary";
import {
  runtimeRecommendation,
  runtimeVariantLabel,
  statusTitle,
} from "../lib/engine";
import type { EngineStatus, ProvisionStatus } from "../lib/engine";
import { t } from "../i18n/t";
import { useI18n } from "../i18n";
import { backendLabel as backendLabelOf } from "../lib/backend";
import { DiagnosticsDialog, type DiagReport } from "../components/DiagnosticsDialog";
import { FindingList, type Finding } from "../components/FindingList";
import { StorageSection } from "../components/StorageSection";
import { ApiSection } from "../components/ApiSection";
import { ConsultDialog } from "../components/ConsultDialog";
import { scheduleScrollToId, scrollPaneToId } from "../lib/scrollPane";
import { Leave } from "../components/Presence";
import { MobileSection } from "../components/MobileSection";
import type { MobileController } from "../hooks/useMobile";
import { joinClauses, listText } from "../lib/text";

/** 「申请专业优化」的开关。服务还没开放，先藏起来；整条链路（录音 → 转换 →
 *  打包）都已经在，开放时把它改成 true 即可，不要删代码。 */
const SHOW_CONSULT = false;

type Props = {
  mobile?: MobileController;
  status?: EngineStatus;
  provision?: ProvisionStatus;
  onForceKill?: () => void | Promise<void>;
  onOpenProvision?: () => void;
  /** 「下载模型」住在社区页，这里只有一个跳过去的入口。 */
  onOpenDownloadModels?: (reason?: string) => void;
  /**
   * 别处点「用不了？联系社区」跳过来时滚到「仓库与社媒」。
   *
   * 用计数而不是布尔：这一页很长，用户在同一页上再点一次也得再滚一次，
   * 只看布尔的话第二次点就什么都不会发生。
   */
  focusCommunityNonce?: number;
  /** 顶部导航直接进入「其他」时，把滚动位置重置到页首。 */
  resetScrollNonce?: number;
};

export function MorePage({
  mobile,
  status,
  provision,
  onForceKill,
  onOpenProvision,
  onOpenDownloadModels,
  focusCommunityNonce = 0,
  resetScrollNonce = 0,
}: Props = {}) {
  useI18n();
  // Where the UI itself is served from. Surfaced so a UI patch that did not
  // take effect is diagnosable instead of invisible (OTA strategy A).
  // 有二维码的社媒条目（QQ 群）点开的是图片，不是外链。
  const [qr, setQr] = useState<{ src: string; label: string } | null>(null);
  // Where the app thinks it is installed. The row below used to only describe
  // that this is resolved automatically, without ever showing the answer —
  // which is the first thing worth knowing when a report says "找不到 Runtime".
  const [root, setRoot] = useState<string | null>(null);
  const [logFile, setLogFile] = useState("");
  const [version, setVersion] = useState<string | null>(null);
  // 读取中写「正在读取」，读不到写「读取失败」，不用「—」占位
  const shownValue = (v: string | null) => (v === null ? t("s.valueLoading") : v || t("s.valueFailed"));

  const [busyMsg, setBusyMsg] = useState("");
  const [diagOpen, setDiagOpen] = useState(false);
  const [consultOpen, setConsultOpen] = useState(false);
  const [consultDone, setConsultDone] = useState("");
  // 主显卡。放在「补全运行时」旁边：装完运行时之后才谈得上用哪块卡算，
  // 而这一整块讲的就是「这台机器拿什么在跑」。
  const [mainGpu, setMainGpu] = useState<number>(MAIN_GPU_AUTO);
  const [gpuMsg, setGpuMsg] = useState("");
  const nvGpus = provision?.nvidia_gpus || [];

  /**
   * 引擎实际落在哪个后端上。
   *
   * 后端是自动降级的：CUDA 不可用就退 DirectML，再不行退 CPU。以前这条链路只写
   * 在 worker 日志里，界面上什么都看不到 —— 用户装的是 N 卡包、机器上插着 N 卡，
   * 实际跑在虚拟显示适配器上，最后报出来的是「显存不足」，跟显卡设置对不上号。
   */
  const backend = String(status?.compute_backend || "");
  const backendLabel = backend ? backendLabelOf(backend) : "";
  const backendDevice = String(status?.compute_device || "");
  const backendLine = backendLabel
    ? backendDevice && backendDevice !== backendLabel
      ? t("s.labelWithDetail", { v0: backendLabel, v1: backendDevice })
      : backendLabel
    : t("s.computeBackendIdle");
  // 装了 N 卡运行时却没用上 CUDA —— 这个矛盾我们判得出来，就别让用户自己猜。
  const backendMismatch =
    backend !== "" &&
    backend !== "cuda" &&
    String(provision?.installed_variant || "").startsWith("nvidia");

  const pickMainGpu = (v: number) => {
    setMainGpu(v);
    setGpuMsg("");
    void invoke("config_set", { patch: { main_gpu: v } })
      .then(() => setGpuMsg(t("s.9249d39bac")))
      .catch((e) => setGpuMsg(errorWithTitle(e, "s.gpuSaveFailed", "settings")));
  };

  // Both of these are 20–40s cold starts (torch/CUDA). Say so on the row
  // itself; a button that looks like it did nothing gets clicked again.
  const [legacyMsg, setLegacyMsg] = useState<{ panel?: string; webui?: string }>({});
  useErrorNoticeEffect(diagnosticOf(gpuMsg) ? gpuMsg : "", { key: "more-gpu", feature: "settings" });
  useErrorNoticeEffect(diagnosticOf(busyMsg) ? busyMsg : "", { key: "more-diag", feature: "other" });
  useErrorNoticeEffect(diagnosticOf(legacyMsg.panel) ? legacyMsg.panel : "", { key: "more-legacy-panel", feature: "enginestart" });
  useErrorNoticeEffect(diagnosticOf(legacyMsg.webui) ? legacyMsg.webui : "", { key: "more-legacy-webui", feature: "enginestart" });
  const openLegacy = async (which: "panel" | "webui") => {
    setLegacyMsg((m) => ({ ...m, [which]: t("s.4fe38132a0") }));
    try {
      const r = await invokeFor<{ message?: string; url?: string }>(
        "enginestart",
        which === "panel" ? "legacy_open_panel" : "legacy_open_webui",
      );
      setLegacyMsg((m) => ({ ...m, [which]: r?.message || t("s.0eeffdd75b") }));
      if (which === "webui" && r?.url) {
        // Gradio needs a few seconds to bind the port; opening immediately
        // lands on a connection-refused page.
        setTimeout(() => {
          void invoke("open_external", { url: r.url }).catch(() => {});
        }, 4000);
      }
    } catch (e) {
      setLegacyMsg((m) => ({
        ...m,
        [which]: errorWithTitle(e, "s.legacyStartFailed", "enginestart"),
      }));
    }
  };

  /**
   * 生成诊断包。先弹表单收「你是谁 / 什么问题」，再出包。
   *
   * 昵称、QQ、问题描述都可以留空 —— 那就退化成以前的行为，只是多了一个
   * 勾选框来决定跑不跑性能测试。
   */
  // 自助排查：跟诊断包里那份是同一套规则、同一份渲染。用户在这两处看到的
  // 应当是同一句话，否则「我这边写的是另一句」会变成新的一轮问答。
  const [checkState, setCheckState] = useState<
    "idle" | "running" | "done" | "failed"
  >("idle");
  const [findings, setFindings] = useState<Finding[]>([]);
  const runSelfCheck = async () => {
    setCheckState("running");
    try {
      const v = await invoke<Finding[]>("diagnostics_self_check");
      setFindings(Array.isArray(v) ? v : []);
      setCheckState("done");
    } catch {
      setFindings([]);
      setCheckState("failed");
    }
  };

  // 群里每一轮问答都从「你什么版本 / 什么显卡 / 什么后端」开始。这三样散在
  // 四个页面上，用户答不上来不是他的错。凑成一段纯文本，按一下复制。
  const [sumMsg, setSumMsg] = useState("");
  const copySummary = async () => {
    setSumMsg("");
    try {
      const text = await invoke<string>("diagnostics_summary_text");
      await navigator.clipboard.writeText(text);
      setSumMsg(t("s.sumCopied"));
    } catch {
      setSumMsg(t("s.sumCopyFailed"));
    }
  };

  const runDiagnostics = async (r: DiagReport) => {
    setDiagOpen(false);
    setBusyMsg(r.withPerf ? t("s.d7ae8f757e") : t("s.56ce781723"));
    try {
      const out = await invoke<{ path?: string; perf_note?: string }>(
        "diagnostics_build",
        {
          withPerf: r.withPerf,
          report: {
            nickname: r.nickname,
            qq: r.qq,
            description: r.description,
            shots: r.shots,
          },
        },
      );
      const note = out?.perf_note
        ? `${t("s.clauseSep")}${diagnosticOf(out.perf_note) ? errorSummary(out.perf_note) : out.perf_note}`
        : "";
      setBusyMsg(t("s.ae82b8cc23", { v0: out?.path ?? "", v1: note }));
    } catch (e) {
      setBusyMsg(errorWithTitle(e, "s.diagBuildFailed", "other"));
    }
  };
  // 页面常驻，每次回来副作用都会重新执行：已处理过的请求记下来，不再重复滚动。
  const communityDone = useRef(0);
  const topDone = useRef(0);
  usePageLeave(() => {
    setBusyMsg("");
    setSumMsg("");
    setGpuMsg("");
    setLegacyMsg({});
  });
  useEffect(() => {
    if (!focusCommunityNonce || communityDone.current === focusCommunityNonce) return;
    // 不用 scrollIntoView：换页时 PageHost 给整个面板挂了个 translate 动画，
    // 而 scrollIntoView 是按元素**变换后**的屏幕位置算的 —— 动画跑到哪就滚到
    // 哪，落点每次都不一样。offsetTop 不受 transform 影响，直接算给滚动容器。
    //
    // 还得等一拍：PageHost 换页时有个 useLayoutEffect 恢复这一页上次的滚动位置，
    // 同一帧里滚过去会被它抹掉。
    return scheduleScrollToId("more-community", 12, () => {
      communityDone.current = focusCommunityNonce;
    });
  }, [focusCommunityNonce]);

  useEffect(() => {
    if (!resetScrollNonce || topDone.current === resetScrollNonce) return;
    const id = window.setTimeout(() => {
      topDone.current = resetScrollNonce;
      const el = document.getElementById("more-community");
      const pane = el?.closest(".overflow-y-auto");
      if (pane instanceof HTMLElement) pane.scrollTop = 0;
    }, 60);
    return () => window.clearTimeout(id);
  }, [resetScrollNonce]);

  useEffect(() => {
    let alive = true;
    invoke<string>("product_root")
      .then((v) => alive && setRoot(v || ""))
      .catch(() => alive && setRoot(""));
    invoke<string>("shell_version")
      .then((v) => alive && setVersion(v || ""))
      .catch(() => alive && setVersion(""));
    invoke<string | null>("log_path")
      .then((v) => alive && setLogFile(v || ""))
      .catch(() => alive && setLogFile(""));
    invoke<Record<string, unknown>>("config_get")
      .then((c) => alive && setMainGpu(Number(c.main_gpu ?? MAIN_GPU_AUTO)))
      .catch(() => {
        /* 浏览器预览下没有配置 */
      });
    return () => {
      alive = false;
    };
  }, []);

  const delay = Number(status?.real_delay_ms || status?.delay_ms || 0);
  const infer = Number(status?.infer_ms || 0);
  const dsp =
    status?.dsp_only === true ||
    status?.function === "fx" ||
    status?.worker_kind === "dsp";
  const latency =
    status?.state === "running"
      ? dsp
        ? t("s.moreDelayDsp", { v0: delay, v1: infer })
        : t("s.4461ca9594", { v0: delay, v1: infer })
      : status?.worker_alive
        ? t("s.1a0db8dc43")
        : t("s.engineStopped");

  const gpus = provision?.gpus?.length
    ? listText(provision.gpus)
    : t("s.90b74980e4");
  const currentRuntimeRow = provision?.variants?.find(
    (row) => row.id === provision.installed_variant,
  );
  const runtimeLine = provision?.runtime_migration_required
    ? t("runtimeMigration.pending")
    : provision?.runtime_ready
    ? provision.installed_variant
      ? t("s.7dd9064298", {
          v0:
            runtimeVariantLabel(provision.installed_variant) ||
            provision.installed_variant,
        })
      : t("s.f2afde8960")
    : t("s.5abed96e7d");
  const runtimeButtonLabel = provision?.runtime_migration_required
    ? t("runtimeMigration.migrate")
    : currentRuntimeRow?.update_available
      ? t("runtimeActions.update")
      : provision?.need_provision
        ? t("runtimeActions.download")
        : t("runtimeActions.redownload");
  const runtimeRecommendationLine = provision
    ? runtimeRecommendation(provision)
    : "";

  return (
    <PagePad width="read">
      <PageHead title={t("s.1a26edf94a")} />
      <Block title={t("overlay.open")}>
        <Group><ListItem title={t("overlay.open")} titleTip={t("overlay.openHint")}
          right={<Btn onClick={openOverlay}>{t("s.65fc81e161")}</Btn>} /></Group>
      </Block>
      {mobile && <MobileSection mobile={mobile} />}
      <Block title={t("s.2a4080ad9f")}>
        <Group>
          <ListItem
            title={t("s.a8f48b775b")}
            right={
              <span className="text-[13px] text-[var(--ink-muted)]">{shownValue(version)}</span>
            }
          />
          <ListItem
            title={t("s.2a4b19a6b1")}
            right={
              <span
                className="text-[13px] text-[var(--ink-muted)] max-w-[300px] text-right truncate"
                title={root || undefined}
              >
                {shownValue(root)}
              </span>
            }
          />
          <ListItem
            title={t("s.cef8154370")}
            titleTip={tip(t("s.cef8154370"))}
            desc={
              runtimeRecommendationLine ||
              (status?.product_root ? String(status.product_root) : undefined)
            }
            right={
              <span className="text-[13px] text-[var(--ink-muted)]">{runtimeLine}</span>
            }
          />
          <ListItem
            title={t("s.f41830a38d")}
            right={
              <span className="text-[13px] text-[var(--ink-muted)] max-w-[220px] text-right truncate" title={gpus}>
                {gpus}
              </span>
            }
          />
          {/* 只有一块 N 卡时不显示：那时候「选哪块」是个假选择。 */}
          {nvGpus.length > 1 ? (
            <>
              <ListItem
                title={t("s.6b26feecc1")}
                titleTip={mainGpuTip()}
                desc={diagnosticOf(gpuMsg) ? undefined : gpuMsg || undefined}
                right={
                  <MainGpuPicker
                    gpus={nvGpus}
                    value={mainGpu}
                    onChange={pickMainGpu}
                  />
                }
              />
            </>
          ) : null}
          <ListItem
            title={t("s.computeBackend")}
            titleTip={t("s.computeBackendTip")}
            desc={backendMismatch ? t("s.computeBackendWarn") : undefined}
            right={
              <span
                className="text-[13px] text-[var(--ink-muted)] max-w-[220px] text-right truncate"
                title={backendLine}
              >
                {backendLine}
              </span>
            }
          />
          <ListItem
            title={t("s.07a1fa9790")}
            desc={
              provision?.download_supported
                ? provision.need_provision
                  ? t("s.eb033e6340")
                  : t("s.1148b67ccc")
                : t("s.63e829016e")
            }
            right={
              <span className="flex items-center gap-2">
                <span className="text-[13px] text-[var(--ink-muted)]">
                  {runtimeVariantLabel(provision?.recommended_variant) ||
                    provision?.recommended_variant ||
                    t("s.notDetected")}
                </span>
                {onOpenProvision ? (
                  <Btn onClick={onOpenProvision}>
                    {runtimeButtonLabel}
                  </Btn>
                ) : null}
              </span>
            }
          />
          <ListItem
            title={t("s.fbb8ddd570")}
            right={
              <span className="text-[13px] text-[var(--ink-muted)]">
                {status
                  ? joinClauses([statusTitle(status), !!status.pid && t("s.metaPid", { v0: String(status.pid) })])
                  : t("s.valueLoading")}
              </span>
            }
          />
          <ListItem
            title={t("s.746fcbb99c")}
            right={<span className="text-[13px] text-[var(--ink-muted)]">{latency}</span>}
          />
        </Group>
      </Block>
      <Block title={t("s.21093d185d")}>
        <Group>
          <ListItem
            title={t("s.8fd038283b")}
            titleTip={t("s.be70b437af")}
            right={<Btn onClick={() => openTool("separate")}>{t("s.65fc81e161")}</Btn>}
          />
          <ListItem
            title={t("s.ba65bd5595")}
            titleTip={t("s.6a71c2fde0")}
            right={<Btn onClick={() => openTool("train")}>{t("s.65fc81e161")}</Btn>}
          />
          <ListItem
            title={t("s.6f311c47fe")}
            titleTip={t("s.ba7bd6e071")}
            right={<Btn onClick={() => openTool("tts")}>{t("s.65fc81e161")}</Btn>}
          />
          {/* 入口留着（老用户是从这儿找它的），功能已经搬去社区页了。 */}
          <ListItem
            title={t("s.1252c81119")}
            titleTip={t("s.e197a257da")}
            right={
              <Btn onClick={() => onOpenDownloadModels?.()}>{t("s.65fc81e161")}</Btn>
            }
          />
        </Group>
      </Block>

      <StorageSection />
      <Block id="more-maint" title={t("s.72527e2f0e")}>
        <Group>
          <ListItem
            title={t("s.sumCopyTitle")}
            titleTip={t("s.sumCopyDesc")}
            desc={sumMsg || undefined}
            right={<Btn onClick={() => void copySummary()}>{t("s.sumCopyBtn")}</Btn>}
          />
          <ListItem
            title={t("s.selfCheckTitle")}
            titleTip={t("s.selfCheckDesc")}
            desc={
              checkState === "failed"
                ? t("s.selfCheckFailed")
                : checkState === "done" && findings.length === 0
                  ? t("s.diagFindingsNone")
                  : undefined
            }
            right={
              <Btn
                onClick={() => void runSelfCheck()}
                busy={checkState === "running"}
                disabled={checkState === "running"}
              >
                {checkState === "running"
                  ? t("s.diagFindingsChecking")
                  : checkState === "idle"
                    ? t("s.selfCheckRun")
                    : t("s.selfCheckAgain")}
              </Btn>
            }
          />
          {checkState === "done" && findings.length ? (
            <div className="px-4 py-3">
              <FindingList findings={findings} />
            </div>
          ) : null}
          <ListItem
            title={t("s.8b720e5330")}
            titleTip={t("s.df51787548")}
            desc={diagnosticOf(busyMsg) ? undefined : busyMsg || undefined}
            right={
              <Btn onClick={() => setDiagOpen(true)}>{t("s.4aa2306395")}</Btn>
            }
          />
          <ListItem
            title={t("s.a5f158e6bc")}
            right={
              <Btn onClick={() => void invoke("reveal_user_dir", { name: "perf_reports" })}>{t("s.65fc81e161")}</Btn>
            }
          />
          <ListItem
            title={t("s.bc20b5032f")}
            desc={logFile || undefined}
            right={
              <Btn onClick={() => void invoke("reveal_user_dir", { name: "logs" })}>{t("s.65fc81e161")}</Btn>
            }
          />
          <ListItem
            title={t("s.91e6c9b862")}
            titleTip={t("s.legacyPanelTip")}
            desc={diagnosticOf(legacyMsg.panel) ? undefined : legacyMsg.panel || undefined}
            right={
              <Btn onClick={() => void openLegacy("panel")}>{t("s.65fc81e161")}</Btn>
            }
          />
          <ListItem
            title={t("s.a636b86646")}
            titleTip={t("s.legacyWebuiTip")}
            desc={diagnosticOf(legacyMsg.webui) ? undefined : legacyMsg.webui || undefined}
            right={<Btn onClick={() => void openLegacy("webui")}>{t("s.65fc81e161")}</Btn>}
          />
          {/* 「申请专业优化」暂时隐藏（服务还没开）。 */}
          {SHOW_CONSULT ? (
            <ListItem
              title={t("s.dd41f552d6")}
              desc={consultDone || t("s.db1fdebf6f")}
              right={
                <Btn onClick={() => setConsultOpen(true)}>{t("s.1a2edaedf8")}</Btn>
              }
            />
          ) : null}
          <ListItem
            title={t("s.e327258774")}
            titleTip={t("s.5258b304cc")}
            right={
              <Btn
                danger
                onClick={() => {
                  void onForceKill?.();
                }}
              >{t("s.76b9880829")}</Btn>
            }
          />
        </Group>
      </Block>
      <ApiSection />

      <Block id="more-community" title={t("s.2bd28fc9c2")}>
        <Group>
          {/* 反馈之前先把诊断包备好：说清问题最省事的办法。 */}
          <ListItem
            title={t("s.feedbackDiagTitle")}
            right={<Btn onClick={() => scrollPaneToId("more-maint")}>{t("s.feedbackDiagGo")}</Btn>}
          />
          {allLinks().map((l) => (
            <ListItem
              key={l.url}
              title={l.title}
              desc={l.desc}
              right={
                l.qr ? (
                  <Btn onClick={() => setQr({ src: l.qr!, label: l.title })}>
                    {t("social.qr")}
                  </Btn>
                ) : (
                  <Btn onClick={() => void openExternal(l.url)}>{t("s.65fc81e161")}</Btn>
                )
              }
            />
          ))}
        </Group>
      </Block>
      <Leave>{qr ? (
        <QrDialog src={qr.src} label={qr.label} onClose={() => setQr(null)} />
      ) : null}</Leave>
      <ConsultDialog
        open={consultOpen}
        onCancel={() => setConsultOpen(false)}
        onDone={(path) => {
          setConsultOpen(false);
          setConsultDone(path);
        }}
      />
      <DiagnosticsDialog
        open={diagOpen}
        onCancel={() => setDiagOpen(false)}
        onSubmit={(r) => void runDiagnostics(r)}
      />
    </PagePad>
  );
}
