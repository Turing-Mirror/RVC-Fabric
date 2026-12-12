import { ErrorDialog } from "./components/ErrorNote";
import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Dock, type OutputMode } from "./components/Dock";
import { LinkCheckDialog } from "./components/LinkCheckDialog";
import type { ExtrasFilter } from "./components/ExtrasDialog";
import { GuidePill, SetupGuide, type GuideStep } from "./components/SetupGuide";

/** 各类启动失败的说明与按钮文案。 */
import { Nudge } from "./components/Nudge";
import { classifyTrouble } from "./lib/trouble";
import { UpdateNudge } from "./components/UpdateNudge";
import { AudioRecoveryBanner } from "./components/AudioRecovery";
import { Btn } from "./components/ui";
import { Toggle } from "./components/controls";
import { followLinks } from "./lib/links";
import { QrDialog } from "./components/QrDialog";
import { WebDialogHost } from "./components/WebDialog";
import { NativeDialogHint } from "./components/NativeDialogHint";
import { openExternal } from "./lib/external";
import { comboFromEvent, localAudioHotkeyMap, localHotkeyMap, typingInto, type AudioHotkeyBinding } from "./lib/hotkeys";
import { PageHost } from "./components/PageHost";
import { ProvisionGate } from "./components/ProvisionGate";
import { CommunityDownloadOrb } from "./components/CommunityDownloadOrb";
import { RuntimeMigrationDialog } from "./components/RuntimeMigrationDialog";
import { LanguageGate } from "./components/LanguageGate";
import { TitleBar } from "./components/TitleBar";
import { useActiveVoiceReconcile } from "./hooks/useActiveVoice";
import { useEngine } from "./hooks/useEngine";
import { useMobile } from "./hooks/useMobile";
import { useSlowDiskHint } from "./hooks/useSlowDiskHint";
import { useModalKeys } from "./hooks/useModalKeys";
import { useChangelog } from "./hooks/useChangelog";
import { useAnnouncements } from "./hooks/useAnnouncements";
import { AnnouncementDialog, AnnouncementNudge } from "./components/Announcements";
import type { Announcement } from "./lib/announcements";
import { getConfig, onConfigPatch, setConfig, type Config } from "./lib/config";
import { deactivateDsp, forceKillEngine } from "./lib/engine";
import type { PageId } from "./lib/nav";
import { currentVoice, modelKey, type VoiceModel } from "./lib/voices";
import { applyVoiceToEngine } from "./lib/voiceApply";
import { requestVoiceSwitch } from "./lib/voiceSwitch";
import { useUpdateFlow } from "./lib/updateFlow";
import { pickAutoDevices } from "./lib/deviceSetup";
import { invoke } from "./lib/invoke";
import { applyAppearance } from "./lib/appearance";
import { listen } from "./lib/listen";
import { dropListen } from "./lib/tauriListen";
import type { SettingsTab } from "./pages/SettingsPage";

// D-02 页面按需加载：六个页面各拆独立 chunk，主包只留首页骨架。
// 命名导出没有 default，包一层 then 适配 React.lazy。
const HelpPage = lazy(() =>
  import("./pages/HelpPage").then((m) => ({ default: m.HelpPage })),
);
const HomePage = lazy(() =>
  import("./pages/HomePage").then((m) => ({ default: m.HomePage })),
);
const AudioPage = lazy(() =>
  import("./pages/AudioPage").then((m) => ({ default: m.AudioPage })),
);
const ModelsPage = lazy(() =>
  import("./pages/ModelsPage").then((m) => ({ default: m.ModelsPage })),
);
const MorePage = lazy(() =>
  import("./pages/MorePage").then((m) => ({ default: m.MorePage })),
);
const CommunityPage = lazy(() =>
  import("./pages/CommunityPage").then((m) => ({ default: m.CommunityPage })),
);
const SettingsPage = lazy(() =>
  import("./pages/SettingsPage").then((m) => ({ default: m.SettingsPage })),
);

/** 空闲时把其余页面包预取回来：首屏先快，翻页不再等加载（本地 chunk 极快）。 */
function prefetchPages() {
  void import("./pages/ModelsPage");
  void import("./pages/CommunityPage");
  void import("./pages/SettingsPage");
  void import("./pages/HelpPage");
  void import("./pages/MorePage");
}
import { getAssetsStatus, promptAudioTools, registerAudioToolsPrompt, registerDownloadModelsOpener } from "./lib/downloadModels";
import { AudioToolsDialog } from "./components/AudioToolsDialog";
import { registerHelpOpener } from "./lib/helpNav";
import { useI18n } from "./i18n";
import { t } from "./i18n/t";
import { Leave } from "./components/Presence";
import { Modal } from "./components/Modal";

/**
 * 变声多少次之后问一句「要不要关注」。
 *
 * 十次的意思是：这人已经把软件用起来了，不是打开看两眼就走的。太早问等于
 * 拦路要东西，太晚问他早就忘了这软件是谁做的。
 */
const FOLLOW_AFTER_RUNS = 10;

/** known_issues.rs 匹配出来的一条。文案已经在 Rust 那边按当前语言取好。 */
type KnownIssue = {
  id: string;
  level: "error" | "warn" | "info";
  title: string;
  body: string;
  /** 哪一版修好。空 = 还没修 —— 有值才给「更新到 x.y.z」按钮。 */
  fixed_in?: string;
};



export default function App() {
  // Subscribe so locale change re-renders App (static t() labels) without
  // remounting the tree / re-running useEngine.
  const { locale, ready } = useI18n();

  const [page, setPage] = useState<PageId>("home");
  const [settingsTab, setSettingsTab] = useState<SettingsTab>("device");
  const [modelsKind, setModelsKind] = useState<"rvc" | "dsp">("rvc");
  const [modelsKindNonce, setModelsKindNonce] = useState(0);
  const [compactNav, setCompactNav] = useState(false);
  // 「下载模型」：用户主动打开，或音频工具缺引擎资源时跳转。
  const [extrasReason, setExtrasReason] = useState("");
  const [extrasFilter, setExtrasFilter] = useState<ExtrasFilter>("all");
  const [scrollToDownloads, setScrollToDownloads] = useState(0);
  // 下载区落点只是一次性导航请求。离开社区页后清掉，避免重新进入社区页时
  // 把上一次已经完成的请求当成新请求，再次滚到下载区。
  useEffect(() => {
    if (page === "community") return;
    setScrollToDownloads(0);
    setExtrasReason("");
    setExtrasFilter("all");
  }, [page]);

  // D-02：首屏渲染完之后空闲预取其余页面 chunk，翻页不用再等分包下载。
  useEffect(() => {
    const id = window.setTimeout(prefetchPages, 2500);
    return () => window.clearTimeout(id);
  }, []);
  // Self-update: check reports the catalog's latest; applying swaps the
  // external frontend/ dir and takes effect on restart. 检查与安装在
  // useUpdateFlow 里分开：probe/check 只查，accept 才装。
  const {
    line: updateLine,
    busy: updateBusy,
    offer: updateOffer,
    working: updateWorking,
    error: updateError,
    result: updateResult,
    probe: probeUpdate,
    check: checkUpdate,
    accept: acceptUpdate,
    installOffer: installOfferUpdate,
    present: presentUpdate,
    dismiss: dismissUpdate,
  } = useUpdateFlow();

  // 开机时把外观（配色 / 背景图 / 磨砂 / 不透明度）套上。之后用户在设置页
  // 每改一下都由 useConfig 就地再套一次，所以这里只跑一次就够 —— 以前依赖数组
  // 写的是 [page]，等于「换页才刷新外观」，改完当场毫无反应。
  useEffect(() => {
    let alive = true;
    void (async () => {
      try {
        const cfg = await invoke<Record<string, unknown>>("config_get");
        if (alive) applyAppearance(cfg);
      } catch {
        /* config unavailable outside Tauri */
      }
    })();
    return () => {
      alive = false;
    };
  }, []);
  // 开机自动查一次。
  //
  // 查到了**不直接装** —— 用户刚点开软件多半是要马上用，后台自作主张占着网
  // 下几 MB 到几十 MB，是别人的软件才干的事。弹一条问一句，他说装才装。
  //
  // 没查到也要把「已是最新（版本号 + 时间）」写进状态行：这样进设置页时那行
  // 字已经在了，不用先点一下才知道自己是不是最新的。
  //
  // 延后 4 秒：启动那几秒 CPU 和磁盘都在忙着起引擎、扫音色，这一发网络请求
  // 挤进去只会让开屏更卡，而更新这件事晚四秒没有任何损失。
  useEffect(() => {
    let cancelled = false;
    const timer = window.setTimeout(() => {
      void (async () => {
        try {
          const r = await probeUpdate();
          if (!cancelled && r) presentUpdate(r);
        } catch {
          // 开机没网是常态，不要为此弹窗打扰。状态行留空，用户进设置页
          // 手点「立即检查」时才会看到具体的失败原因。
        }
      })();
    }, 4000);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
    // probeUpdate/presentUpdate 是 useUpdateFlow 每次渲染重建的闭包，进依赖数组
    // 会让这个「开机后 4 秒查一次」的计时器被反复重置 —— 这里就是要只在挂载时跑一次。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const [pitch, setPitch] = useState(0);
  const [formant, setFormant] = useState(0);
  const [mode, setMode] = useState<OutputMode>("vc");
  /**
   * 空串 = 还没选音色，渲染时才去取那句占位文案。
   *
   * 以前写的是 `useState(t("s.262d11e2d6"))`。`useState` 的初值只在首帧求值一次，
   * 而那一帧语言包还没加载完，t() 拿到的是 DEFAULT_LOCALE —— 于是底栏那句
   * 「未选择模型」会永远停在简体中文，用户把界面切成日文也不会变，除非他真的
   * 去选一个音色把这个 state 覆盖掉。占位文案不该进 state，它是渲染出来的。
   */
  const [voiceName, setVoiceName] = useState("");
  const [voiceId, setVoiceId] = useState("");
  const [profileSummary, setProfileSummary] = useState("");
  const [voicePos, setVoicePos] = useState("");
  /** 生效中的 DSP 预设 id；空 = 没开。底栏靠它画那条「音色 → 预设」的链。 */
  const [dspId, setDspId] = useState("");
  /** id → 显示名。底栏要写「收音机」，不是写 radio。 */
  const [dspNames, setDspNames] = useState<Record<string, string>>({});
  const dspName = dspId ? dspNames[dspId] || dspId : "";

  useEffect(() => {
    let alive = true;
    void invoke<{ presets: { id: string; name: string }[] }>("dsp_presets")
      .then((r) => {
        if (!alive) return;
        const m: Record<string, string> = {};
        for (const p of r.presets || []) m[p.id] = p.name;
        setDspNames(m);
      })
      .catch(() => { });
    return () => {
      alive = false;
    };
  }, []);
  const [showProvision, setShowProvision] = useState(false);
  const [provisionMinimized, setProvisionMinimized] = useState(false);
  const [audioToolsMinimized, setAudioToolsMinimized] = useState(false);
  const [provisionDismissed, setProvisionDismissed] = useState(false);
  const [coreOnly, setCoreOnly] = useState(false);
  const [showLangGate, setShowLangGate] = useState(false);
  const [firstLaunch, setFirstLaunch] = useState(false);
  const [langGateChecked, setLangGateChecked] = useState(false);
  const [guidePending, setGuidePending] = useState(false);
  const engine = useEngine();
  const mobile = useMobile();
  const slowDisk = useSlowDiskHint(engine.step);
  // App re-renders on the engine status heartbeat. Keep the latest status
  // available to voice selection without making the selection callback change
  // on every heartbeat and forcing the memoised pages to rebuild.
  const engineRef = useRef(engine);
  engineRef.current = engine;
  const changelog = useChangelog();
  const announcements = useAnnouncements();
  // 一次启动最多弹一条重要公告、在底部提示一条普通公告，其余等下次启动。
  const [announcementShown, setAnnouncementShown] = useState({ important: false, notice: false });
  const [announcementDetail, setAnnouncementDetail] = useState<Announcement | null>(null);
  const { syncParams, refreshProvision, noteSwap } = engine;

  // Telemetry consent: ask only after the user has actually got value out of
  // the product — 60 s of clean conversion — not at first launch.
  const [askTelemetry, setAskTelemetry] = useState(false);

  // 这台机器有没有踩到我们已经知道的坑。判据和条目都在 Rust 那边
  // （known_issues.json + known_issues.rs），这里只负责显示第一条。
  const [knownIssue, setKnownIssue] = useState<KnownIssue | null>(null);
  const knownDismissed = useRef(false);
  useEffect(() => {
    let alive = true;
    invoke<KnownIssue[]>("known_issues_check")
      .then((v) => {
        if (!alive || knownDismissed.current) return;
        if (Array.isArray(v) && v.length > 0) setKnownIssue(v[0]);
      })
      .catch(() => {
        /* 查不到就不提示，这条本来就是锦上添花 */
      });
    return () => {
      alive = false;
    };
    // 开机查一次不够：Realtek 条目要求先崩过，而崩发生在点「开启变声」之后。
    // 引擎掉进 error 再查一次，真崩的人才能看到说明；没崩过的人开机仍然安静。
  }, [engine.status?.state]);

  // 「更新到 x.y.z」的回执。修复还没发布、没有新版本可装时进度条不会动，
  // 这条得留在横幅里说清楚为什么按钮没起作用。
  const [kiNote, setKiNote] = useState("");
  const kiUpdate = async () => {
    if (updateBusy) return;
    // 开机 4 秒那次检查的结果还热着就复用，别再发一次请求。
    const r = updateOffer ?? (await probeUpdate().catch(() => null));
    if (!r) {
      setKiNote(t("s.kiNoUpdateYet"));
      return;
    }
    // 下载进度走下面那条更新横幅（两块 Nudge 各占一行，可以并存）——
    // 用户按了按钮就得看得见它在动。
    await installOfferUpdate(r);
  };

  // The daily ping belongs to app start, not to every start/stop of the
  // stream. The Rust side dedupes by day, but firing it on each toggle still
  // meant a network attempt and a config write every time.
  useEffect(() => {
    void (async () => {
      const cfg = await invoke<Record<string, unknown>>("config_get").catch(() => null);
      if (cfg?.telemetry_opt_in === true) {
        void invoke("telemetry_tick").catch(() => { });
      }
    })();
  }, []);

  // Ask only after the user has actually got value out of the product —
  // 60 s of clean conversion — not at first launch.
  useEffect(() => {
    if (!engine.running) return;
    let timer: number | null = null;
    let cancelled = false;
    void (async () => {
      const cfg = await invoke<Record<string, unknown>>("config_get").catch(() => null);
      if (!cfg || cancelled) return;
      // null/undefined = never answered. false = declined, do not ask again.
      if (cfg.telemetry_opt_in !== null && cfg.telemetry_opt_in !== undefined) return;
      timer = window.setTimeout(() => !cancelled && setAskTelemetry(true), 60_000);
    })();
    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [engine.running]);

  const answerTelemetry = async (yes: boolean) => {
    setAskTelemetry(false);
    await invoke("config_set", { patch: { telemetry_opt_in: yes } }).catch(() => { });
    if (yes) void invoke("telemetry_tick").catch(() => { });
  };

  // 「喜欢的话关注一下」——攒够 FOLLOW_AFTER_RUNS 次变声之后问一次。
  //
  // 数的是**完成**的次数（开启→停止算一次），不是点了几次开启：起了又立刻
  // 报错停掉的不该算数，那种时候用户正在烦躁，问他要不要关注是最糟的时机。
  const [askFollow, setAskFollow] = useState(false);
  // 有二维码的社媒（QQ 群）点开的是图片，不是外链。
  const [qr, setQr] = useState<{ src: string; label: string } | null>(null);
  const wasRunning = useRef(false);
  useEffect(() => {
    const was = wasRunning.current;
    wasRunning.current = engine.running;
    if (!was || engine.running) return; // 只在 running: true → false 那一下计数
    void (async () => {
      try {
        const cfg = await invoke<Record<string, unknown>>("config_get");
        if (cfg.follow_prompt_done === true) return;
        const n = Number(cfg.vc_run_count ?? 0) + 1;
        await invoke("config_set", { patch: { vc_run_count: n } });
        if (n >= FOLLOW_AFTER_RUNS) setAskFollow(true);
      } catch {
        /* 配置读不到就算了，这不是要紧事 */
      }
    })();
  }, [engine.running]);

  // 不管点的是哪个社媒还是「以后再说」，都不再问第二次。反复问一件用户
  // 已经表过态的事，比不问更让人反感。
  const closeFollow = () => {
    setAskFollow(false);
    void invoke("config_set", { patch: { follow_prompt_done: true } }).catch(
      () => { },
    );
  };

  // Close prompt (close_action = "ask"). Same two choices as the Tk shell,
  // plus 「记住我的选择」 which writes close_action so we stop asking.
  const [closeAsk, setCloseAsk] = useState(false);
  const [closeRemember, setCloseRemember] = useState(false);
  const answerClose = async (toTray: boolean) => {
    setCloseAsk(false);
    if (closeRemember) {
      await invoke("config_set", {
        patch: { close_action: toTray ? "tray" : "exit" },
      }).catch(() => { });
    }
    await invoke("close_finish", { toTray }).catch(() => { });
  };

  // 「强制结束变声引擎」。
  //
  // 它现在会把正在跑的语音转换一起收掉（见 lib.rs 的 engine_force_kill）——
  // 用户报的就是「结束了引擎，转换还在跑」。但转换可能是一批几小时的活，
  // 不能闷声吃掉，所以按之前先查一下在不在跑，在跑就问一句。不在跑就直接执行，
  // 不给已经卡死的人再加一道弹窗。
  const [killAsk, setKillAsk] = useState(false);
  const doForceKill = async () => {
    setKillAsk(false);
    await forceKillEngine();
    await engine.refresh();
  };
  const requestForceKill = async () => {
    try {
      const st = await invoke<{ busy?: boolean }>("sts_status");
      if (st?.busy) {
        setKillAsk(true);
        return;
      }
    } catch {
      /* 问不到就当没在跑：这个按钮是用来解卡死的，不该被一次查询失败挡住 */
    }
    await doForceKill();
  };

  // killAsk/closeAsk 这两个自定义确认层和 WebDialog 共用同一套键盘/焦点
  // 契约（C3）：Escape = 取消语义（保留 / 不关闭），Tab 在层内转圈，
  // 打开时焦点收进来、关掉还回去。动作与布局不变。
  const killDlgRef = useRef<HTMLDivElement>(null);
  useModalKeys(killAsk, killDlgRef, {
    onEscape: () => setKillAsk(false),
    focus: () => killDlgRef.current,
  });
  const closeDlgRef = useRef<HTMLDivElement>(null);
  useModalKeys(closeAsk, closeDlgRef, {
    onEscape: () => void answerClose(false),
    focus: () => closeDlgRef.current,
  });

  useEffect(() => {
    let alive = true;
    void (async () => {
      try {
        const cfg = await invoke<Record<string, unknown>>("config_get");
        if (alive) {
          const needsLanguage = cfg.ui_locale_picked === false;
          setFirstLaunch(needsLanguage);
          setShowLangGate(needsLanguage);
          setGuidePending(cfg.setup_guide_done !== true && cfg.onboard_dismiss !== true && Number(cfg.vc_run_count ?? 0) === 0);
        }
      } catch {
        /* 预览 */
      } finally {
        if (alive) setLangGateChecked(true);
      }
    })();
    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    const mq = window.matchMedia("(max-width: 520px)");
    const fn = () => setCompactNav(mq.matches);
    fn();
    mq.addEventListener("change", fn);
    return () => mq.removeEventListener("change", fn);
  }, []);

  useEffect(() => {
    if (!ready) return;
    let alive = true;
    void getConfig()
      .then((c) => {
        if (alive && c.dsp_enabled) setDspId(String(c.dsp_preset || ""));
      })
      .catch(() => { });
    void (async () => {
      // Keep shell-generated profile text in step with the React locale.
      try {
        await invoke("i18n_set_locale", { locale });
      } catch {
        /* browser preview */
      }
      const c = await currentVoice();
      if (!alive) return;
      {
        if (c.model) {
          setVoiceName(String(c.model.name || ""));
          setVoiceId(modelKey(c.model));
        }
        setVoicePos(c.index && c.total ? `${c.index}/${c.total}` : "");
        if (c.pitch != null) setPitch(Number(c.pitch));
        if (c.formant != null) setFormant(Number(c.formant));
        if (c.profile_summary) setProfileSummary(c.profile_summary);
        syncParams({
          pitch: c.pitch != null ? Number(c.pitch) : undefined,
          formant: c.formant != null ? Number(c.formant) : undefined,
        });
      }
    })().catch(() => {
      if (alive) {
        /* browser preview */
      }
    });
    return () => {
      alive = false;
    };
    // Locale changes must refresh the shell-provided profile summary too.
  }, [locale, ready, syncParams]);

  // 设置页 / 底栏 / 快捷键 / 切音色都会改配置。底栏自己的 state 以前只在
  // 挂载和切音色时读一次，设置里拖音高底栏数字不动。
  const applyConfigPatch = useCallback(
    (c: Config) => {
      if (c.pitch != null && Number.isFinite(Number(c.pitch))) {
        const v = Number(c.pitch);
        setPitch(v);
        syncParams({ pitch: v });
      }
      if (c.formant != null && Number.isFinite(Number(c.formant))) {
        const v = Number(c.formant);
        setFormant(v);
        syncParams({ formant: v });
      }
      const fn = c.function;
      if (fn === "im" || fn === "bypass") setMode("bypass");
      else if (fn === "vc" || fn === "fx") setMode("vc");
      // DSP 那一层从哪儿改的都行（模型页、设置页、别的窗口），底栏都得跟上。
      if (c.dsp_enabled === false) {
        setDspId("");
        void currentVoice()
          .then((cur) => {
            if (!cur.model) return;
            setVoiceName(String(cur.model.name || ""));
            setVoiceId(modelKey(cur.model));
            setVoicePos(
              cur.index && cur.total ? `${cur.index}/${cur.total}` : "",
            );
          })
          .catch(() => { });
      } else if (c.dsp_enabled === true || c.dsp_preset != null) {
        setDspId(String(c.dsp_preset || ""));
      }
    },
    [syncParams],
  );

  useEffect(() => {
    const off = onConfigPatch(applyConfigPatch);
    let disposed = false;
    let un: (() => void) | undefined;
    void listen<{ config?: Config; hot?: Config }>("config-changed", (ev) => {
      // 只跟热键走：主题/壁纸那类写入也会带完整 config，里面的音高可能
      // 还是底栏 80ms 防抖还没落盘的旧值，拿来套会把滑块拽回去。
      const hot = ev.payload?.hot;
      if (hot && Object.keys(hot).length) applyConfigPatch(hot);
    }).then((fn) => {
      if (disposed) fn();
      else un = fn;
    });
    return () => {
      disposed = true;
      off();
      un?.();
    };
  }, [applyConfigPatch]);

  // The settings page reads only the device lists out of engine status, but the
  // whole status object changes every poll tick (mic level, latency), so
  // passing it straight through re-rendered that page 2.5x a second while
  // converting. Narrow it to the parts that actually change rarely.
  const st = engine.status as unknown as Record<string, unknown> | undefined;
  const deviceKey = JSON.stringify([
    st?.input_devices,
    st?.output_devices,
    st?.hostapis,
  ]);
  const deviceStatus = useMemo(
    () => ({
      input_devices: st?.input_devices,
      output_devices: st?.output_devices,
      hostapis: st?.hostapis,
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on content, not identity
    [deviceKey],
  );

  // 设备列表第一次就绪时自动检查并补齐输入 / 输出 / hostapi。
  //
  // 只补「缺失或已失效」的项 —— 用户自己选过的有效配置永远不动。一个会话只
  // 跑一次：跑完之后设备再怎么变（插拔耳机、装 VB-Cable）都交给设置页的手动
  // 按钮，不然用户改完设置会被我们悄悄改回去，那比不配更糟。
  const autoDevRan = useRef(false);
  useEffect(() => {
    if (autoDevRan.current) return;
    const lists = deviceStatus as Record<string, unknown>;
    const ready =
      (Array.isArray(lists.input_devices) && lists.input_devices.length > 0) ||
      (Array.isArray(lists.output_devices) && lists.output_devices.length > 0);
    if (!ready) return;
    autoDevRan.current = true;
    void (async () => {
      try {
        const cfg = await getConfig();
        const pick = pickAutoDevices(cfg, lists);
        if (pick) await setConfig(pick);
      } catch {
        /* 浏览器预览或读配置失败：安静放弃，设置页还有手动按钮 */
      }
    })();
  }, [deviceStatus]);

  const { onPitch, onFormant, onMode } = engine;
  const handlePitch = useCallback(
    (v: number) => {
      setPitch(v);
      onPitch(v);
    },
    [onPitch],
  );
  const handleFormant = useCallback(
    (v: number) => {
      setFormant(v);
      onFormant(v);
    },
    [onFormant],
  );
  const handleMode = useCallback(
    (m: OutputMode) => {
      setMode(m);
      onMode(m);
    },
    [onMode],
  );

  // One place where "the user picked a different voice" is applied, so the
  // home page and the models page can never drift apart on what the dock shows.
  const openModels = useCallback(() => {
    setModelsKind("rvc");
    setModelsKindNonce((n) => n + 1);
    setPage("models");
  }, []);
  const openDsp = useCallback(() => {
    setModelsKind("dsp");
    setModelsKindNonce((n) => n + 1);
    setPage("models");
  }, []);
  // 音频页的输出设备跟随设置页，「更改」直接打开设备分页。
  const openDeviceSettings = useCallback(() => {
    setSettingsTab("device");
    setPage("settings");
  }, []);
  // 「用不了？联系社区」的落点。仓库与社媒那张表只在「其他」页有一份，
  // 不在设置页和说明页各抄一遍 —— 抄了就得改三处，迟早对不上。
  // 加一 = 「再滚一次」：同一页反复点也要每次都滚过去。
  const [communityNonce, setCommunityNonce] = useState(0);
  const [moreTopNonce, setMoreTopNonce] = useState(0);
  const openCommunity = useCallback(() => {
    setCommunityNonce((n) => n + 1);
    // 清掉上一次的社区落点，避免之后进入「其他」时把旧请求当成新请求。
    setMoreTopNonce(0);
    setPage("more");
  }, []);
  useEffect(() => {
    const unlisten = listen<{ destination: string }>("diagnostic-navigate", ({ payload }) => {
      if (payload.destination === "devices") openDeviceSettings();
      else if (payload.destination === "community") openCommunity();
      else if (payload.destination === "runtime") { setMoreTopNonce(n => n + 1); setPage("more"); }
    });
    return () => { void unlisten.then(fn => fn()).catch(() => {}); };
  }, [openCommunity, openDeviceSettings]);
  const [helpFocus, setHelpFocus] = useState("");
  const [helpFocusNonce, setHelpFocusNonce] = useState(0);
  const openHelp = useCallback((section?: string) => {
    // Btn 会把 MouseEvent 传进来。当字符串用就会把说明页 split 炸掉
    // （diag 26.8.29/210251：设置页「转至说明页」）。
    const focus = typeof section === "string" ? section : "";
    setHelpFocus(focus);
    setHelpFocusNonce((n) => n + 1);
    setPage("help");
  }, []);
  // 「下载模型」现在在社区页，「其他」页和工具入口都是跳过来。
  //
  // 以前它是「其他」页上弹的一个框。同一件事在两个地方各有一份实现，改一个
  // 忘一个是迟早的；而且用户在弹框里下完东西，关掉之后回到的还是「其他」页，
  // 跟他刚做的事没有任何关系。
  const openDownloadModels = useCallback(
    (reason?: string, filter?: ExtrasFilter) => {
      setPage("community");
      setExtrasReason(reason || "");
      setExtrasFilter(filter || "all");
      // 加一 = 「再滚一次」。社区页很长，不滚过去用户看不见自己被带到哪了。
      setScrollToDownloads((n) => n + 1);
    },
    [],
  );

  useEffect(() => {
    registerDownloadModelsOpener((opts) => {
      openDownloadModels(opts?.reason, opts?.filter);
    });
    return () => registerDownloadModelsOpener(null);
  }, [openDownloadModels]);

  // —— 音频组件（ffmpeg）提示：安装包不带，缺了就问一声，由用户决定下不下 ——
  const [audioTools, setAudioTools] = useState<{ open: boolean; size?: number }>({ open: false });
  const audioToolsThen = useRef<(() => void) | null>(null);
  const audioToolsAsked = useRef(false);
  useEffect(() => {
    registerAudioToolsPrompt((opts) => {
      const then = opts?.then;
      if (!opts?.force && audioToolsAsked.current) {
        then?.();
        return;
      }
      void getAssetsStatus()
        .then((st) => {
          if (st.audio_tools_ready !== false) {
            then?.();
            return;
          }
          audioToolsAsked.current = true;
          audioToolsThen.current = then ?? null;
          setAudioToolsMinimized(false);
          setAudioTools({ open: true, size: st.audio_tools_size_bytes });
        })
        .catch(() => then?.());
    });
    return () => registerAudioToolsPrompt(null);
  }, []);
  const closeAudioTools = () => {
    setAudioTools((a) => ({ ...a, open: false }));
    setAudioToolsMinimized(false);
    const then = audioToolsThen.current;
    audioToolsThen.current = null;
    then?.();
  };
  // 跳过运行时：反馈须知看完之后再问音频组件，两个窗口不叠在一起。

  // 工具窗口（人声分离 / 训练音色）点「下载模型」时发过来的。那边是独立的
  // webview，没有社区页可去，只能把主窗口叫到前面再让它跳。
  useEffect(() => {
    let un: (() => void) | undefined;
    void listen<{ reason?: string; filter?: string }>(
      "open-download-models",
      (e) => {
        const f = e.payload?.filter;
        openDownloadModels(
          e.payload?.reason || "",
          f === "train" || f === "separate" || f === "realtime" ? f : "all",
        );
      },
    ).then((f) => {
      un = f;
    });
    return () => dropListen(un);
  }, [openDownloadModels]);

  useEffect(() => {
    registerHelpOpener((section) => openHelp(section));
    return () => registerHelpOpener(null);
  }, [openHelp]);

  useEffect(() => {
    let un: (() => void) | undefined;
    void listen<{ section?: string }>("open-help", (e) => {
      openHelp(e.payload?.section || "");
    }).then((f) => {
      un = f;
    });
    return () => dropListen(un);
  }, [openHelp]);

  useEffect(() => {
    let un: (() => void) | undefined;
    void listen("open-audio", () => setPage("audio")).then((f) => { un = f; });
    return () => dropListen(un);
  }, []);
  const stopDsp = useCallback(() => {
    setDspId("");
    void deactivateDsp()
      .then(async () => {
        try {
          const c = await currentVoice();
          if (c.model) {
            setVoiceName(String(c.model.name || ""));
            setVoiceId(modelKey(c.model));
            setVoicePos(c.index && c.total ? `${c.index}/${c.total}` : "");
            if (c.pitch != null) setPitch(Number(c.pitch));
            if (c.formant != null) setFormant(Number(c.formant));
            if (c.profile_summary) setProfileSummary(c.profile_summary);
            syncParams({
              pitch: c.pitch != null ? Number(c.pitch) : undefined,
              formant: c.formant != null ? Number(c.formant) : undefined,
            });
          }
        } catch {
          /* 没有上次音色就保持未选择 */
        }
      })
      .catch(() => { });
  }, [syncParams]);

  const openCommunityPage = useCallback(() => setPage("community"), []);
  const { reload: changelogReload } = changelog;
  const { reload: announcementsReload } = announcements;
  const reloadCommunity = useCallback(() => {
    void changelogReload();
    void announcementsReload();
  }, [changelogReload, announcementsReload]);

  // 引擎合约：swapModel 的 resolve/reject 就是「这次请求真正换入/失败」
  // 的全部结论 —— 壳层只在精确 seq+路径 committed 后才放行。不许再用
  // 「status 里有 model_apply 字段」或「worker 曾经有能力上报」当证据：
  // status.json 是合并写的，上一次的记录会粘在里面；能力标志跨 worker
  // 生命周期也会粘。
  const applyVoiceChange = useCallback(({
    model,
    pitch: p,
    formant: f,
    profileSummary: ps,
  }: {
    model: { name?: string; path?: string; dir?: string };
    pitch?: number;
    formant?: number;
    profileSummary?: string;
  }): void | Promise<void> => {
    if (!model.path && !model.dir && !model.name) {
      setVoiceName("");
      setVoiceId("");
      setVoicePos("");
      return;
    }
    // 只有「确认已应用」或「引擎闲着只是记选择」才提交显示 —— 运行中
    // 换模型没落定前，底栏与卡片仍显示上一音色。
    const commit = () => {
      setDspId("");
      setVoiceName(model.name || "");
      setVoiceId(modelKey(model));
      if (p != null) setPitch(Number(p));
      if (f != null) setFormant(Number(f));
      if (ps) setProfileSummary(ps);
      // Keep what a later start will send in step with what the dock shows.
      syncParams({
        pitch: p != null ? Number(p) : undefined,
        formant: f != null ? Number(f) : undefined,
      });
      // The library position moves with the selection; only the shell knows it.
      void currentVoice()
        .then((c) => setVoicePos(c.index && c.total ? `${c.index}/${c.total}` : ""))
        .catch(() => {
          /* browser preview */
        });
    };
    const currentEngine = engineRef.current;
    // 空闲、也没有用户在途的变声启动：只是记下选择，不动音频流。
    // 预热/boot 的 starting 不算在途 —— 点音色绝不许启动音频。
    if (!currentEngine.running && !currentEngine.userStartPending()) {
      commit();
      return;
    }
    // 正在变声或用户的启动在途：把选择排到真实引擎结果后面。运行中热换
    // 时旧音色继续出声、旧显示保留到确认；DSP→RVC 走完整 start 并由
    // vcApplyError 显式判 status —— state:"error" 的 resolve 也是失败。
    noteSwap();
    return (async () => {
      try {
        await applyVoiceToEngine(currentEngine);
        commit();
      } catch (e) {
        engineRef.current.reportError?.(
          e instanceof Error ? e.message : String(e),
        );
        throw e;
      }
    })();
  }, [noteSwap, syncParams]);

  // 供不进入依赖的回调（快捷键步进、model_active 对账）读最新已提交音色。
  const voiceIdRef = useRef("");
  useEffect(() => {
    voiceIdRef.current = voiceId;
  }, [voiceId]);

  // 音频线程真正在用的模型是唯一权威：worker 侧换入完成后（含热换落定、
  // 或别的路径触发的换模型），把底栏/卡片显示对齐到事实，而不是持久化的
  // 选择意图。对账细节（generation 防迟到覆盖、精确身份匹配、字段缺席
  // 不动）在 useActiveVoiceReconcile 里。
  useActiveVoiceReconcile(
    engine.running,
    engine.status,
    useCallback(
      (v) => {
        if (v.id === voiceIdRef.current) return;
        setVoiceName(v.name);
        setVoiceId(v.id);
        if (!v.id) setVoicePos("");
      },
      [],
    ),
  );

  // —— 新手进度：两个历史事件的落盘点 ——
  // 首次成功变声（running 一旦为真就记，之后不再写）。
  const onboardConvertDone = useRef(false);
  useEffect(() => {
    if (!engine.running || onboardConvertDone.current) return;
    onboardConvertDone.current = true;
    void invoke("config_set", { patch: { onboard_convert: true } }).catch(() => { });
  }, [engine.running]);

  // 开启过监听（勾选 monitor_self 即视为完成；取消勾选不回退——「做过」是事实）。
  const onboardMonitorDone = useRef(false);
  useEffect(() => {
    const cfg = cfgRef.current;
    if (cfg?.monitor_self === true) onboardMonitorDone.current = true;
  }, [/* cfgRef 由下方 effect 维护 */]);
  // cfgRef：让上面的检查能读到最新配置而不进依赖。
  const cfgRef = useRef<Config | undefined>(undefined);
  useEffect(() => {
    const off = onConfigPatch((p) => {
      cfgRef.current = { ...(cfgRef.current || {}), ...p };
      if (p.monitor_self === true && !onboardMonitorDone.current) {
        onboardMonitorDone.current = true;
        void invoke("config_set", { patch: { onboard_monitor: true } }).catch(() => { });
      }
    });
    return off;
  }, []);

  // —— 链路自检对话框：dock 错误态的「自检」入口 ——
  const [selfCheckOpen, setSelfCheckOpen] = useState(false);

  // —— 变声没能启动时的引导：说清是哪一类问题，给一个能按的下一步 ——
  // 同一条报错只提示一次，用户关掉或处理后不再重复弹出。
  const [troubleSeen, setTroubleSeen] = useState("");
  const trouble = !!engine.lastError && engine.lastError !== troubleSeen;
  // —— 变声用的设备被拔掉（见 device_watch.rs）：正在变声就先停下，说明是哪一台；
  // 插回来之后可以直接继续，也可以去引导里改选别的设备 ——
  const [unplugged, setUnplugged] = useState<{ kind: string; name: string; back: boolean; wasRunning: boolean } | null>(null);
  const runRef = useRef({ running: engine.running, toggle: engine.toggleRun });
  runRef.current = { running: engine.running, toggle: engine.toggleRun };
  useEffect(() => {
    const lost = listen<{ kind: string; name: string }>("audio-device://lost", (e) => {
      const wasRunning = runRef.current.running;
      if (wasRunning) void runRef.current.toggle();
      setUnplugged({ ...e.payload, back: false, wasRunning });
    });
    const back = listen<{ kind: string; name: string }>("audio-device://back", (e) => {
      setUnplugged((u) => (u && u.name === e.payload.name ? { ...u, back: true } : u));
    });
    return () => {
      void lost.then((off) => off());
      void back.then((off) => off());
    };
  }, []);
  // 重启变声：冷参数只在打开音频流时读一次。先停，等界面确认停下（最多 8 秒）再开；
  // toggleRun 按当时的运行状态决定开还是停，所以第二下要用停下之后的那一个
  const restartVc = useCallback(async () => {
    await runRef.current.toggle();
    const since = Date.now();
    while (runRef.current.running && Date.now() - since < 8000) await new Promise((r) => setTimeout(r, 100));
    if (!runRef.current.running) await runRef.current.toggle();
  }, []);
  const unplugDevice = unplugged ? t(unplugged.kind === "input" ? "s.unplug.mic" : "s.unplug.out") : "";
  // 新手进度条的刷新信号：两个历史事件落盘时 +1。

  // 新手引导：运行时装好后自动打开；中途可收成右下角的小按钮，走完或关掉后不再出现。
  // 已经用过变声的老用户不主动打扰，从说明页随时可以再打开。
  const [guide, setGuide] = useState<{ open: boolean; step: GuideStep; pill: boolean }>({ open: false, step: "cable", pill: false });
  const openGuide = useCallback((step?: GuideStep) => setGuide((g) => ({ open: true, pill: false, step: step ?? g.step })), []);
  const finishGuide = useCallback(() => {
    setGuidePending(false);
    setGuide((g) => ({ ...g, open: false, pill: false }));
    void invoke("config_set", { patch: { setup_guide_done: true, onboard_dismiss: true } }).catch(() => { });
  }, []);

  const guideRequested = useRef(false);
  const { need_provision: needRuntime, runtime_ready: runtimeReady, runtime_migration_required: needsMigration } = engine.provision;

  useEffect(() => {
    if (!langGateChecked || showLangGate || showProvision || provisionDismissed || needsMigration) return;
    if (firstLaunch && needRuntime && guidePending) {
      setShowProvision(true);
      return;
    }
    if (!runtimeReady || !guidePending) return;
    let alive = true;
    void getAssetsStatus().then(assets => {
      if (!alive) return;
      if (assets.engine_core_ready !== false) {
        setGuide(g => g.open || g.pill ? g : { ...g, pill: true });
      } else if (firstLaunch) {
        setCoreOnly(true);
        setShowProvision(true);
      }
    });
    return () => { alive = false; };
  }, [firstLaunch, langGateChecked, showLangGate, showProvision, provisionDismissed, needRuntime, runtimeReady, guidePending, needsMigration]);

  async function startGuide() {
    if (!runtimeReady) {
      guideRequested.current = true;
      setCoreOnly(false);
      setProvisionMinimized(false);
      setShowProvision(true);
      return;
    }
    const assets = await getAssetsStatus();
    if (assets.engine_core_ready === false) {
      guideRequested.current = true;
      setCoreOnly(true);
      setProvisionMinimized(false);
      setShowProvision(true);
    } else {
      openGuide("cable");
    }
  }

  function closeProvision() {
    setShowProvision(false);
    setProvisionMinimized(false);
    setCoreOnly(false);
    setProvisionDismissed(true);
  }

  async function finishProvision() {
    closeProvision();
    const provision = await refreshProvision().catch(() => undefined);
    await engine.refresh();
    const requested = guideRequested.current;
    guideRequested.current = false;
    if (!(provision?.runtime_ready ?? runtimeReady) || (!requested && !guidePending)) return;
    promptAudioTools({ then: () => openGuide("cable") });
  }


  // Ctrl+F5 / F6 step through the catalog, same as the old shell.
  const shiftVoice = useCallback(async (delta: number) => {
    try {
      const cat = await invoke<{
        models?: Array<Record<string, unknown>>;
        selected_idx?: number;
      }>("voices_list");
      const list = cat.models || [];
      if (!list.length) return;
      // 以「真正在用」的音色为基准步进，不按持久化的 selected_idx —— 上次
      // 切换失败时那个下标是没生效的意图，从它数会越走越远。
      const curIdx = list.findIndex(
        (m) => modelKey(m as VoiceModel) === voiceIdRef.current,
      );
      const cur = curIdx >= 0 ? curIdx : Number(cat.selected_idx ?? -1);
      const next = ((cur < 0 ? 0 : cur) + delta + list.length) % list.length;
      const m = list[next];
      // Same dispatcher as the voice cards: rapid hotkey presses resolve to
      // the latest intent, and a repeated step to an already-pending target
      // doesn't submit twice.
      const out = await requestVoiceSwitch(m as VoiceModel, (info) =>
        applyVoiceChange({
          model: info.model,
          pitch: info.pitch,
          formant: info.formant,
          profileSummary: info.profileSummary,
        }),
      );
      if (out.kind === "error") {
        engineRef.current.reportError?.(out.error);
      }
    } catch {
      /* catalog unavailable */
    }
  }, [applyVoiceChange]);

  // Tray menu and global hotkeys drive the same actions as the dock, so the
  // shortcuts keep working while the window is hidden.
  //
  // The handlers close over `engine` and `shiftVoice`, and `useEngine` returns
  // a fresh object on every render — which the status poll causes once a
  // second. With those in the dependency array this effect re-ran that often,
  // and because `listen()` is async its cleanup ran while the promises were
  // still pending: it unregistered nothing. Six listeners leaked per second,
  // each one a live IPC registration on the Rust side, for as long as the app
  // stayed open. Register once and reach the current closures through a ref.
  const actionsRef = useRef({
    toggleRun: () => { },
    shiftVoice: (_d: number) => { },
    toggleMode: () => { },
    shiftPitch: (_d: number) => { },
    toggleCfgFlag: (_key: string) => { },
  });
  useEffect(() => {
    actionsRef.current = {
      toggleRun: () => {
        if (engine.provision.need_provision || engine.provision.runtime_ready === false) {
          setProvisionMinimized(false);
          setShowProvision(true);
        } else {
          void engine.toggleRun();
        }
      },
      shiftVoice: (d: number) => void shiftVoice(d),
      toggleMode: () =>
        setMode((m) => {
          const next: OutputMode = m === "vc" ? "bypass" : "vc";
          void engine.onMode(next);
          return next;
        }),
      // 底栏那根音高条的范围，两处必须一致 —— 快捷键推到 25 而条子最多 24，
      // 界面和引擎就对不上了。
      shiftPitch: (d: number) =>
        setPitch((p) => {
          const next = Math.min(24, Math.max(-24, p + d));
          if (next !== p) onPitch(next);
          return next;
        }),
      // 监听自己 / 音效总开关。两个都是布尔配置项，读一次翻一次写回去。
      // config_set 那边会负责推给正在跑的引擎（监听是热推，音效本来就是热键）。
      toggleCfgFlag: (key: string) => {
        void (async () => {
          try {
            const cfg = await invoke<Record<string, unknown>>("config_get");
            await invoke("config_set", { patch: { [key]: cfg[key] !== true } });
          } catch {
            /* 引擎没起来时按了也不该炸 */
          }
        })();
      },
    };
  });

  useEffect(() => {
    let disposed = false;
    const offs: Array<() => void> = [];
    const add = async (event: string, fn: () => void) => {
      const un = await listen(event, fn);
      // Cleanup may have already run while this was in flight.
      if (disposed) dropListen(un);
      else offs.push(un);
    };
    void add("tray://toggle-vc", () => actionsRef.current.toggleRun());
    void add("hotkey://toggle-vc", () => actionsRef.current.toggleRun());
    void add("hotkey://prev-voice", () => actionsRef.current.shiftVoice(-1));
    void add("hotkey://next-voice", () => actionsRef.current.shiftVoice(1));
    void add("hotkey://toggle-mode", () => actionsRef.current.toggleMode());
    void add("hotkey://pitch-up", () => actionsRef.current.shiftPitch(1));
    void add("hotkey://pitch-down", () => actionsRef.current.shiftPitch(-1));
    void add("hotkey://toggle-monitor", () =>
      actionsRef.current.toggleCfgFlag("monitor_self"),
    );
    void add("hotkey://toggle-fx", () =>
      actionsRef.current.toggleCfgFlag("fx_enabled"),
    );
    // hotkey://toggle-window 没有前端处理：窗口藏起来时 webview 可能被系统
    // 挂起，事件根本到不了这里。那个动作在 Rust 里就地做完了。
    void add("app://close-requested", () => setCloseAsk(true));
    return () => {
      disposed = true;
      offs.forEach((f) => dropListen(f));
    };
  }, []);

  // 取消了「全局」的那些快捷键，在这里接。
  //
  // Rust 只注册勾了「全局」的组合 —— 全局快捷键是独占的，被抢走的组合用户在
  // 别的软件里就按不出原本的功能了，所以每个都可以单独关掉。关掉的那些改由
  // 本窗口的 keydown 接住：只在 RVC Fabric 是当前窗口时生效，正好是用户要的。
  //
  // 不会和全局的重复触发：localHotkeyMap 只收 `_global` 为 false 的。
  useEffect(() => {
    let map = new Map<string, string>();
    let audioMap = new Map<string, AudioHotkeyBinding>();
    let alive = true;
    const reload = () => {
      void invoke<Record<string, unknown>>("config_get")
        .then((cfg) => {
          if (alive) {
            map = localHotkeyMap(cfg);
            audioMap = localAudioHotkeyMap(cfg);
          }
        })
        .catch(() => {
          /* 浏览器预览下没有配置 */
        });
    };
    reload();
    const onKey = (e: KeyboardEvent) => {
      if (e.repeat || typingInto(e.target)) return;
      const combo = comboFromEvent(e);
      if (!combo) return;
      const audioBinding = audioMap.get(combo);
      if (audioBinding) {
        e.preventDefault();
        void invoke("audio_hotkey_run", { bindingId: audioBinding.binding_id }).catch(() => {});
        return;
      }
      const action = map.get(combo);
      if (!action) return;
      e.preventDefault();
      const a = actionsRef.current;
      switch (action) {
        case "toggle-vc":
          a.toggleRun();
          break;
        case "toggle-mode":
          a.toggleMode();
          break;
        case "prev-voice":
          a.shiftVoice(-1);
          break;
        case "next-voice":
          a.shiftVoice(1);
          break;
        case "pitch-up":
          a.shiftPitch(1);
          break;
        case "pitch-down":
          a.shiftPitch(-1);
          break;
        case "toggle-monitor":
          a.toggleCfgFlag("monitor_self");
          break;
        case "toggle-fx":
          a.toggleCfgFlag("fx_enabled");
          break;
        // toggle-window 非全局时没有意义：窗口就在眼前，用不着「显示」它，
        // 而藏起来之后这个监听器也就收不到键了。忽略。
        default:
          break;
      }
    };
    window.addEventListener("keydown", onKey);
    // 设置页改完会重新注册一次全局快捷键；借同一个时机把这份表也重读。
    const un = listen("hotkeys://changed", reload);
    return () => {
      alive = false;
      window.removeEventListener("keydown", onKey);
      void un.then((f) => f());
    };
  }, []);

  const startupClear = langGateChecked && !showLangGate && !showProvision && !needsMigration && !audioTools.open && !guide.open;
  const unseenAnnouncements = announcements.items.filter((item) => !announcements.seen.has(item.id));
  const importantAnnouncement = !announcementShown.important && startupClear
    ? unseenAnnouncements.find((item) => item.level === "important") ?? null
    : null;
  const announcementDialog = announcementDetail ?? importantAnnouncement;
  const noticeAnnouncement = !announcementShown.notice && !announcementDialog && startupClear
    ? unseenAnnouncements.find((item) => item.level === "notice") ?? null
    : null;
  const closeAnnouncement = (item: Announcement) => {
    announcements.markSeen(item.id);
    setAnnouncementShown((shown) => ({ ...shown, [item.level]: true }));
    setAnnouncementDetail(null);
  };

  return (
    // 根容器不铺底色：底色在 html 上，壁纸层夹在中间。这里再铺一层不透明的
    // --bg 会把壁纸盖死 —— 这正是「背景图设了没反应」的另一半原因。
    <div className="h-full flex flex-col text-[var(--ink)] overflow-hidden relative">
      <TitleBar
        page={page}
        onPage={(id) => {
          if (id === "more") {
            // 顶部导航进入「其他」是普通页面导航，应回到页首；社区入口才滚到
            // 社媒区。清除社区请求也避免旧落点在返回时再次触发。
            setCommunityNonce(0);
            setMoreTopNonce((n) => n + 1);
          }
          setPage(id);
        }}
        compactNav={compactNav}
      />

      <LanguageGate
        open={showLangGate}
        onDone={() => {
          setShowLangGate(false);
          // 补全提示在选语言之前就取好了，换语言后重取一次。
          void refreshProvision().catch(() => { });
        }}
      />

      <RuntimeMigrationDialog
        open={!showLangGate && engine.provision.runtime_migration_required === true}
        onDone={async () => {
          try {
            await refreshProvision();
          } catch {
            /* status polling will retry */
          }
          await engine.refresh();
        }}
      />

      <ProvisionGate
        open={showProvision && !showLangGate && !needsMigration}
        initial={engine.provision}
        coreOnly={coreOnly}
        minimized={provisionMinimized}
        onMinimizedChange={setProvisionMinimized}
        onDone={() => void finishProvision()}
        onDismiss={() => {
          guideRequested.current = false;
          closeProvision();
        }}
      />

      <AudioToolsDialog
        open={audioTools.open}
        sizeBytes={audioTools.size}
        minimized={audioToolsMinimized}
        onMinimizedChange={setAudioToolsMinimized}
        orbSlot={showProvision && !showLangGate && !needsMigration && provisionMinimized ? 1 : 0}
        onClose={closeAudioTools}
      />

      <CommunityDownloadOrb
        activePage={page}
        orbSlot={
          (showProvision && !showLangGate && !needsMigration && provisionMinimized ? 1 : 0) +
          (audioTools.open && audioToolsMinimized ? 1 : 0)
        }
        onOpenCommunityPage={openCommunityPage}
        onOpenDownloads={() => openDownloadModels()}
      />

      <PageHost page={page}>
        {(id) => (
          <Suspense fallback={null}>
          {(() => {
          switch (id) {
            case "home":
              return (
                <HomePage
                  currentId={voiceId}
                  onOpenModels={openModels}
                  onOpenDsp={openDsp}
                  onOpenAudio={() => setPage("audio")}
                  onOpenCommunityPage={openCommunityPage}
                  onVoiceChange={applyVoiceChange}
                />
              );
            case "community":
              return (
                <CommunityPage
                  changelog={changelog.feed}
                  loading={changelog.loading}
                  announcements={announcements.items}
                  announcementsLoaded={announcements.loaded}
                  onReload={reloadCommunity}
                  downloadReason={extrasReason}
                  extrasFilter={extrasFilter}
                  scrollToDownloads={scrollToDownloads}
                />
              );
            case "audio":
              return <AudioPage onOpenDeviceSettings={openDeviceSettings} />;
            case "models":
              return (
                <ModelsPage
                  currentId={voiceId}
                  onVoiceChange={applyVoiceChange}
                  onDspChange={(id) => setDspId(id)}
                  onOpenCommunityPage={openCommunityPage}
                  focusKind={modelsKind}
                  focusNonce={modelsKindNonce}
                  onKindChange={setModelsKind}
                />
              );
            case "settings":
              return (
                <SettingsPage
                  status={deviceStatus as never}
                  onReloadDevices={() => engine.reloadDevices()}
                  devicesBusy={engine.devicesBusy}
                  workerAlive={Boolean(engine.status.worker_alive)}
                  onCheckUpdate={() => void checkUpdate()}
                  updateLine={updateLine}
                  updateBusy={updateBusy}
                  onOpenHelp={openHelp}
                  onOpenCommunity={openCommunity}
                  selectedTab={settingsTab}
                  onTabChange={setSettingsTab}
                  running={engine.running}
                  onRestart={restartVc}
                />
              );
            case "help":
              // 说明页要按用户真实的设备列表判断他装没装声卡，所以吃的是同一份
              // 收窄过的 deviceStatus（原始 status 每秒变两次半，会把页面刷爆）。
              return (
                <HelpPage
                  status={deviceStatus}
                  focus={helpFocus}
                  focusNonce={helpFocusNonce}
                  onOpenCommunity={openCommunity}
                  onStartGuide={() => void startGuide()}
                />
              );
            case "more":
              return (
                <MorePage
                  mobile={mobile}
                  status={engine.status}
                  provision={engine.provision}
                  onForceKill={requestForceKill}
                  onOpenProvision={() => {
                    setProvisionMinimized(false);
                    setShowProvision(true);
                  }}
                  onOpenDownloadModels={openDownloadModels}
                  focusCommunityNonce={communityNonce}
                  resetScrollNonce={moreTopNonce}
                />
              );
          }
          })()}
          </Suspense>
        )}
      </PageHost>

      <Modal open={Boolean(killAsk)} z={60} contained>
          <div
            ref={killDlgRef}
            tabIndex={-1}
            role="dialog"
            aria-modal="true"
            className="w-full max-w-[420px] rounded-[var(--r)] bg-[var(--surface)] shadow-[0_22px_56px_-18px_rgba(20,26,33,.34)] p-6 outline-none"
          >
            <h2 className="text-[16px] font-semibold m-0 mb-2">{t("s.killStsAskTitle")}</h2>
            <p className="text-[13px] text-[var(--help)] m-0 mb-5 leading-relaxed">{t("s.killStsAskBody")}</p>
            <div className="flex gap-2.5 justify-end">
              <Btn onClick={() => setKillAsk(false)}>{t("s.killStsAskKeep")}</Btn>
              <Btn primary danger onClick={() => void doForceKill()}>{t("s.killStsAskGo")}</Btn>
            </div>
          </div>
        </Modal>

      <Modal open={Boolean(closeAsk)} z={60} contained>
          <div
            ref={closeDlgRef}
            tabIndex={-1}
            role="dialog"
            aria-modal="true"
            className="w-full max-w-[420px] rounded-[var(--r)] bg-[var(--surface)] shadow-[0_22px_56px_-18px_rgba(20,26,33,.34)] p-6 outline-none"
          >
            <h2 className="text-[16px] font-semibold m-0 mb-2">{t("s.43b19c9a61")}</h2>
            <p className="text-[13px] text-[var(--help)] m-0 mb-4 leading-relaxed">{t("s.bc19958103")}</p>
            <Toggle
              look="inline"
              className="mb-5"
              checked={closeRemember}
              onChange={setCloseRemember}
              label={t("s.f75c86ad46")}
            />
            <div className="flex gap-2.5 justify-end">
              <button
                type="button"
                onClick={() => void answerClose(false)}
                className="text-[13px] px-3.5 py-2 rounded-[var(--rs)] bg-transparent text-[var(--ink-muted)] border-0 cursor-pointer shadow-[inset_0_0_0_1px_var(--line)]"
              >{t("s.3a070016e2")}</button>
              <button
                type="button"
                onClick={() => void answerClose(true)}
                className="text-[13px] font-semibold px-3.5 py-2 rounded-[var(--rs)] bg-[var(--accent-fill)] text-[var(--accent-ink)] border-0 cursor-pointer"
              >{t("s.aea56dcdfe")}</button>
            </div>
          </div>
        </Modal>

      {/* 撕裂这两条排在所有 Nudge 前面：用户正卡着，别让「要不要更新」
          「要不要开统计」挡在他前面。 */}
      <AudioRecoveryBanner status={engine.status} />
      <Leave>{engine.tearAsk ? (
        <Nudge
          title={t("s.tearTitle")}
          actions={
            <>
              <Btn onClick={engine.dismissTearAsk}>{t("s.tearKeep")}</Btn>
              <Btn primary onClick={() => void engine.applyTearAsk()}>
                {t("s.tearApply")}
              </Btn>
            </>
          }
        >
          {engine.tearAsk.message}
        </Nudge>
      ) : engine.notice ? (
        <Nudge
          title={t("s.tearTitle")}
          actions={<Btn onClick={engine.dismissNotice}>{t("s.cb63c62e50")}</Btn>}
        >
          {engine.notice}
        </Nudge>
      ) : null}</Leave>

      {/* 已知问题排在这里：比「要不要更新」重要（它解释的是用户此刻为什么用不了），
          但比撕裂靠后（那条是正在发生的卡顿）。一个会话里关掉就不再出现 ——
          不落配置，因为坑没填之前下次启动本来就该再说一次。 */}
      <Leave>{knownIssue ? (
        <Nudge
          title={knownIssue.title}
          actions={
            <>
              <Btn
                onClick={() => {
                  knownDismissed.current = true;
                  setKnownIssue(null);
                }}
              >{t("s.kiDismiss")}</Btn>
              {/* 有修复版本才给这个按钮：它说的「更新到 x.y.z」必须是真的。 */}
              {knownIssue.fixed_in ? (
                <Btn
                  primary
                  busy={updateBusy}
                  disabled={updateBusy}
                  onClick={() => void kiUpdate()}
                >
                  {t("s.kiUpdate", { v0: knownIssue.fixed_in })}
                </Btn>
              ) : null}
            </>
          }
        >
          {knownIssue.body}
          {kiNote ? <span className="block mt-1">{kiNote}</span> : null}
        </Nudge>
      ) : null}</Leave>

      {/* 同时最多出现一条。更新排最前 —— 它是开机 4 秒就出来的，那会儿另外
          两条的触发条件（用满 60 秒 / 变声十次）都还远没到。
          统计邀请次之，两条撞在一起会把底栏顶掉半个屏。 */}
      {/* 首次引导排在最前：更新提示是开机 4 秒就出来的，统计和关注更靠后，
          而这条只在用户第一次点「开启变声」的那几秒里有意义，错过就没了。
          它关掉之后被它压住的那条会自己顶上来。 */}
      <Leave>{unplugged ? (
        <Nudge
          title={t(unplugged.back ? "s.unplug.titleBack" : "s.unplug.title")}
          actions={
            <>
              <Btn onClick={() => setUnplugged(null)}>{t("s.unplug.ok")}</Btn>
              <Btn primary={!(unplugged.back && unplugged.wasRunning)} onClick={() => { setUnplugged(null); openGuide("devices"); }}>{t("s.unplug.pick")}</Btn>
              {unplugged.back && unplugged.wasRunning ? <Btn primary onClick={() => { setUnplugged(null); void engine.toggleRun(); }}>{t("s.unplug.resume")}</Btn> : null}
            </>
          }
        >{t(unplugged.back ? "s.unplug.bodyBack" : unplugged.wasRunning ? "s.unplug.bodyRunning" : "s.unplug.bodyIdle", { device: unplugDevice, name: unplugged.name })}</Nudge>
      ) : trouble && classifyTrouble(engine.lastError) === "voice" ? (
        // 没选音色不是故障，不走诊断说明：直接说清楚，给一个能按的下一步。
        <Nudge
          title={t("s.trouble.voice.title")}
          actions={
            <>
              <Btn onClick={() => setTroubleSeen(engine.lastError)}>{t("s.trouble.dismiss")}</Btn>
              <Btn primary onClick={() => { setTroubleSeen(engine.lastError); openModels(); }}>{t("s.trouble.voice.act")}</Btn>
            </>
          }
        >{t("s.trouble.voice.body")}</Nudge>
      ) : updateOffer ? (
        <UpdateNudge
          offer={updateOffer}
          working={updateWorking}
          busy={updateBusy}
          error={updateError}
          result={updateResult}
          line={updateLine}
          onAccept={() => void acceptUpdate()}
          onDismiss={dismissUpdate}
        />
      ) : noticeAnnouncement ? (
        <AnnouncementNudge
          item={noticeAnnouncement}
          onDismiss={() => closeAnnouncement(noticeAnnouncement)}
          onDetail={() => setAnnouncementDetail(noticeAnnouncement)}
        />
      ) : askTelemetry ? (
        <Nudge
          title={t("s.b9feeeb3a8")}
          actions={
            <>
              <Btn onClick={() => void answerTelemetry(false)}>{t("s.206f264868")}</Btn>
              <Btn primary onClick={() => void answerTelemetry(true)}>{t("s.d9702f047c")}</Btn>
            </>
          }
        >{t("s.9546e0b7e2")}</Nudge>
      ) : askFollow ? (
        <Nudge
          title={t("s.d359cf1384")}
          actions={
            <>
              <Btn onClick={closeFollow}>{t("s.6aa652ccb5")}</Btn>
              {followLinks().map((l) => (
                <Btn
                  key={l.url}
                  onClick={() => {
                    // 二维码那条（QQ 群）没有能跳的地址，点开是图片。
                    // 浮层留着不关：关掉它这条邀请就不会再出现，用户扫完码
                    // 想再看一眼群名都没地方看了。
                    if (l.qr) {
                      setQr({ src: l.qr, label: l.title });
                      return;
                    }
                    void openExternal(l.url);
                    closeFollow();
                  }}
                >
                  {l.short}
                </Btn>
              ))}
            </>
          }
        >{t("s.7f3ebfb67b")}</Nudge>
      ) : null}</Leave>

      <AnnouncementDialog
        item={announcementDialog}
        onClose={() => { if (announcementDialog) closeAnnouncement(announcementDialog); }}
      />

      <ErrorDialog
        open={Boolean(trouble && classifyTrouble(engine.lastError) !== "voice")}
        onClose={() => setTroubleSeen(engine.lastError)}
        text={engine.lastError}
        feature="realtimevoicechange"
        extraAction={{
          label: t("s.trouble.check"),
          run: () => {
            setTroubleSeen(engine.lastError);
            setSelfCheckOpen(true);
          },
        }}
      />

      <Leave>{qr ? (
        <QrDialog src={qr.src} label={qr.label} onClose={() => setQr(null)} />
      ) : null}</Leave>

      <WebDialogHost />
      <NativeDialogHint />

      <Dock
        voiceName={voiceName}
        dspName={dspName}
        onStopDsp={stopDsp}
        voiceIndex={voicePos}
        pitch={pitch}
        formant={formant}
        onPitch={handlePitch}
        onFormant={handleFormant}
        mode={mode}
        onMode={handleMode}
        running={engine.running || engine.starting}
        onToggleRun={() => {
          if (engine.provision.need_provision || engine.provision.runtime_ready === false) {
            setProvisionMinimized(false);
            setShowProvision(true);
          } else {
            void engine.toggleRun({ dspId });
          }
        }}
        profileSummary={profileSummary}
        statusTitle={mobile.status.running && mobile.status.selected ? t("mobile.running") : engine.title}
        pairedMobile={mobile.status.connected ? t("mobile.paired") : undefined}
        statusSub={engine.sub}
        progress={engine.progress}
        loading={engine.starting && engine.progress == null}
        step={engine.step}
        slowDisk={slowDisk}
        micDb={engine.micDb}
        thresholdDb={engine.thresholdDb}
        showSelfCheck={engine.status?.state === "error" && !(trouble && !unplugged)}
        onSelfCheck={() => setSelfCheckOpen(true)}
      />
      <Leave>{selfCheckOpen ? <LinkCheckDialog onClose={() => setSelfCheckOpen(false)} /> : null}</Leave>
      <SetupGuide
        open={guide.open && !showLangGate && !showProvision && !needsMigration && !audioTools.open}
        step={guide.step}
        onStep={(step) => setGuide((g) => ({ ...g, step }))}
        onMinimize={() => setGuide((g) => ({ ...g, open: false, pill: true }))}
        onFinish={finishGuide}
        status={deviceStatus as Record<string, unknown>}
        workerAlive={Boolean(engine.status.worker_alive)}
        devicesBusy={engine.devicesBusy}
        onReloadDevices={() => engine.reloadDevices()}
        onRestart={restartVc}
        running={engine.running}
        starting={engine.starting}
        micDb={engine.micDb ?? undefined}
        cableDb={engine.cableDb ?? undefined}
        onToggleRun={() => void engine.toggleRun()}
        onNavigate={setPage}
      />
      <Leave>{guide.pill && !guide.open && !showLangGate && !showProvision && !needsMigration && !audioTools.open ? <GuidePill step={guide.step} onOpen={() => openGuide()} onClose={finishGuide} /> : null}</Leave>
    </div>
  );
}
