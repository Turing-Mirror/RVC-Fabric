import { errorText, errorSummary, errorWithTitle, needVoiceError } from "../lib/diagnostics";
import { useCallback, useEffect, useRef, useState } from "react";
import { invoke } from "../lib/invoke";
import {
  ensureEngine,
  getEngineStatus,
  getProvisionStatus,
  isLoadPhase,
  listDevices,
  loadProgress,
  setHot,
  startVc,
  statusSub,
  statusTitle,
  startupStep,
  stopVc,
  type EngineStatus,
  type ProvisionStatus,
} from "../lib/engine";
import type { OutputMode } from "../components/Dock";
import { getConfig } from "../lib/config";
import { applyVoiceToEngine } from "../lib/voiceApply";
import { t } from "../i18n/t";
import { useI18n } from "../i18n";

export function useEngine() {
  const { ready: i18nReady } = useI18n();
  const [status, setStatus] = useState<EngineStatus>({});
  const [provision, setProvision] = useState<ProvisionStatus>({});
  const [busy, setBusy] = useState(false);
  // Read by the adaptive poll without making it a dependency.
  const stateRef = useRef<string>("idle");
  const [lastError, setLastError] = useState("");
  // 手工上报的错误（快捷键切音色失败这类不走 status.json 的）：running
  // 轮询每次都会清 lastError，不给个保留窗的话错误一闪而过根本看不见。
  const manualErr = useRef<{ msg: string; until: number } | null>(null);
  // What the next start will send. Seeded from the saved config via
  // `syncParams`, not guessed: these used to default to 15 / 1.2 and were only
  // ever written when the user dragged a slider, so a first 开启变声 pushed a
  // +15 semitone shift while the dock read +0 — and overwrote the parameters
  // the selected voice's own profile had just applied. 0 / 0 is the neutral
  // value, so a missed sync is now a no-op instead of a surprise.
  const pitchRef = useRef(0);
  const formantRef = useRef(0);
  const modeRef = useRef<OutputMode>("vc");
  const hotTimer = useRef<number | null>(null);
  // 防抖窗口内各字段的最后值。以前每次 schedule 只带当次调用的 patch，
  // 先拖音高再拖共鸣就把音高丢了 —— 待发的是字段合并后的一份。
  const hotPending = useRef<Parameters<typeof setHot>[0]>({});
  const startingRef = useRef(false);
  // 用户**亲手**发起的「开启变声」操作：从按下那一刻（意图）到 startVc
  // 真正落定（结果）都由这一个 op 管 —— 轮询报 idle/running、准备期的
  // getConfig/assets 等待、取消和卸载，都不许绕过它提前结算等待者。
  const startOpRef = useRef<{
    waiters: ((st: EngineStatus) => void)[];
    settled: EngineStatus | null;
    /** engine_start_vc 已经发出去了吗。取消一个没派发的启动直接落定 idle；
     *  已派发的必须等 stop 的结局说话 —— stop 没回来就报 idle 是谎报。 */
    dispatched: boolean;
  } | null>(null);
  const lastStartRef = useRef<EngineStatus | null>(null);
  // op 的 React 镜像：立起/落定都触发重渲染，让「停止」按钮在准备期就可见。
  const [startPending, setStartPending] = useState(false);
  const [swapHint, setSwapHint] = useState(false);
  const swapRef = useRef<AbortController | null>(null);
  const dspStopRef = useRef<Promise<EngineStatus> | null>(null);
  const stopStream = useCallback(() => {
    // 用户按停止或麦克风断开时，复用换音色已发出的软停，并取消后续启动。
    swapRef.current?.abort();
    swapRef.current = null;
    setSwapHint(false);
    return dspStopRef.current ?? stopVc(false);
  }, []);
  const progressRef = useRef<number | null>(null);
  /** The stop started because the microphone bridge failed, while it runs. */
  const bridgeStopRef = useRef<Promise<void> | null>(null);
  /** One automatic stop per bridge failure; cleared once the failure is gone. */
  const bridgeLatchRef = useRef(false);
  /** Bumped when the automatic stop lands; status replies asked for before it are stale. */
  const statusGenRef = useRef(0);

  /**
   * 落定一次用户启动：幂等 —— 取消/卸载先行结算过的 op，迟到的 start
   * resolve 不许把等待者再结算一遍。
   */
  const settleStart = useCallback(
    (
      op: {
        waiters: ((st: EngineStatus) => void)[];
        settled: EngineStatus | null;
        dispatched: boolean;
      },
      st: EngineStatus,
    ) => {
      if (op.settled) return;
      op.settled = st;
      lastStartRef.current = st;
      if (startOpRef.current === op) startOpRef.current = null;
      setStartPending(startOpRef.current != null);
      for (const w of op.waiters.splice(0)) {
        try {
          w(st);
        } catch {
          /* 等待者自己的链上处理，跟我们无关 */
        }
      }
    },
    [],
  );

  // 卸载时还有在途启动：等待者不能成孤儿，落定 idle 让它们干净收尾。
  useEffect(
    () => () => {
      swapRef.current?.abort();
      swapRef.current = null;
      const op = startOpRef.current;
      if (op && op.settled == null) settleStart(op, { state: "idle" });
    },
    [settleStart],
  );

  // 运行时是不是已经补全了。用 ref 是因为轮询回调要读它，又不能让它进依赖 ——
  // 进了依赖每次翻转都会重建定时器。
  const runtimeReadyRef = useRef<boolean | undefined>(undefined);

  /**
   * 重新问一次运行时状态；补全完成的那一刻自动把引擎拉起来。
   *
   * 以前这个只在挂载时问一次。于是「下载 → 解压 → 装好」之后，
   * `provision.runtime_ready` 还停在 false，「开启变声」照样被
   * `toggleRun` 开头那道闸拦下来说「运行时未就绪」—— 用户唯一的出路是重启
   * 软件，因为重启才会重新问一次。装完就该能用，不该要重启。
   */
  const refreshProvision = useCallback(async () => {
    try {
      const p = await getProvisionStatus();
      setProvision(p);
      const wasReady = runtimeReadyRef.current;
      runtimeReadyRef.current = p.runtime_ready;
      // false → true 的那一下：worker 还从来没起来过，现在可以起了。
      if (wasReady === false && p.runtime_ready !== false) {
        setLastError("");
        const st = await ensureEngine();
        setStatus(st);
      }
      return p;
    } catch {
      return undefined;
    }
  }, []);

  const refresh = useCallback(async () => {
    // 运行时还没就绪时，顺带盯着它 —— 补全是在另一个组件里跑的，装完那一刻
    // 没有事件通知这里。就绪之后就不再问了，免得每秒一次白跑文件检查。
    if (runtimeReadyRef.current === false) {
      void refreshProvision();
    }
    const gen = statusGenRef.current;
    try {
      const raw = await getEngineStatus();
      if (gen !== statusGenRef.current) return;
      const state = String(raw.state || "idle");
      // 假启动：后端已把 starting 摊成 idle，前端 startingRef 也要松掉，
      // 否则底栏主按钮仍显示「启动中」且点不动。
      if (state !== "starting" && startingRef.current) {
        startingRef.current = false;
      }
      const st: EngineStatus =
        state === "starting" &&
        raw.worker_alive === false &&
        !startingRef.current
          ? { ...raw, state: "idle" } // 没有活 worker 的 starting 是陈旧 status
          : raw;
      stateRef.current = String(st.state || "idle");
      progressRef.current = loadProgress(st);
      setStatus(st);
      if (st.mic_bridge_error !== true) bridgeLatchRef.current = false;
      if (st.mic_bridge_error === true) {
        // The voice no longer reaches the output while the engine keeps running.
        // Stop it once, so the dock does not keep saying that voice changing is on.
        if (st.state === "running" && !bridgeLatchRef.current && !startOpRef.current) {
          bridgeLatchRef.current = true;
          bridgeStopRef.current = stopStream()
            .then(
              (stopped) => {
                statusGenRef.current += 1;
                bridgeLatchRef.current = false;
                if (startOpRef.current == null) {
                  stateRef.current = String(stopped.state || "idle");
                  setStatus(stopped);
                }
                setLastError(errorWithTitle("", "audio.microphoneBridgeStopped", "realtimevoicechange"));
              },
              () => setLastError(errorWithTitle("", "audio.microphoneBridgeFailed", "realtimevoicechange")),
            )
            .finally(() => { bridgeStopRef.current = null; });
        } else if (!bridgeStopRef.current && !startOpRef.current) {
          setLastError(errorWithTitle("", "audio.microphoneBridgeFailed", "realtimevoicechange"));
        }
      } else if (st.state === "error" && st.error) {
        setLastError(errorText(st.diagnostic ?? st.error));
      } else if (st.state === "running") {
        if (!manualErr.current || manualErr.current.until <= Date.now()) {
          manualErr.current = null;
          setLastError("");
        }
      }
      // idle 不要清 lastError：start 失败后 worker 可能马上被一条 set
      // 写回 idle，这里一清底栏就变回「引擎就绪」，像没点过。
    } catch (e) {
      if (gen !== statusGenRef.current) return;
      setLastError(String(e));
    }
  }, [refreshProvision, stopStream]);

  useEffect(() => {
    if (!i18nReady) return;
    let cancelled = false;
    (async () => {
      try {
        const p = await getProvisionStatus();
        if (!cancelled) setProvision(p);
        // 记下开局状态。refresh 的轮询靠它决定要不要继续盯着运行时。
        runtimeReadyRef.current = p.runtime_ready;
        // Only ensure worker when Runtime is complete
        if (p.runtime_ready !== false) {
          const st = await ensureEngine();
          if (!cancelled) setStatus(st);
        } else {
          // 缺运行时不算出错：底栏已显示补全提示，点「开启变声」才弹补全窗。
          const st = await getEngineStatus();
          if (!cancelled) setStatus(st);
        }
      } catch (e) {
        if (!cancelled) setLastError(String(e));
      }
    })();
    // Adaptive poll. A fixed 400ms meant ~9000 status.json reads an hour even
    // with the window hidden in the tray and nothing running. The Tk shell used
    // 1s normally and only sped up to ~300ms while converting, because the mic
    // meter is the sole thing that needs to be live.
    let id = 0;
    let currentMs = 0;
    const pick = () =>
      document.visibilityState === "hidden"
        ? 2000
        : stateRef.current === "starting" || progressRef.current != null
          ? 250
          : stateRef.current === "running"
            ? 400
            : 1000;
    const arm = () => {
      const ms = pick();
      if (ms === currentMs && id) return;
      currentMs = ms;
      if (id) window.clearInterval(id);
      id = window.setInterval(() => {
        void refresh();
        arm(); // re-evaluate after each tick
      }, ms);
    };
    arm();
    document.addEventListener("visibilitychange", arm);

    return () => {
      cancelled = true;
      document.removeEventListener("visibilitychange", arm);
      if (id) window.clearInterval(id);
      if (hotTimer.current) window.clearTimeout(hotTimer.current);
    };
  }, [refresh, i18nReady]);

  const running = status.state === "running";

  // 「已自动降低精度」那句话，用完即弃。
  const [notice, setNotice] = useState("");
  // 「要放宽延迟吗」那个询问。null = 没在问。
  const [tearAsk, setTearAsk] = useState<
    null | { message: string; blockTime: number }
  >(null);

  // 撕裂判定：把心跳里的累计欠载数喂给壳，壳按增速判断。
  //
  // 判定状态（窗口、冷却）全在 Rust 那边，这里只负责传数和显示结果 ——
  // 放前端的话换页、重渲染都会把状态弄丢。
  const tearAsked = useRef(false);
  useEffect(() => {
    if (!running) {
      tearAsked.current = false;
      try {
        void invoke("tearing_reset").catch(() => undefined);
      } catch {
        /* not in Tauri */
      }
      return;
    }
    const n = Number(status.underrun || 0);
    try {
      void invoke<{ action?: string; message?: string; block_time?: number }>(
        "tearing_step",
        { underrun: n },
      )
        .then((r) => {
          if (!r || r.action === "none") return;
          if (r.action === "lowered") {
            // 旧壳会自动改 f0 并回这条。现在撕裂判定不再动音高算法，
            // 收到也只当提示，绝不把 rmvpe 改回去。
            setNotice(String(r.message || ""));
            return;
          }
          if (r.action === "ask_block") {
            // 这一步要停流重开，问过再动。一次会话只问一次 —— 他说了不要，
            // 就别每隔十几秒再弹一遍。
            if (tearAsked.current) return;
            tearAsked.current = true;
            setTearAsk({
              message: String(r.message || ""),
              blockTime: Number(r.block_time || 0),
            });
          }
        })
        .catch(() => undefined);
    } catch {
      /* not in Tauri */
    }
  }, [running, status.underrun]);
  const bootCode =
    String(status.message_code || "") === "engine.starting" ||
    String(status.message_code || "") === "engine.importing";
  // 导入推理库不是「变声启动中」：底栏按钮仍应是「开启变声」。
  const starting =
    startingRef.current ||
    startPending ||
    (status.state === "starting" && !bootCode) ||
    busy;

  const toggleRun = useCallback(async (opts?: { dspId?: string }) => {
    if (provision.need_provision || provision.runtime_ready === false) {
      setLastError(
        String(provision.message || t("s.6aa0d5bedd")),
      );
      return;
    }
    // The automatic stop after a bridge failure is already doing what this click asks for.
    if (bridgeStopRef.current) {
      await bridgeStopRef.current;
      return;
    }
    // 开机导入推理库时 status 也会是 starting。那一下点按钮必须是「开启」，
    // 不能被当成「停止」把还没发出去的 start 吃掉。
    const pendingOp = startOpRef.current;
    const stopping =
      running ||
      swapRef.current != null ||
      startingRef.current ||
      (pendingOp != null && pendingOp.settled == null);
    // 「开启」意图在按下这一刻就认领：getConfig / 资源检查中间隔着好几个
    // await，不立 op 的话这期间点音色会被当成空闲、双击也会漏成两次 start。
    const startOp: {
      waiters: ((st: EngineStatus) => void)[];
      settled: EngineStatus | null;
      dispatched: boolean;
    } | null = stopping ? null : { waiters: [], settled: null, dispatched: false };
    if (startOp) {
      startOpRef.current = startOp;
      setStartPending(true);
    }
    const failStart = (error: string) => {
      setLastError(error);
      if (startOp) settleStart(startOp, { state: "error", error });
    };
    let dspOnly = Boolean(opts?.dspId?.trim());
    let dspId = String(opts?.dspId || "").trim();
    if (!stopping) {
      try {
        const cfg = await getConfig();
        if (!dspOnly) {
          // `dsp_active` 是后端 `config::wants_dsp` 的结论，前端不再自己推。
          //
          // 这里以前是「dsp_enabled 或 dsp_preset 非空」—— 比后端那套松：
          // 配置里剩一个旧预设名就算纯 DSP，于是下面 `activateDsp` 会在开启
          // 前把 pth_path 清掉、让引擎丢掉模型。用户明明选好了音色，一点
          // 「开启变声」就被抹掉，只能反复切模型碰运气。
          dspOnly = Boolean(cfg.dsp_active);
          dspId = dspOnly ? String(cfg.dsp_preset || "").trim() : "";
        }
        if (!dspOnly) {
          const pth = String(cfg.pth_path || cfg.last_model_path || "").trim();
          const last = String(cfg.last_model || "").trim();
          if (!pth && !last) {
            failStart(needVoiceError());
            return;
          }
        }
      } catch {
        /* 预览模式：没有配置就让后面的 start 自己报 */
      }
    }
    if (!stopping && !dspOnly) {
      try {
        const { ensureEngineCoreOrPrompt } = await import("../lib/downloadModels");
        const ok = await ensureEngineCoreOrPrompt(t("s.vcNeedEngineCore"));
        if (!ok) {
          failStart(t("s.vcNeedEngineCoreShort"));
          return;
        }
      } catch {
        /* 预览模式忽略 */
      }
    }
    // 准备期间用户又按了一下：stop 分支已经把 op 落定成 idle，这次启动
    // 作废，不许再把 startVc 发出去。
    if (startOp && startOp.settled != null) return;
    setBusy(true);
    setLastError("");
    try {
      if (stopping) {
        // 在途启动被这下取消。还没派发 startVc 的：落定 idle 就行。
        // 已经派发的：worker 可能真在起 —— 等待者不许听一句假的 idle，
        // 要等 stop 的结局；stop 失败则把结算权还给在途 start 自己的结果。
        if (pendingOp && pendingOp.settled == null && !pendingOp.dispatched) {
          settleStart(pendingOp, { state: "idle" });
        }
        startingRef.current = false;
        // 软停：只停音频流，worker 进程留下。force 会杀掉整棵 Python，
        // 下次开启还要再冷启动 torch/CUDA。
        const st = await stopStream();
        if (pendingOp && pendingOp.settled == null) {
          settleStart(pendingOp, st.state ? st : { ...st, state: "idle" });
        }
        // stop 的 await 期间用户可能已经又开了新一轮：settleStart 只清
        // 自己那个 op，此刻 ref 仍非空 = 有 B 接管，旧 stop 的 idle 结果
        // 不许盖掉新 op 的界面状态。
        if (startOpRef.current == null) setStatus(st);
      } else {
        startingRef.current = true;
        if (dspOnly && dspId) {
          // 每次纯 DSP 开启都重新落盘一次：inuse 若漏了 dsp_enabled，
          // worker 会当成没选音色，报 Please choose the .pth file。
          const { activateDsp } = await import("../lib/engine");
          await activateDsp(dspId);
        }
        // 不再在 start 前推 function=vc：那条 set 会跟 start 抢槽，失败时
        // 还会把 error 盖成「参数已应用」。音高由 start 读 inuse、成功后再热补。
        // 取消可能落在 activateDsp 的 await 上：派发前再验一次，然后才打标记。
        if (startOp && startOp.settled != null) return;
        if (startOp) startOp.dispatched = true;
        const st = await startVc();
        // 这次启动已被取消/结算：迟到的 resolve 是被取消那次的余响，
        // 不许再写 status/错误 —— 界面归当前持有者或轮询管。
        if (startOp && startOp.settled != null) return;
        setStatus(st);
        // 落定这一刻放行在等的选音色请求 —— 它们要按这份真实结果决定
        // 补 swap 还是报错，不许拿启动前的快照猜。
        if (startOp) settleStart(startOp, st);
        if (st.state === "error" && st.error) {
          setLastError(errorText(st.diagnostic ?? st.error));
        } else if (st.state !== "running") {
          setLastError(
            st.diagnostic
              ? errorText(st.diagnostic)
              : st.error || st.message
                ? errorText(st.error || st.message)
                : needVoiceError(),
          );
        } else {
          setLastError("");
        }
      }
    } catch (e) {
      // 被取消/结算过的 op 抛出的迟到错误不写底栏 —— 那是旧一轮的事。
      if (!(startOp && startOp.settled != null)) {
        setLastError(String(e));
      }
      if (startOp) {
        // 启动分支抛错也要放行等待者：它们等的是「这次 start 的结果」，
        // 拒绝一样是结果。
        settleStart(startOp, { state: "error", error: String(e) });
      }
      await refresh();
    } finally {
      // 只有没有更新一轮操作接管时才动 starting/busy：被取消后用户
      // 可能已经开了 B，这两个标志位归 B 管，旧调用的 finally 不许清。
      if (startOpRef.current == null) {
        startingRef.current = false;
        setBusy(false);
      }
    }
  }, [running, refresh, provision, settleStart, stopStream]);

  /**
   * 用户亲手发起的变声启动还在等结果吗。`starting`/`status.state` 不行：
   * 开机预热和导入推理库也报 starting，而那时点音色只是记选择。op 从
   * 按下那一刻立起，准备期的 config/assets 等待也算在途。
   */
  const userStartPending = useCallback(() => {
    const op = startOpRef.current;
    return op != null && op.settled == null;
  }, []);

  /**
   * 等在途的用户启动落定，resolve 拿到那份 status。没有在途启动时立刻
   * resolve 最近一次的结果（没有启动过就是空对象）—— 调用方刚判过
   * pending 再来等，落定可能抢在订阅前发生。
   */
  const awaitUserStart = useCallback((): Promise<EngineStatus> => {
    const op = startOpRef.current;
    if (op && op.settled == null) {
      return new Promise<EngineStatus>((res) => {
        op.waiters.push(res);
      });
    }
    return Promise.resolve(lastStartRef.current ?? {});
  }, []);

  /**
   * Ask the worker to re-enumerate audio devices.
   *
   * 「重载设备列表」 was wired to `refresh()`, which only re-reads status.json —
   * it never asked the worker for anything. The lists therefore stayed empty
   * until the worker happened to enumerate on its own (part of the 20–40 s
   * cold start), and clicking the button only appeared to work because by then
   * enough time had passed.
   */
  const [devicesBusy, setDevicesBusy] = useState(false);
  /** 重新枚举设备，返回最新状态；失败时返回 null。 */
  const reloadDevices = useCallback(async (): Promise<EngineStatus | null> => {
    setDevicesBusy(true);
    try {
      const st = await listDevices();
      setStatus(st);
      if (st.state === "error" && st.error) setLastError(errorText(st.diagnostic ?? st.error));
      return st;
    } catch (e) {
      setLastError(String(e));
      return null;
    } finally {
      setDevicesBusy(false);
    }
  }, []);

  /**
   * 把一条不走 status.json 的错误放上底栏副标题（快捷键切音色、换模型
   * 未被引擎确认等）。保留一个读得完的时间窗，不被 running 轮询立刻清掉；
   * 真实的引擎错误照旧由 status 覆盖它。
   */
  const reportError = useCallback((msg: string) => {
    if (!msg) return;
    manualErr.current = { msg, until: Date.now() + 4000 };
    setLastError(msg);
  }, []);

  const scheduleHot = useCallback(
    (patch: Parameters<typeof setHot>[0]) => {
      hotPending.current = { ...hotPending.current, ...patch };
      if (hotTimer.current) window.clearTimeout(hotTimer.current);
      hotTimer.current = window.setTimeout(() => {
        const merged = hotPending.current;
        hotPending.current = {};
        // 契约：idle 的 setHot 结构性地返回 Ok（只落盘）。走到 catch 的
        // 是真失败 —— 参数没送进去，不能悄悄吞掉。
        void setHot(merged).catch((e) => {
          reportError(e instanceof Error ? e.message : String(e));
        });
      }, 80);
    },
    [reportError],
  );

  const onPitch = useCallback(
    (v: number) => {
      pitchRef.current = v;
      scheduleHot({ pitch: v });
    },
    [scheduleHot],
  );

  const onFormant = useCallback(
    (v: number) => {
      formantRef.current = v;
      scheduleHot({ formant: v });
    },
    [scheduleHot],
  );

  const onMode = useCallback(
    (m: OutputMode) => {
      modeRef.current = m;
      scheduleHot({ function: m });
    },
    [scheduleHot],
  );

  /**
   * Adopt values that changed outside the sliders — the saved config on start,
   * and the selected voice's profile on every switch. Does not push anything to
   * the worker: the caller already did, or `voices_select` wrote them.
   */
  const syncParams = useCallback(
    (p: { pitch?: number; formant?: number; mode?: OutputMode }) => {
      if (p.pitch != null && Number.isFinite(p.pitch)) pitchRef.current = p.pitch;
      if (p.formant != null && Number.isFinite(p.formant)) {
        formantRef.current = p.formant;
      }
      if (p.mode) modeRef.current = p.mode;
    },
    [],
  );

  const applyVoice = useCallback(async () => {
    // 连选时，上一轮的 refresh 已读到 running，React 可能还显示软停时的 idle。
    if (!running && stateRef.current !== "running" && !userStartPending()) return;

    swapRef.current?.abort();
    const swap = new AbortController();
    swapRef.current = swap;
    setSwapHint(true);
    try {
      await applyVoiceToEngine({
        userStartPending,
        awaitUserStart,
        stopDsp() {
          dspStopRef.current = stopVc(false).finally(() => {
            dspStopRef.current = null;
          });
          return dspStopRef.current;
        },
      }, swap.signal);
    } finally {
      // 同目标或派发失败时可能没有 vc.running 心跳，提示随请求一起结束。
      if (swapRef.current === swap) {
        swapRef.current = null;
        setSwapHint(false);
        await refresh();
      }
    }
  }, [running, userStartPending, awaitUserStart, refresh]);

  const hinted: EngineStatus =
    swapHint && !isLoadPhase(status)
      ? {
          ...status,
          message_code: "vc.swapping",
          message: status.message || t("msg.vc.swapping"),
          progress:
            loadProgress(status) != null ? status.progress : 15,
        }
      : status;

  const sub =
    (lastError ? errorSummary(lastError, "realtimevoicechange") : "") ||
    (provision.need_provision
      ? String(provision.message || t("s.d725011356"))
      : statusSub(hinted));

  return {
    status,
    provision,
    running,
    starting: starting || swapHint,
    busy,
    progress: loadProgress(hinted),
    applyVoice,
    lastError,
    reportError,
    userStartPending,
    awaitUserStart,
    toggleRun,
    onPitch,
    onFormant,
    onMode,
    syncParams,
    refresh,
    refreshProvision,
    notice,
    dismissNotice: () => setNotice(""),
    tearAsk,
    // 用户点了「保持现状」：关掉就好，这一轮会话不会再问第二次。
    dismissTearAsk: () => setTearAsk(null),
    // 用户点了「放宽延迟」。block_time 是冷参数，改完要停流重开。
    applyTearAsk: async () => {
      const bt = tearAsk?.blockTime || 0;
      setTearAsk(null);
      if (bt <= 0) return;
      try {
        await invoke("config_set", { patch: { block_time: bt } });
      } catch {
        /* 改不动就维持现状，别把用户卡在一个弹不掉的框里 */
      }
    },
    reloadDevices,
    devicesBusy,
    title: statusTitle(hinted),
    sub,
    step: startupStep(hinted),
    // Worker writes `input_db` (dBFS) and carries the gate as `threhold`
    // (upstream spelling). Map both with the Tk shell's formula so the meter
    // reads identically: frac = (clamp(db, -60, 0) + 60) / 60.
    // 电平只在流真的开着时才有意义：status.json 留着上次运行写的最后一个读数，
    // 停下来还拿它画条，等于假装在听 —— Dock 注释也写死了 idle 时给 null。
    micDb: !running || status.input_db === undefined || status.input_db === null
      ? null
      : Number(status.input_db),
    cableDb: !running || status.cable_db === undefined || status.cable_db === null
      ? null
      : Number(status.cable_db),
    thresholdDb: Number(status.threhold ?? -60),
  };
}
