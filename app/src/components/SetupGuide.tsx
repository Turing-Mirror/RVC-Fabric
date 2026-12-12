import { ErrorDialog } from "./ErrorNote";
import { diagnosticOf } from "../lib/diagnostics";
import { useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { invoke } from "../lib/invoke";
import { Switch } from "trm-ui";
import { Btn } from "./ui";
import { Field } from "./controls";
import { Select } from "./Select";
import { MicTest } from "./MicTest";
import { Modal } from "./Modal";
import { t } from "../i18n/t";
import { useI18n } from "../i18n";
import { useConfig } from "../hooks/useConfig";
import { setConfig } from "../lib/config";
import { pickMonitorDevice } from "../lib/deviceSetup";
import { useOneClickSetup } from "../lib/oneClickSetup";
import { useCableCheck } from "../lib/cableCheck";
import { buildRoutes, detectRoutes, deviceNames, useVbCable } from "../lib/routes";
import { formatLocalizedList } from "../lib/voiceDisplay";
import { issueLink, qqGroupLink } from "../lib/links";
import { openExternal } from "../lib/external";
import type { PageId } from "../lib/nav";

/**
 * 新手引导：运行时装好之后，从这里一步步走到「对方听得见」。
 *
 * 与运行时的弹窗是同一种样子：一次只做一件事，做完了点下一步。每一步的完成与否
 * 按真实状态判断（装没装声卡、选没选音色、变声开没开），不靠用户自己勾。
 * 需要去别的页面办的事（下载音色）先把引导收成右下角的一个小按钮，办完点它回来。
 * 说明页里的「第一次变声」是同一条路径的文字版，从那里也能再打开引导。
 */

export type GuideStep = "cable" | "voice" | "devices" | "try" | "share";
export const GUIDE_STEPS: GuideStep[] = ["cable", "voice", "devices", "try", "share"];

/** 各步是否已完成。取自 onboarding_status 与引擎状态。 */
type Done = Partial<Record<GuideStep, boolean>>;

type Props = {
  open: boolean;
  step: GuideStep;
  onStep: (s: GuideStep) => void;
  /** 收起成小按钮，稍后继续。 */
  onMinimize: () => void;
  /** 走完了，或用户明确不要了。 */
  onFinish: () => void;
  /** 引擎报的设备列表与状态，和设置页、说明页同一份。 */
  status?: Record<string, unknown>;
  workerAlive: boolean;
  devicesBusy: boolean;
  onReloadDevices: () => Promise<unknown> | void;
  /** 停止再开启变声，让冷参数生效。 */
  onRestart?: () => Promise<void>;
  running: boolean;
  starting: boolean;
  micDb?: number;
  /** 虚拟声卡录音端电平；输出不是虚拟声卡时为空。 */
  cableDb?: number;
  onToggleRun: () => void;
  onNavigate: (page: PageId) => void;
};

export function SetupGuide(props: Props) {
  const { open, step, onStep, onMinimize, onFinish } = props;
  const { locale } = useI18n();
  const [done, setDone] = useState<Done>({});
  // 换步的方向：往后翻从右边进，往前翻从左边进
  const [dir, setDir] = useState<1 | -1>(1);
  const index = GUIDE_STEPS.indexOf(step);
  // 反馈须知：true = 还没看过，先看它；null = 还没读到配置，先不画，免得步骤闪一下再换成须知
  const [notice, setNotice] = useState<boolean | null>(null);
  useEffect(() => {
    if (!open || notice !== null) return;
    void invoke<Record<string, unknown>>("config_get")
      .then((cfg) => setNotice(cfg.feedback_notice_done !== true))
      .catch(() => setNotice(false));
  }, [open, notice]);
  const ackNotice = () => {
    setNotice(false);
    void setConfig({ feedback_notice_done: true }).catch(() => {});
  };

  // 状态每两秒读一次：装声卡、下音色都是在别处完成的，回来时这里要已经知道
  useEffect(() => {
    if (!open) return;
    let alive = true;
    const read = () =>
      void invoke<{ voice?: boolean; cable?: boolean; convert?: boolean }>("onboarding_status")
        .then((s) => alive && setDone((d) => ({ ...d, cable: !!s.cable, voice: !!s.voice, try: !!s.convert })))
        .catch(() => {});
    read();
    const id = window.setInterval(read, 2000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [open]);

  const go = (to: number) => {
    const next = GUIDE_STEPS[Math.max(0, Math.min(GUIDE_STEPS.length - 1, to))];
    setDir(to > index ? 1 : -1);
    onStep(next);
  };
  const last = index === GUIDE_STEPS.length - 1;
  const labels = useMemo(
    () => GUIDE_STEPS.map((s) => t(`s.guide.${s}.title`)),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 随语言重算
    [locale],
  );

  return (
    <Modal open={open && notice !== null} z={60}>
      <div className="guide-panel w-full max-w-[600px] rounded-[var(--r)] bg-[var(--surface)] shadow-[0_22px_56px_-18px_rgba(20,26,33,.34)] p-7">
        {notice ? <FeedbackNotice onDone={ackNotice} /> : <>
        <div className="flex items-baseline gap-3">
          <h2 className="text-[22px] font-semibold m-0">{t("s.guide.title")}</h2>
          <span className="text-[12.5px] text-[var(--meta)]">{t("s.guide.count", { v0: index + 1, v1: GUIDE_STEPS.length })}</span>
          <button
            type="button"
            onClick={onMinimize}
            className="ml-auto border-0 bg-transparent p-0 text-[12.5px] text-[var(--meta)] hover:text-[var(--ink)] cursor-pointer"
          >
            {t("s.guide.later")}
          </button>
        </div>

        {/* 五段进度。完成的一段是实心，当前一段的底色随换步滑过去 */}
        <div className="relative mt-5 grid gap-1.5" style={{ gridTemplateColumns: `repeat(${GUIDE_STEPS.length}, minmax(0, 1fr))` }}>
          {GUIDE_STEPS.map((s, i) => (
            <button
              key={s}
              type="button"
              onClick={() => go(i)}
              className="group border-0 bg-transparent p-0 text-left cursor-pointer"
              aria-current={i === index ? "step" : undefined}
            >
              <span className="block h-1 rounded-full overflow-hidden bg-[color-mix(in_srgb,var(--ink)_8%,transparent)]">
                <span
                  className="block h-full rounded-full bg-[var(--accent)] origin-left transition-transform duration-420 ease-[var(--ease)]"
                  style={{ transform: `scaleX(${done[s] ? 1 : i === index ? 0.5 : i < index ? 1 : 0})`, opacity: done[s] || i <= index ? 1 : 0 }}
                />
              </span>
              <span className={`block mt-2 text-[11.5px] truncate transition-colors ${i === index ? "text-[var(--ink)] font-medium" : "text-[var(--meta)] group-hover:text-[var(--ink-muted)]"}`}>
                {labels[i]}
                {done[s] ? <span className="ml-1 text-[var(--accent-text)]">✓</span> : null}
              </span>
            </button>
          ))}
        </div>

        <div className="relative mt-6 min-h-[248px]">
          <div key={step} className="guide-step" style={{ "--dir": dir } as CSSProperties}>
            {step === "cable" ? <CableStep {...props} /> : null}
            {step === "voice" ? <VoiceStep done={!!done.voice} onNavigate={(p) => { onMinimize(); props.onNavigate(p); }} /> : null}
            {step === "devices" ? <DevicesStep {...props} /> : null}
            {step === "try" ? <TryStep {...props} /> : null}
            {step === "share" ? <ShareStep /> : null}
          </div>
        </div>

        <div className="mt-7 flex items-center gap-2">
          {index > 0 ? <Btn onClick={() => go(index - 1)}>{t("s.guide.prev")}</Btn> : null}
          <span className="flex-1" />
          {!last && !done[step] ? <Btn onClick={() => go(index + 1)}>{t("s.guide.skip")}</Btn> : null}
          {last ? (
            <Btn primary onClick={onFinish}>{t("s.guide.finish")}</Btn>
          ) : (
            <Btn primary={Boolean(done[step]) || step === "devices"} onClick={() => go(index + 1)}>{t("s.guide.next")}</Btn>
          )}
        </div>
        </>}
      </div>
    </Modal>
  );
}

/**
 * 引导最前面的反馈须知：出了问题去哪说、说之前准备什么。
 *
 * 引导的几步管不到用户遇到的各种问题，评论区也不是客服。所以第一次打开引导时先把
 * 反馈的去处和要点摆出来，点「我知道了」后不再出现。
 */
function FeedbackNotice({ onDone }: { onDone: () => void }) {
  const qq = qqGroupLink();
  const issues = issueLink();
  return (
    <div>
      <h2 className="text-[22px] font-semibold m-0">{t("s.guide.notice.title")}</h2>
      <div className="mt-5 flex gap-6 items-start max-[560px]:flex-col">
        <ol className="m-0 pl-5 flex-1 min-w-0 flex flex-col gap-3 text-[13px] text-[var(--ink)] leading-relaxed">
          <li>{t("s.guide.notice.where")}</li>
          <li>{t("s.guide.notice.diag")}</li>
          <li>{t("s.guide.notice.detail")}</li>
        </ol>
        {qq?.qr ? (
          <img src={qq.qr} alt={qq.title} draggable={false} className="flex-none w-[128px] h-auto rounded-[var(--rs)] select-none" />
        ) : null}
      </div>
      <div className="mt-7 flex items-center gap-2">
        <Btn onClick={() => void openExternal(issues.url)}>{issues.short}</Btn>
        <span className="flex-1" />
        <Btn primary onClick={onDone}>{t("s.guide.notice.ok")}</Btn>
      </div>
    </div>
  );
}

function Lead({ children }: { children: ReactNode }) {
  return <p className="text-[13px] text-[var(--help)] m-0 mb-5 leading-relaxed">{children}</p>;
}

function Title({ children }: { children: ReactNode }) {
  return <div className="text-[16px] font-semibold mb-2">{children}</div>;
}

/**
 * 第一步：虚拟声卡。「一键配置」缺声卡先装，装完等设备出现，再把输入、输出和
 * 监听设备一并选好。已有别的虚拟声卡时直接说明，不劝人再装一套。
 */
function CableStep({ status, onReloadDevices }: Props) {
  const { locale } = useI18n();
  const vb = useVbCable();
  const c = useConfig();
  const oneClick = useOneClickSetup({
    cfg: c.cfg,
    status,
    set: c.set,
    save: c.save,
    reload: async () => ((await onReloadDevices()) as Record<string, unknown> | null | undefined) ?? status,
  });
  const names = useMemo(() => [...deviceNames(status?.input_devices), ...deviceNames(status?.output_devices)], [status?.input_devices, status?.output_devices]);
  const routes = useMemo(buildRoutes, [locale]);
  const virtual = detectRoutes(names, routes).filter((r) => r.kind === "virtual");
  const note = oneClick.busy ? oneClick.cableMsg : oneClick.msg;
  const cableErr = !oneClick.busy && diagnosticOf(oneClick.cableMsg) ? oneClick.cableMsg : "";
  const [dismissedCableErr, setDismissedCableErr] = useState("");
  return (
    <div>
      <Title>{t("s.guide.cable.title")}</Title>
      <Lead>{t("s.guide.cable.body")}</Lead>
      {virtual.length ? (
        <div className="mb-4 text-[13px] text-[var(--ink)]">
          {t("s.guide.cable.found", { v0: formatLocalizedList(virtual.map((r) => r.label)) })}
        </div>
      ) : vb.installed ? (
        <div className="mb-4 text-[13px] text-[var(--ink)]">{t("s.guide.cable.installed")}</div>
      ) : null}
      <div className="flex items-center gap-3 flex-wrap">
        <Btn primary={!virtual.length} busy={oneClick.busy} onClick={() => void oneClick.run()}>
          {t("s.devAutoBtn")}
        </Btn>
        {!cableErr && note ? (
          <span className="text-[12.5px] text-[var(--help)]">{note}</span>
        ) : null}
      </div>
      <ErrorDialog
        open={Boolean(cableErr && cableErr !== dismissedCableErr)}
        onClose={() => setDismissedCableErr(cableErr)}
        text={cableErr}
        feature="provision"
      />
      {vb.installed && !virtual.length ? (
        <p className="text-[12.5px] text-[var(--meta)] m-0 mt-5 leading-relaxed">{t("s.guide.cable.restart")}</p>
      ) : null}
    </div>
  );
}

/** 第二步：音色。下载与导入在别的页面，去之前先把引导收起来。 */
function VoiceStep({ done, onNavigate }: { done: boolean; onNavigate: (p: PageId) => void }) {
  return (
    <div>
      <Title>{t("s.guide.voice.title")}</Title>
      <Lead>{t("s.guide.voice.body")}</Lead>
      {done ? <div className="mb-4 text-[13px] text-[var(--ink)]">{t("s.guide.voice.done")}</div> : null}
      <div className="flex items-center gap-2 flex-wrap">
        <Btn primary={!done} onClick={() => onNavigate("community")}>{t("s.guide.voice.community")}</Btn>
        <Btn onClick={() => onNavigate("models")}>{t("s.guide.voice.import")}</Btn>
        <Btn onClick={() => onNavigate("home")}>{t("s.guide.voice.dsp")}</Btn>
      </div>
    </div>
  );
}

function options(list: unknown): { id: string; label: string }[] {
  return deviceNames(list).map((n) => ({ id: n, label: n }));
}

/** 第三步：输入、输出与监听。设备列表要等引擎读出来；能自动配的一键配好。 */
function DevicesStep({ status, workerAlive, devicesBusy, onReloadDevices }: Props) {
  const c = useConfig();
  const oneClick = useOneClickSetup({
    cfg: c.cfg,
    status,
    set: c.set,
    save: c.save,
    reload: async () => ((await onReloadDevices()) as Record<string, unknown> | null | undefined) ?? status,
  });
  const inputs = options(status?.input_devices);
  const outputs = options(status?.output_devices);
  const ready = inputs.length > 0 || outputs.length > 0;
  const msg = oneClick.busy ? oneClick.cableMsg : oneClick.msg;
  return (
    <div>
      <Title>{t("s.guide.devices.title")}</Title>
      <Lead>{t("s.guide.devices.body")}</Lead>
      {ready ? (
        <div className="flex flex-col gap-4">
          <Field label={t("s.c15e33676a")} control={<Select full value={c.str("sg_input_device")} options={inputs} onChange={(v) => c.set("sg_input_device", v, true)} />} />
          <Field label={t("s.3aa83c304c")} control={<Select full value={c.str("sg_output_device")} options={outputs} onChange={(v) => c.set("sg_output_device", v, true)} />} />
          <Field
            label={t("s.dcf690b953")}
            inline
            control={<Switch label={t("s.dcf690b953")} checked={c.bool("monitor_self")} onChange={(v) => void setMonitor(c, status, v)} />}
          />
          {c.bool("monitor_self") ? (
            <Field label={t("s.550c08627b")} control={<Select full value={c.str("monitor_device")} options={outputs} onChange={(v) => c.set("monitor_device", v, true)} />} />
          ) : null}
          <div className="flex items-center gap-2 flex-wrap">
            <Btn busy={oneClick.busy} onClick={() => void oneClick.run()}>{t("s.devAutoBtn")}</Btn>
            {msg ? <span className="text-[12.5px] text-[var(--help)]">{msg}</span> : null}
          </div>
          <MicTest deviceReady={ready} />
        </div>
      ) : (
        <div className="flex items-center gap-3 flex-wrap text-[12.5px] text-[var(--help)]">
          <span>{devicesBusy ? t("s.abd52d0c37") : workerAlive ? t("s.1831f7eb53") : t("s.guide.devices.load")}</span>
          <Btn busy={devicesBusy} onClick={onReloadDevices}>{devicesBusy ? t("s.f950213ab7") : t("s.966b701690")}</Btn>
        </div>
      )}
    </div>
  );
}

/** 第四步：开一次变声，看电平、听监听。 */
function TryStep({ status, running, starting, micDb, cableDb, onToggleRun, onRestart }: Props) {
  const c = useConfig();
  const level = micDb === undefined ? 0 : Math.max(0, Math.min(1, (micDb + 60) / 60));
  const cableLevel = cableDb === undefined ? 0 : Math.max(0, Math.min(1, (cableDb + 60) / 60));
  const cable = useCableCheck(running, micDb ?? null, cableDb ?? null);
  // 输出走虚拟声卡时本人听不到变声，试听要靠监听。监听是冷参数，运行中切换就重启一次。
  const monitor = async (v: boolean) => {
    await setMonitor(c, status, v);
    if (running && onRestart) await onRestart();
  };
  return (
    <div>
      <Title>{t("s.guide.try.title")}</Title>
      <Lead>{t("s.guide.try.body")}</Lead>
      <div className="mb-5">
        <Field
          label={t("s.dcf690b953")}
          inline
          control={<Switch label={t("s.dcf690b953")} checked={c.bool("monitor_self")} disabled={starting} onChange={(v) => void monitor(v)} />}
        />
      </div>
      <div className="flex items-center gap-4">
        <Btn primary={!running} busy={starting} onClick={onToggleRun}>
          {running ? t("s.guide.try.stop") : t("s.guide.try.start")}
        </Btn>
        <div className="flex-1 min-w-0">
          <div className="text-[12.5px] text-[var(--meta)] mb-1.5">{running ? t("s.guide.try.running") : t("s.guide.try.level")}</div>
          <div className="h-1.5 rounded-full overflow-hidden bg-[color-mix(in_srgb,var(--ink)_8%,transparent)]">
            <div className="h-full rounded-full bg-[var(--accent)] origin-left transition-transform duration-200" style={{ transform: `scaleX(${running ? level : 0})` }} />
          </div>
          {cable !== "none" ? (
            <>
              <div className="text-[12.5px] text-[var(--meta)] mt-3 mb-1.5">{t("s.guide.try.cable")}</div>
              <div className="h-1.5 rounded-full overflow-hidden bg-[color-mix(in_srgb,var(--ink)_8%,transparent)]">
                <div className="h-full rounded-full bg-[var(--accent)] origin-left transition-transform duration-200" style={{ transform: `scaleX(${cableLevel})` }} />
              </div>
              {cable === "ok" || cable === "silent" ? (
                <div className={`text-[12.5px] mt-1.5 ${cable === "ok" ? "text-[var(--accent-text)]" : "text-[var(--danger-text)]"}`}>
                  {t(cable === "ok" ? "s.guide.try.cableOk" : "s.guide.try.cableSilent")}
                </div>
              ) : null}
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}

/** 第五步：在对方的软件里把麦克风改成 CABLE Output。 */
function ShareStep() {
  const rows: [string, string][] = [
    [t("s.guide.share.qqName"), t("s.guide.share.qq")],
    ["Discord", t("s.guide.share.discord")],
    ["OBS", t("s.guide.share.obs")],
    [t("s.guide.share.gameName"), t("s.guide.share.game")],
  ];
  return (
    <div>
      <Title>{t("s.guide.share.title")}</Title>
      <Lead>{t("s.guide.share.body")}</Lead>
      <div className="flex flex-col gap-2.5">
        {rows.map(([name, path]) => (
          <div key={name} className="flex items-baseline gap-4 text-[13px]">
            <span className="w-[92px] flex-none text-[var(--ink)]">{name}</span>
            <span className="text-[var(--ink-muted)]">{path}</span>
          </div>
        ))}
      </div>
      <p className="text-[12.5px] text-[var(--meta)] m-0 mt-5 leading-relaxed">{t("s.guide.share.check")}</p>
      <div className="mt-4">
        <Btn onClick={() => void invoke("open_sound_settings").catch(() => undefined)}>{t("s.lcOpenSound")}</Btn>
      </div>
    </div>
  );
}

/** 开监听时，监听设备为空或选了虚拟声卡就补成耳机或音箱。 */
async function setMonitor(c: ReturnType<typeof useConfig>, status: Record<string, unknown> | undefined, v: boolean): Promise<void> {
  const dev = v ? pickMonitorDevice(c.cfg, status) : undefined;
  if (dev) void c.set("monitor_device", dev);
  await c.set("monitor_self", v, true);
}

/**
 * 反馈须知的独立入口。
 *
 * 跳过运行时补全的人不进完整引导（五步大半做不了），但「出了问题去哪说」这
 * 一页对谁都成立，所以单独弹一次。装完运行时走
 * SetupGuide，那里面自带同一页，已看过的这里直接交还，不闪空弹窗。
 */
export function FeedbackNoticeGate({ open, onDone }: { open: boolean; onDone: () => void }) {
  const [show, setShow] = useState(false);
  const onDoneRef = useRef(onDone);
  onDoneRef.current = onDone;
  useEffect(() => {
    if (!open) {
      setShow(false);
      return;
    }
    let alive = true;
    void invoke<Record<string, unknown>>("config_get")
      .then((cfg) => {
        if (!alive) return;
        if (cfg.feedback_notice_done === true) onDoneRef.current();
        else setShow(true);
      })
      .catch(() => {
        if (alive) onDoneRef.current();
      });
    return () => {
      alive = false;
    };
  }, [open]);
  const ack = () => {
    void setConfig({ feedback_notice_done: true }).catch(() => {});
    onDone();
  };
  return (
    <Modal open={open && show} z={60}>
      <div className="guide-panel w-full max-w-[600px] rounded-[var(--r)] bg-[var(--surface)] shadow-[0_22px_56px_-18px_rgba(20,26,33,.34)] p-7">
        <FeedbackNotice onDone={ack} />
      </div>
    </Modal>
  );
}

/** 收起后留在右下角的小按钮：点它回到引导的那一步。 */
export function GuidePill({ step, onOpen, onClose }: { step: GuideStep; onOpen: () => void; onClose: () => void }) {
  return (
    // design-allow: 引导入口必须低于本文件层级为六十的引导弹窗，保留原有先后关系。
    <div className="guide-pill fixed right-5 bottom-[92px] z-[40] flex items-center rounded-full bg-[var(--surface)] shadow-[0_8px_24px_-10px_rgba(20,26,33,.35),inset_0_0_0_1px_var(--hairline)]">
      <button type="button" onClick={onOpen} className="h-10 pl-4 pr-2 border-0 bg-transparent cursor-pointer text-[13px] text-[var(--ink)]">
        {t("s.guide.resume")}
        <span className="ml-2 text-[12.5px] text-[var(--meta)]">{t("s.guide.count", { v0: GUIDE_STEPS.indexOf(step) + 1, v1: GUIDE_STEPS.length })}</span>
      </button>
      <button type="button" onClick={onClose} aria-label={t("s.guide.close")} title={t("s.guide.close")} className="h-10 w-9 grid place-items-center border-0 bg-transparent cursor-pointer text-[var(--meta)] hover:text-[var(--ink)] rounded-full">
        ×
      </button>
    </div>
  );
}
