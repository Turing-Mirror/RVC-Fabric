import { diagnosticOf, errorWithTitle } from "../lib/diagnostics";
import { ErrorDialog, useErrorNoticeEffect } from "../components/ErrorNote";
import { createContext, useContext, useEffect, useMemo, useRef, useState, memo, type ComponentProps, type ReactNode } from "react";
import { Filters, SearchBox, Switch, TextInput, usePageLeave } from "trm-ui";
import { invoke, invokeFor } from "../lib/invoke";
import { listen } from "../lib/listen";
import { CatalogTransition } from "../components/CatalogTransition";
import { Block, Btn, Group, ListItem, PageHead, PagePad, Warn } from "../components/ui";
import { openExternal } from "../lib/external";
import { CREDITS } from "../lib/credits";
import { Field, Select, Slider, Toggle } from "../components/controls";
import { MicTest } from "../components/MicTest";
import { VoiceIso } from "../components/VoiceIso";
import { AudioRecoverySettings } from "../components/AudioRecovery";
import { AudioHotkeyEditor } from "../components/AudioHotkeyEditor";
import { useConfig } from "../hooks/useConfig";
import { tips } from "../lib/config";
import { pickMonitorDevice } from "../lib/deviceSetup";
import { useOneClickSetup } from "../lib/oneClickSetup";
import { HOTKEYS, comboFromEvent } from "../lib/hotkeys";
import { setHot, type EngineStatus } from "../lib/engine";
import { backendLabel, normalizeAccel } from "../lib/backend";
import { t, LOCALES, useI18n, type LocaleCode } from "../i18n";

const TAB_KEYS = [
  "device",
  "voice",
  "perf",
  "fx",
  "appearance",
  "general",
  "hotkeys",
  "update",
  "credits",
] as const;

export type SettingsTab = (typeof TAB_KEYS)[number];
type TabKey = SettingsTab;

type Props = {
  status?: EngineStatus;
  onReloadDevices?: () => Promise<unknown> | void;
  /** True while the worker is re-enumerating. */
  devicesBusy?: boolean;
  /** False until the worker finishes its cold start, which is when device
   *  names first exist. Drives the empty-state line below. */
  workerAlive?: boolean;
  onCheckUpdate?: () => void;
  updateLine?: string;
  updateBusy?: boolean;
  /** 跳到说明页。设备这一套（虚拟声卡连接方式）的解释全在那边，
   *  这里只放一个入口，不把同一段话再抄一遍。 */
  onOpenHelp?: (section?: string) => void;
  /** 跳到「其他」页的仓库与社媒。说明页解决不了的，只能找人。 */
  onOpenCommunity?: () => void;
  /** 跨主页面导航保留当前设置子页；不传则保持组件自身的默认状态。 */
  selectedTab?: SettingsTab;
  onTabChange?: (tab: SettingsTab) => void;
  /** 变声此刻是否在跑。在跑时，改了冷参数的提示条直接给「重启变声」。 */
  running?: boolean;
  /** 停下再开启变声，让刚改的设备与性能设置生效。 */
  onRestart?: () => Promise<void>;
};

/** Device names the worker reported; empty until the worker has been up once. */
function deviceOptions(list: unknown): { id: string; label: string }[] {
  if (!Array.isArray(list)) return [];
  return list
    .map((d) =>
      typeof d === "string" ? d : String((d as { name?: string })?.name ?? ""),
    )
    .filter(Boolean)
    .map((n) => ({ id: n, label: n }));
}

const CARD =
  "bg-[var(--group)] rounded-[var(--r)] px-5 py-[22px] flex flex-col gap-6";

/** 设置页搜索词（已转小写）。空串表示没在搜索。 */
const SettingsQuery = createContext("");

/** 搜索时，只在给出的文字里有搜索词才显示。 */
function Searchable({ text, children }: { text: (string | undefined)[]; children: ReactNode }) {
  const needle = useContext(SettingsQuery);
  if (needle && !text.some((value) => value?.toLowerCase().includes(needle))) return null;
  return <div data-setting className="flex flex-col gap-6">{children}</div>;
}

/** 一个设置项。搜索时只留标题或说明里有搜索词的项。 */
function Setting(props: ComponentProps<typeof Field>) {
  return <Searchable text={[props.label, props.tip, props.desc]}><Field {...props} /></Searchable>;
}

/** 开关类设置项：标题在左，开关在右，说明放进问号。 */
function SwitchSetting({ label, tip, checked, onChange, disabled }: {
  label: string;
  tip?: string;
  checked: boolean;
  onChange: (value: boolean) => void;
  disabled?: boolean;
}) {
  return <Setting label={label} tip={tip} inline
    control={<Switch checked={checked} onChange={onChange} label={label} disabled={disabled} />} />;
}

/** 设置项以外的内容（按钮行、测试、提示）。搜索时不显示。 */
function Extra({ children }: { children: ReactNode }) {
  return useContext(SettingsQuery) ? null : <>{children}</>;
}

/** 一个设置卡片。搜索时若卡内无命中项则隐藏，避免多卡分类出现空卡片。 */
function SettingCard({ className = "", children }: { className?: string; children: ReactNode }) {
  const needle = useContext(SettingsQuery);
  return (
    <div className={`${CARD} ${needle ? "hidden has-[[data-setting]]:flex" : ""} ${className}`}>
      {children}
    </div>
  );
}

/** 一个分类。搜索词命中分类名时整类显示；否则只在有命中的项时显示。 */
function Section({ label, needle, children }: { label: string; needle: string; children: ReactNode }) {
  const own = needle && !label.toLowerCase().includes(needle) ? needle : "";
  return (
    <SettingsQuery.Provider value={own}>
      <div className={own ? "hidden has-[[data-setting]]:block" : undefined}>{children}</div>
    </SettingsQuery.Provider>
  );
}

/** 致谢：每组一块，名称旁给打开主页的按钮。 */
function Credits() {
  return (
    <>
      {CREDITS.map((group) => (
        <Searchable key={group.titleKey} text={[t(group.titleKey), ...group.items.map((item) => item.name)]}>
          <Block title={t(group.titleKey)} className="!mt-6">
            <Group>
              {group.items.map((item) => (
                <ListItem
                  key={item.name}
                  title={item.name}
                  right={<Btn onClick={() => void openExternal(item.url)}>{t("s.65fc81e161")}</Btn>}
                />
              ))}
            </Group>
          </Block>
        </Searchable>
      ))}
    </>
  );
}

/** 五段 EQ 的中心频率，必须和 `tools/dsp_fx.EQ_LABELS` 一致（引擎按下标取值）。 */
const EQ_BANDS = ["60Hz", "250Hz", "1kHz", "4kHz", "8kHz"] as const;

/** 与 `tools/dsp_fx.EQ_PRESETS` / `EQ_PRESET_LABELS` 一一对应。标签必须在调用时 t()，不可模块级冻结。 */
function eqPresets(): { id: string; label: string; gains: number[] }[] {
  return [
    { id: "flat", label: t("s.64ca1ffc2e"), gains: [0, 0, 0, 0, 0] },
    { id: "vocal_front", label: t("s.0df76209a8"), gains: [-2, 1, 3, 2.5, 1] },
    { id: "warm", label: t("s.80d341c40a"), gains: [2, 1.5, 0, -1, -2] },
    { id: "bright", label: t("s.7b470c4e5f"), gains: [-1.5, 0, 1, 3, 2.5] },
    { id: "de_nasal", label: t("s.89dd7d9dec"), gains: [0, -3.5, -1, 1.5, 0.5] },
    { id: "thick", label: t("s.c8e3bafbb7"), gains: [3, 1.5, 0, -0.5, -1.5] },
  ];
}

/** 存进配置的是长度 5 的数组；缺项补 0，别让下标越界变成 NaN 推给引擎。 */
function readGains(v: unknown): number[] {
  const arr = Array.isArray(v) ? v : [];
  return Array.from({ length: 5 }, (_, i) => {
    const n = Number(arr[i]);
    return Number.isFinite(n) ? n : 0;
  });
}

/**
 * 调后端，没有后端就当没这回事。
 *
 * 浏览器预览里 `window.__TAURI_INTERNALS__` 不存在，`invoke` 是**同步抛**的，
 * 不是返回一个失败的 promise —— 挂在后面的 `.catch()` 根本轮不到执行，异常
 * 一路冒到 ErrorBoundary，整个设置页变成一行红字。
 */
function safeInvoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T | null> {
  try {
    return invoke<T>(cmd, args).catch(() => null);
  } catch {
    return Promise.resolve(null);
  }
}

function SettingsPageImpl({
  status,
  onReloadDevices,
  devicesBusy = false,
  workerAlive = false,
  onCheckUpdate,
  updateLine,
  updateBusy = false,
  onOpenHelp,
  onOpenCommunity,
  selectedTab,
  onTabChange,
  running = false,
  onRestart,
}: Props = {}) {
  const { t, locale, setLocale } = useI18n();
  // Must re-resolve on locale change — module-level t() freezes zh-CN at import.
  const TIPS = useMemo(() => tips(t), [t]);
  const [restarting, setRestarting] = useState(false);
  // E-03 实际后端与所选后端的对照：选了没生效（引擎没重启）时要看得见。
  const backendLine = (() => {
    const b = String(status?.compute_backend || "");
    if (!b) return "";
    const dev = String(status?.compute_device || "");
    const label = backendLabel(b);
    return dev && dev !== label ? t("s.labelWithDetail", { v0: label, v1: dev }) : label;
  })();
  const tabLabels = useMemo(
    () =>
      Object.fromEntries(
        TAB_KEYS.map((k) => [k, t(`settings.tabs.${k}`)]),
      ) as Record<TabKey, string>,
    [t],
  );
  const [localTab, setLocalTab] = useState<TabKey>("device");
  const [query, setQuery] = useState("");
  const needle = query.trim().toLowerCase();
  // 搜索时各分类一起列出命中的项；没在搜索时只显示当前分类。
  const shown = (k: TabKey) => Boolean(needle) || tab === k;
  const tab = selectedTab ?? localTab;
  const setTab = (next: TabKey) => {
    setLocalTab(next);
    onTabChange?.(next);
  };
  const c = useConfig();
  useErrorNoticeEffect(c.error, { key: "settings-config", feature: "settings" });
  useErrorNoticeEffect(diagnosticOf(updateLine) ? updateLine : "", { key: "settings-update", feature: "update" });
  const [dismissedCableErr, setDismissedCableErr] = useState("");
  // 开机自启：状态以注册表为准（autostart_get），不进 app_config。
  const [autoStart, setAutoStart] = useState(false);
  const [autoStartBusy, setAutoStartBusy] = useState(false);
  useEffect(() => {
    let alive = true;
    void safeInvoke<{ enabled: boolean }>("autostart_get").then((s) => {
      if (alive && s) setAutoStart(s.enabled);
    });
    return () => {
      alive = false;
    };
  }, []);
  // 「在线更新」里那行当前版本。和「其他」页读的是同一个命令，也就是同一个
  // APP_VERSION —— 两处显示不一致的话，一定是有人又手写了版本号。
  const [appVersion, setAppVersion] = useState("");
  useEffect(() => {
    let alive = true;
    void safeInvoke<string>("shell_version").then(
      (v) => alive && setAppVersion(v || ""),
    );
    return () => {
      alive = false;
    };
  }, []);

  // 旧九项由后端校验碰撞、注册后才算保存；被系统或其他软件占用时后端恢复原组合。
  const persistHotkey = async (key: string, v: unknown) => {
    await invokeFor("settings", "legacy_hotkey_set", { patch: { [key]: v } });
  };

  /**
   * 录组合键的这段时间里，把已经注册的全局快捷键**整个摘掉**。
   *
   * 全局快捷键是系统级的：录制框拿到的只是 webview 里的 keydown，拦不住系统
   * 那一层。于是用户为了确认现在是哪个组合而按一下 Ctrl+F2，变声就真的被打开
   * 了 —— 他只是想改个键，结果软件开始出声。松开录制就按当前配置装回去。
   */
  const setRecordingHotkey = async (active: boolean): Promise<boolean> => {
    try {
      const result = await invoke<{ registered: string[] }>("hotkeys_apply", {
        enabled: active ? false : c.bool("hotkeys_enabled"),
      });
      return !active || (Array.isArray(result.registered) && result.registered.length === 0);
    } catch {
      return false;
    }
  };

  const fxOn = c.bool("fx_enabled");
  const eqGains = readGains(c.cfg["fx_eq_gains"]);
  // 拖一根推子只改那一段，其余原样送回去 —— 引擎收的是整条数组。
  const setBand = (i: number, v: number) => {
    const next = eqGains.slice();
    next[i] = v;
    c.set("fx_eq_gains", next);
    // 手动改过就不再是任何预设了。留着旧预设名，下次开设置页会以为还是那个音色。
    if (c.str("fx_eq_preset", "flat") !== "custom") {
      c.set("fx_eq_preset", "custom");
    }
  };
  const applyPreset = (id: string) => {
    const p = eqPresets().find((x) => x.id === id);
    if (!p) return;
    c.set("fx_eq_preset", id, true);
    c.set("fx_eq_gains", p.gains.slice(), true);
  };

  const raw = status as unknown as Record<string, unknown> | undefined;
  const inputs = deviceOptions(raw?.input_devices);
  const outputs = deviceOptions(raw?.output_devices);
  const hostapis = deviceOptions(raw?.hostapis);
  // Device names come from the worker, and the worker needs 20-40s to boot
  // torch on a cold start. Until then every dropdown here is an empty box with
  // no explanation, which reads as broken rather than as "not yet".
  const devicesReady = inputs.length > 0 || outputs.length > 0;
  const deviceHint = devicesBusy
    ? t("s.abd52d0c37")
    : devicesReady
      ? ""
      : workerAlive
        ? t("s.1831f7eb53")
        : t("s.95af7bd399");

  /**
   * 一键配置：缺虚拟声卡先装，再选好输入、输出与监听设备。
   *
   * 只补缺失或已失效的项，用户选好的不动。写配置走 c.set，sg_* 是冷参数，
   * 页面顶部的「重启后生效」提示条会亮起来。
   */
  const oneClick = useOneClickSetup({
    cfg: c.cfg,
    status: raw,
    set: c.set,
    save: c.save,
    reload: async () => ((await onReloadDevices?.()) as Record<string, unknown> | null | undefined) ?? raw,
  });
  const [autoDevShown, setAutoDevShown] = useState(false);
  usePageLeave(() => setAutoDevShown(false));
  const autoDevMsg = autoDevShown ? oneClick.msg : "";
  const runAutoSetup = async () => {
    setAutoDevShown(true);
    await oneClick.run();
  };
  /** 开监听时，监听设备为空或选了虚拟声卡就补成耳机或音箱。 */
  const setMonitor = (v: boolean) => {
    const dev = v ? pickMonitorDevice(c.cfg, raw) : undefined;
    if (dev) void c.set("monitor_device", dev);
    void c.set("monitor_self", v, true);
  };

  return (
    <PagePad width="read">
      <PageHead
        title={t("nav.settings")}
        actions={
          <>
            <SearchBox
              fit
              value={query}
              onChange={setQuery}
              placeholder={t("settings.search")}
              ariaLabel={t("settings.search")}
              className="w-[240px]"
            />
            {onOpenCommunity ? (
              <Btn onClick={() => onOpenCommunity()}>{t("s.contactCommunity")}</Btn>
            ) : null}
          </>
        }
      />
      <div className="mt-3">
        <Filters
          value={(needle ? "" : tab) as TabKey}
          options={TAB_KEYS.map((k) => ({ id: k, label: tabLabels[k] }))}
          onChange={(next) => {
            setQuery("");
            setTab(next);
          }}
        />
      </div>
        {c.restartKeys.length ? (
          <Warn
            className="mt-4"
            action={
              running && onRestart ? (
                <span className="flex gap-2">
                  <Btn onClick={c.clearRestartNotice}>{t("s.restartLater")}</Btn>
                  <Btn primary busy={restarting} onClick={() => {
                    setRestarting(true);
                    void onRestart().finally(() => {
                      setRestarting(false);
                      c.clearRestartNotice();
                    });
                  }}>{t("s.restartNow")}</Btn>
                </span>
              ) : (
                <Btn onClick={c.clearRestartNotice}>{t("s.cb63c62e50")}</Btn>
              )
            }
          >
            {t(running ? "s.restartRunning" : "s.63bb17a9d2")}
          </Warn>
        ) : null}

        {!c.loaded ? (
          <p className="text-[12.5px] text-[var(--meta)] mt-6">{t("s.49fd445d8b")}</p>
        ) : null}

        {/* 分类按标签顺序左右切换，表单更新保留当前内容。 */}
        <CatalogTransition scope={needle ? "search" : tab} order={needle ? undefined : TAB_KEYS}>
        <>
        <div className="settings-results">
        {c.loaded && shown("device") ? (
          <Section label={tabLabels.device} needle={needle}>
          <Block
            title={t("s.9bef06a1f5")}
            titleTip={t("s.d4b9d6c80f")}
            className="!mt-6"
            action={
              onOpenHelp ? (
                <Btn onClick={() => onOpenHelp("wiring")}>{t("s.004a3a2b67")}</Btn>
              ) : undefined
            }
          >
            <Searchable text={[t("neptune.deviceCompatibility"), t("neptune.compatibilityHint"), t("neptune.ignoreEnabled"), t("neptune.ignoredHint")]}>
              <AudioRecoverySettings config={c.cfg} />
            </Searchable>
            <SettingCard>
              <Setting
                label={t("s.47a991d18c")}
                tip={TIPS.sg_hostapi}
                control={
                  <Select
                    full
                    value={c.str("sg_hostapi")}
                    options={hostapis}
                    onChange={(v) => c.set("sg_hostapi", v, true)}
                  />
                }
                note={t("s.b663153cef", { v0: inputs.length, v1: outputs.length })}
              />
              <Setting
                label={t("s.c15e33676a")}
                tip={TIPS.sg_input_device}
                control={
                  <Select
                    full
                    value={c.str("sg_input_device")}
                    options={inputs}
                    onChange={(v) => c.set("sg_input_device", v, true)}
                  />
                }
              />
              <Setting
                label={t("s.02942ba343")}
                tip={TIPS.in_gain_db}
                control={
                  <Slider
                    value={c.num("in_gain_db")}
                    min={-12}
                    max={24}
                    step={0.5}
                    onChange={(v) => c.set("in_gain_db", v)}
                    format={(v) => `${v.toFixed(2)} dB`}
                  />
                }
              />
              <Setting
                label={t("s.3aa83c304c")}
                tip={TIPS.sg_output_device}
                control={
                  <Select
                    full
                    value={c.str("sg_output_device")}
                    options={outputs}
                    onChange={(v) => c.set("sg_output_device", v, true)}
                  />
                }
              />
              <SwitchSetting
                label={t("s.dcf690b953")}
                tip={TIPS.monitor_self}
                checked={c.bool("monitor_self")}
                onChange={setMonitor}
              />
              <Setting
                label={t("s.550c08627b")}
                tip={TIPS.monitor_device}
                control={
                  <Select
                    full
                    value={c.str("monitor_device")}
                    options={outputs}
                    onChange={(v) => c.set("monitor_device", v, true)}
                  />
                }
              />
              <SwitchSetting
                label={t("s.1747a288fd")}
                tip={TIPS.sg_wasapi_exclusive}
                checked={c.bool("sg_wasapi_exclusive")}
                onChange={(v) => c.set("sg_wasapi_exclusive", v, true)}
              />
              <Setting
                label={t("s.ab4dae189d")}
                tip={TIPS.sr_type}
                inline
                control={
                  <Select
                    width={140}
                    value={c.str("sr_type", "sr_device")}
                    options={[
                      { id: "sr_device", label: t("s.71ea75cd1f") },
                      { id: "sr_model", label: t("s.ca872f619e") },
                    ]}
                    onChange={(v) => c.set("sr_type", v, true)}
                  />
                }
              />
              <Extra>
                <div className="flex items-center justify-end gap-2.5 flex-wrap">
                  <Btn
                    disabled={devicesBusy}
                    busy={oneClick.busy}
                    onClick={() => void runAutoSetup()}
                  >
                    {t("s.devAutoBtn")}
                  </Btn>
                  <Btn onClick={onReloadDevices} busy={devicesBusy}>
                    {devicesBusy ? t("s.f950213ab7") : t("s.966b701690")}
                  </Btn>
                </div>
              </Extra>
              {deviceHint ? (
                <Extra><div className="text-[12.5px] text-[var(--help)]">{deviceHint}</div></Extra>
              ) : null}
              <Extra>
                {autoDevShown && oneClick.busy && oneClick.cableMsg ? (
                  <div className="text-[12.5px] text-[var(--help)]">{oneClick.cableMsg}</div>
                ) : autoDevMsg ? (
                  <div className="text-[12.5px] text-[var(--help)]">{autoDevMsg}</div>
                ) : null}
              </Extra>
              <ErrorDialog
                open={Boolean(autoDevShown && !oneClick.busy && diagnosticOf(oneClick.cableMsg) && oneClick.cableMsg !== dismissedCableErr)}
                onClose={() => setDismissedCableErr(oneClick.cableMsg)}
                text={oneClick.cableMsg}
                feature="provision"
              />
              <Extra><MicTest deviceReady={devicesReady} /></Extra>
            </SettingCard>
          </Block>
          </Section>
        ) : null}

        {c.loaded && shown("voice") ? (
          <Section label={tabLabels.voice} needle={needle}>
          <Block title={t("s.ae7cbbecbc")} note={t("s.d48a0bf3c8")} className="!mt-6">
            <SettingCard>
              <Setting
                label={t("s.bda11a3c2d")}
                tip={TIPS.pitch}
                control={
                  <Slider
                    value={c.num("pitch")}
                    min={-24}
                    max={24}
                    step={1}
                    defaultValue={0}
                    onChange={(v) => c.set("pitch", v)}
                    format={(v) => (v > 0 ? `+${v}` : `${v}`)}
                  />
                }
              />
              <Setting
                label={t("s.7c4a58ca1b")}
                tip={TIPS.formant}
                control={
                  <Slider
                    value={c.num("formant")}
                    min={-2}
                    max={2}
                    step={0.05}
                    defaultValue={0}
                    onChange={(v) => c.set("formant", v)}
                    format={(v) => v.toFixed(2)}
                  />
                }
              />
              <Setting
                label={t("s.389bc211b2")}
                tip={TIPS.index_rate}
                control={
                  <Slider
                    value={c.num("index_rate", 0.75)}
                    min={0}
                    max={1}
                    step={0.01}
                    defaultValue={0.75}
                    onChange={(v) => c.set("index_rate", v)}
                    format={(v) => v.toFixed(2)}
                  />
                }
              />
              <Setting
                label={t("s.02791c87b8")}
                tip={TIPS.rms_mix_rate}
                control={
                  <Slider
                    value={c.num("rms_mix_rate", 0.25)}
                    min={0}
                    max={1}
                    step={0.01}
                    defaultValue={0.25}
                    onChange={(v) => c.set("rms_mix_rate", v)}
                    format={(v) => v.toFixed(2)}
                  />
                }
              />
              <Setting
                label={t("s.75e7326c34")}
                tip={TIPS.threhold}
                control={
                  <Slider
                    value={c.num("threhold", -60)}
                    min={-60}
                    max={0}
                    step={1}
                    onChange={(v) => c.set("threhold", v)}
                    format={(v) => `${v} dB`}
                  />
                }
              />
              <Setting
                label={t("s.outGainLabel")}
                tip={TIPS.out_gain_db}
                control={
                  <Slider
                    value={c.num("out_gain_db")}
                    min={-12}
                    max={24}
                    step={0.5}
                    onChange={(v) => c.set("out_gain_db", v)}
                    format={(v) => `${v.toFixed(2)} dB`}
                  />
                }
              />
              <Setting
                label={t("s.3579ac474b")}
                tip={TIPS.f0method}
                inline
                control={
                  <Select
                    width={150}
                    value={c.str("f0method", "rmvpe")}
                    options={[
                      { id: "rmvpe", label: "rmvpe" },
                      { id: "harvest", label: "harvest" },
                      { id: "pm", label: "pm" },
                      { id: "fcpe", label: "fcpe" },
                      { id: "crepe", label: "crepe" },
                    ]}
                    onChange={(v) => c.set("f0method", v, true)}
                  />
                }
              />
              <SwitchSetting
                label={t("settings.f0Repair")}
                tip={t("settings.f0RepairTip")}
                checked={c.cfg.f0_repair === true}
                onChange={(v) => {
                  // 落盘之后立刻推给引擎：这是热键，变声进行中也要当场生效，
                  // 否则用户没法对比开与关的差别。
                  c.set("f0_repair", v, true);
                  void setHot({ f0_repair: v }).catch(() => {});
                }}
              />
            </SettingCard>
          </Block>
          </Section>
        ) : null}

        {c.loaded && shown("perf") ? (
          <Section label={tabLabels.perf} needle={needle}>
          <Block title={t("s.eb1f3e5ef6")} note={t("s.9ad8c4b79c")} className="!mt-6">
            <SettingCard>
              {/* 界面选的和引擎实际跑的要能对上（E-03）：选了 CPU 而底下
                  还显示核显，就是后端没遵守选择。 */}
              <Setting
                label={t("s.accelBackend")}
                tip={t("s.accelBackendTip")}
                desc={backendLine ? t("s.accelBackendNow", { v0: backendLine }) : undefined}
                inline
                control={
                  <Select
                    width={180}
                    value={normalizeAccel(c.str("accel_backend"))}
                    options={[
                      { id: "auto", label: t("s.accelAuto") },
                      { id: "cuda", label: t("s.accelCuda") },
                      { id: "dml", label: t("s.accelDml") },
                      { id: "cpu", label: t("s.accelCpu") },
                    ]}
                    onChange={(v) => c.set("accel_backend", v)}
                  />
                }
              />
              <Setting
                label={t("s.2f2caa6a62")}
                tip={TIPS.block_time}
                control={
                  <Slider
                    value={c.num("block_time", 0.25)}
                    min={0.02}
                    max={1.5}
                    step={0.01}
                    defaultValue={0.25}
                    onChange={(v) => c.set("block_time", v)}
                    format={(v) => `${v.toFixed(2)} s`}
                  />
                }
              />
              <Setting
                label={t("s.98454ca754")}
                tip={TIPS.crossfade_length}
                control={
                  <Slider
                    value={c.num("crossfade_length", 0.08)}
                    min={0.01}
                    max={0.5}
                    step={0.01}
                    defaultValue={0.08}
                    onChange={(v) => c.set("crossfade_length", v)}
                    format={(v) => `${v.toFixed(2)} s`}
                  />
                }
              />
              <Setting
                label={t("s.5ecc71c141")}
                tip={TIPS.extra_time}
                control={
                  <Slider
                    value={c.num("extra_time", 2.5)}
                    min={0.05}
                    max={5}
                    step={0.01}
                    defaultValue={2.5}
                    onChange={(v) => c.set("extra_time", v)}
                    format={(v) => `${v.toFixed(1)} s`}
                  />
                }
              />
              <Setting
                label={t("s.1e48570a18")}
                tip={TIPS.n_cpu}
                control={
                  <Slider
                    value={c.num("n_cpu", 4)}
                    min={1}
                    max={16}
                    step={1}
                    defaultValue={4}
                    onChange={(v) => c.set("n_cpu", v)}
                  />
                }
              />
              <SwitchSetting
                label={t("s.5b833d9334")}
                tip={TIPS.cuda_graph}
                checked={c.bool("cuda_graph")}
                onChange={(v) => c.set("cuda_graph", v)}
              />
            </SettingCard>
          </Block>
          </Section>
        ) : null}

        {c.loaded && shown("fx") ? (
          <Section label={tabLabels.fx} needle={needle}>
          <Block title={t("s.d66ab479e1")} note={t("s.eb434c8c24")} className="!mt-6">
            <SettingCard>
              <SwitchSetting
                label={t("s.18b35795d9")}
                tip={TIPS.I_noise_reduce}
                checked={c.bool("I_noise_reduce")}
                onChange={(v) => c.set("I_noise_reduce", v, true)}
              />
              <Searchable text={[t("voiceIso.label"), TIPS.voice_iso]}>
                <VoiceIso
                  tip={TIPS.voice_iso}
                  checked={c.bool("voice_iso")}
                  onChange={(v) => c.set("voice_iso", v, true)}
                />
              </Searchable>
              <SwitchSetting
                label={t("s.b5b981b099")}
                tip={TIPS.O_noise_reduce}
                checked={c.bool("O_noise_reduce")}
                onChange={(v) => c.set("O_noise_reduce", v, true)}
              />
              <SwitchSetting
                label={t("s.9e03f8df04")}
                tip={TIPS.use_pv}
                checked={c.bool("use_pv")}
                onChange={(v) => c.set("use_pv", v, true)}
              />
            </SettingCard>

            {/* 变声后的 DSP 链。引擎侧一直有，迁到 Tauri 时壳层漏掉了整节。 */}
            <SettingCard className="mt-4">
              <SwitchSetting
                label={t("s.19e933ad2a")}
                tip={TIPS.fx_enabled}
                checked={c.bool("fx_enabled")}
                onChange={(v) => c.set("fx_enabled", v, true)}
              />
              {fxOn ? (
                <>
                  <SwitchSetting
                    label={t("s.c193661369")}
                    tip={TIPS.fx_eq_enabled}
                    checked={c.bool("fx_eq_enabled")}
                    onChange={(v) => c.set("fx_eq_enabled", v, true)}
                  />
                  <Setting
                    label={t("s.65d7aca5f1")}
                    tip={TIPS.fx_eq_preset}
                    inline
                    control={
                      <Select
                        width={160}
                        value={c.str("fx_eq_preset", "flat")}
                        options={[
                          ...eqPresets().map((p) => ({
                            id: p.id,
                            label: p.label,
                          })),
                          // 只用来显示「推子被手动动过了」。选它不做任何事，
                          // applyPreset 找不到就直接返回。引擎那边 gains 优先于
                          // preset，所以 custom 传下去也不会被当成 flat 复位。
                          ...(c.str("fx_eq_preset", "flat") === "custom"
                            ? [{ id: "custom", label: t("s.c493338e8c") }]
                            : []),
                        ]}
                        onChange={applyPreset}
                      />
                    }
                  />
                  {EQ_BANDS.map((band, i) => (
                    <Setting
                      key={band}
                      label={band}
                      control={
                        <Slider
                          value={eqGains[i]}
                          min={-12}
                          max={12}
                          step={0.5}
                          onChange={(v) => setBand(i, v)}
                          format={(v) =>
                            `${v > 0 ? "+" : ""}${v.toFixed(1)} dB`
                          }
                        />
                      }
                    />
                  ))}
                  <SwitchSetting
                    label={t("s.038c681d8c")}
                    tip={TIPS.fx_gate_enabled}
                    checked={c.bool("fx_gate_enabled")}
                    onChange={(v) => c.set("fx_gate_enabled", v, true)}
                  />
                  <Setting
                    label={t("s.55adfb8c3f")}
                    tip={TIPS.fx_gate_threshold_db}
                    control={
                      <Slider
                        value={c.num("fx_gate_threshold_db", -50)}
                        min={-80}
                        max={-20}
                        step={1}
                        onChange={(v) => c.set("fx_gate_threshold_db", v)}
                        format={(v) => `${v} dB`}
                      />
                    }
                  />
                  <SwitchSetting
                    label={t("s.690ac0b101")}
                    tip={TIPS.fx_comp_enabled}
                    checked={c.bool("fx_comp_enabled")}
                    onChange={(v) => c.set("fx_comp_enabled", v, true)}
                  />
                  <Setting
                    label={t("s.ecf753d9da")}
                    tip={TIPS.fx_comp_threshold_db}
                    control={
                      <Slider
                        value={c.num("fx_comp_threshold_db", -20)}
                        min={-60}
                        max={0}
                        step={1}
                        onChange={(v) => c.set("fx_comp_threshold_db", v)}
                        format={(v) => `${v} dB`}
                      />
                    }
                  />
                  <Setting
                    label={t("s.3a23a85820")}
                    tip={TIPS.fx_comp_ratio}
                    control={
                      <Slider
                        value={c.num("fx_comp_ratio", 4)}
                        min={1}
                        max={20}
                        step={0.5}
                        onChange={(v) => c.set("fx_comp_ratio", v)}
                        format={(v) => `${v.toFixed(1)} : 1`}
                      />
                    }
                  />
                  <Setting
                    label={t("s.60e69dd480")}
                    tip={TIPS.fx_out_gain_db}
                    control={
                      <Slider
                        value={c.num("fx_out_gain_db", 0)}
                        min={-12}
                        max={12}
                        step={0.5}
                        onChange={(v) => c.set("fx_out_gain_db", v)}
                        format={(v) =>
                          `${v > 0 ? "+" : ""}${v.toFixed(1)} dB`
                        }
                      />
                    }
                  />
                </>
              ) : null}
            </SettingCard>
          </Block>
          </Section>
        ) : null}

        {c.loaded && shown("appearance") ? (
          <Section label={tabLabels.appearance} needle={needle}>
          <Block title={tabLabels.appearance} className="!mt-6">
            <SettingCard>
              <Setting
                label={t("settings.language")}
                tip={t("settings.languageTip")}
                inline
                control={
                  <Select
                    width={150}
                    value={locale}
                    options={LOCALES.map((l) => ({
                      id: l.id,
                      label: t(l.labelKey),
                    }))}
                    onChange={(v) => {
                      // LOCALES 已列全量；非法值忽略
                      if (LOCALES.some((l) => l.id === v)) {
                        setLocale(v as LocaleCode);
                        c.set("ui_locale", v, true);
                        // 设置里改过语言也算确认过，避免误触发首次引导。
                        c.set("ui_locale_picked", true, true);
                      }
                    }}
                  />
                }
              />
              <Setting
                label={t("settings.theme")}
                inline
                control={
                  <Select
                    width={150}
                    value={c.str("theme_mode", "system")}
                    options={[
                      { id: "system", label: t("settings.themeSystem") },
                      { id: "light", label: t("settings.themeLight") },
                      { id: "dark", label: t("settings.themeDark") },
                    ]}
                    onChange={(v) => {
                      c.set("theme_mode", v, true);
                      const el = document.documentElement;
                      if (v === "system") el.removeAttribute("data-theme");
                      else el.setAttribute("data-theme", v);
                    }}
                  />
                }
              />
              <Setting
                label={t("s.e5c12c3be5")}
                tip={t("s.3451ca742f")}
                control={
                  <div className="flex items-center gap-2.5 flex-wrap">
                    <Btn onClick={() => void pickWallpaper(c.set)}>{t("s.18104edf89")}</Btn>
                    {c.str("wallpaper_path") ? (
                      <>
                        <span className="text-[12.5px] text-[var(--meta)] max-w-[280px] truncate">
                          {c.str("wallpaper_path")}
                        </span>
                        <Btn onClick={() => c.set("wallpaper_path", "", true)}>{t("s.7b15e5e8e7")}</Btn>
                      </>
                    ) : (
                      <span className="text-[12.5px] text-[var(--meta)]">{t("s.55a04b58cd")}</span>
                    )}
                  </div>
                }
              />
              <Setting
                label={t("s.910adcad16")}
                tip={TIPS.wallpaper_blur}
                control={
                  <Slider
                    value={c.num("wallpaper_blur", 40)}
                    min={0}
                    max={100}
                    step={1}
                    onChange={(v) => c.set("wallpaper_blur", v)}
                    format={(v) => `${v}%`}
                  />
                }
              />
              <Setting
                label={t("s.b4efb6cdcf")}
                tip={TIPS.wallpaper_opacity}
                control={
                  <Slider
                    value={c.num("wallpaper_opacity", 70)}
                    min={0}
                    max={100}
                    step={1}
                    onChange={(v) => c.set("wallpaper_opacity", v)}
                    format={(v) => `${v}%`}
                  />
                }
              />
              <Setting
                label={t("settings.bannerText")}
                control={
                  <div className="flex items-center gap-2.5 flex-wrap">
                    <TextInput
                      fit
                      type="text"
                      maxLength={40}
                      className="w-[260px]"
                      placeholder={t("settings.bannerTextPlaceholder")}
                      value={c.str("home_banner_text")}
                      onChange={(v) => c.set("home_banner_text", v)}
                    />
                    {c.str("home_banner_text") ? (
                      <Btn onClick={() => c.set("home_banner_text", "", true)}>
                        {t("settings.bannerTextReset")}
                      </Btn>
                    ) : null}
                  </div>
                }
              />
              <Setting
                label={t("settings.bannerSub")}
                control={
                  <div className="flex items-center gap-2.5 flex-wrap">
                    <TextInput
                      fit
                      type="text"
                      maxLength={60}
                      className="w-[260px]"
                      placeholder={t("settings.bannerSubPlaceholder")}
                      value={c.str("home_banner_sub")}
                      onChange={(v) => c.set("home_banner_sub", v)}
                    />
                    {c.str("home_banner_sub") ? (
                      <Btn onClick={() => c.set("home_banner_sub", "", true)}>
                        {t("settings.bannerTextReset")}
                      </Btn>
                    ) : null}
                  </div>
                }
              />
              <Setting
                label={t("settings.bannerOpacity")}
                control={
                  <Slider
                    value={c.num("home_banner_opacity", 100)}
                    min={20}
                    max={100}
                    step={1}
                    onChange={(v) => c.set("home_banner_opacity", v)}
                    format={(v) => `${v}%`}
                  />
                }
              />
            </SettingCard>
          </Block>
          </Section>
        ) : null}

        {c.loaded && shown("general") ? (
          <Section label={tabLabels.general} needle={needle}>
          <Block title={t("s.f1484fa78b")} className="!mt-6">
            <SettingCard>
              <Setting
                label={t("s.f0ace6ccbe")}
                tip={TIPS.close_action}
                inline
                control={
                  <Select
                    width={170}
                    value={c.str("close_action", "ask")}
                    options={[
                      { id: "ask", label: t("s.393704c0f8") },
                      { id: "tray", label: t("s.aea56dcdfe") },
                      { id: "exit", label: t("s.0dd68a51dd") },
                    ]}
                    onChange={(v) => c.set("close_action", v, true)}
                  />
                }
              />
              <SwitchSetting
                label={t("settings.autoStart")}
                tip={t("settings.autoStartTip")}
                checked={autoStart}
                disabled={autoStartBusy}
                onChange={(v) => {
                  if (autoStartBusy) return;
                  setAutoStartBusy(true);
                  try {
                    invokeFor("settings", "autostart_set", { enabled: v })
                      .then(() => setAutoStart(v))
                      // 写失败（权限/注册表异常）回读真实状态，开关跟着
                      // 注册表走，不假装改成了。
                      .catch(() => {
                        void invoke<{ enabled: boolean }>("autostart_get").then((s) =>
                          setAutoStart(s.enabled),
                        );
                      })
                      .finally(() => setAutoStartBusy(false));
                  } catch {
                    // 浏览器预览没有 Tauri 后端，开关保持原样即可。
                    setAutoStartBusy(false);
                  }
                }}
              />
              <SwitchSetting
                label={t("settings.compatRender")}
                tip={t("settings.compatRenderTip")}
                checked={c.cfg.ui_compat_render === true}
                onChange={(v) => c.set("ui_compat_render", v, true)}
              />
              <SwitchSetting
                label={t("settings.prewarm")}
                tip={`${t("settings.prewarmTip")}\n${t("settings.prewarmDesc")}`}
                checked={c.cfg.prewarm_on_start === true}
                onChange={(v) => c.set("prewarm_on_start", v, true)}
              />
              <SwitchSetting
                label={t("s.3ff3e5ff9b")}
                tip={`${t("s.dc3f6fc6fd")}\n${TIPS.telemetry_opt_in}`}
                checked={c.cfg.telemetry_opt_in === true}
                onChange={(v) => c.set("telemetry_opt_in", v, true)}
              />
              <Setting
                label={t("settings.hfEndpoint")}
                tip={t("settings.hfEndpointTip")}
                inline
                control={
                  <Select
                    width={220}
                    value={(() => {
                      const v = c.str("hf_endpoint", "");
                      if (
                        v === "" ||
                        v === "https://hf-mirror.com" ||
                        v === "https://hf-cdn.sufy.com"
                      ) {
                        return v;
                      }
                      // 旧自定义值仍可选中显示
                      return v;
                    })()}
                    options={[
                      { id: "", label: t("settings.hfEndpointDefault") },
                      { id: "https://hf-cdn.sufy.com", label: "hf-cdn.sufy.com" },
                      { id: "https://hf-mirror.com", label: "hf-mirror.com" },
                      // 若用户 app_config 里有非预设值，补进列表避免 Select 空白
                      ...(() => {
                        const v = c.str("hf_endpoint", "");
                        if (
                          v &&
                          v !== "https://hf-mirror.com" &&
                          v !== "https://hf-cdn.sufy.com"
                        ) {
                          return [{ id: v, label: v }];
                        }
                        return [] as { id: string; label: string }[];
                      })(),
                    ]}
                    onChange={(v) => c.set("hf_endpoint", v, true)}
                  />
                }
              />
            </SettingCard>
          </Block>
          </Section>
        ) : null}

        {c.loaded && shown("hotkeys") ? (
          <Section label={tabLabels.hotkeys} needle={needle}>
          <Block title={t("s.31e3310765")} className="!mt-6">
            <SettingCard>
              <SwitchSetting
                label={t("s.8ef23e2698")}
                tip={TIPS.hotkeys_enabled}
                checked={c.bool("hotkeys_enabled")}
                onChange={(v) => {
                  void c
                    .set("hotkeys_enabled", v, true)
                    .then(() => safeInvoke("hotkeys_apply", { enabled: v }));
                }}
              />
              <Extra>
                <HotkeyGroups
                  value={(key, fallback) => c.str(key, fallback)}
                  global={(key) => c.cfg[`${key}_global`] !== false}
                  onChange={persistHotkey}
                  onRecording={setRecordingHotkey}
                />
                <p className="text-xs text-[var(--help)] m-0">
                  <b>{t("s.d15328af87")}</b>：<br />{t("s.b8d74a5e97")}<br />{t("s.d7278f3458")}<br />{t("s.5ece668b53")}<br />{t("s.e6eed3ec41")}</p>
              </Extra>
            </SettingCard>
          </Block>
          </Section>
        ) : null}

        {c.loaded && shown("update") ? (
          <Section label={tabLabels.update} needle={needle}>
          <Block title={t("s.f0332ff72a")} className="!mt-6">
            <SettingCard>
              {/* 当前版本单独一行，常驻。
                  以前这一整块只有一个按钮，点完什么都不变（desc 被 inline 版
                  吞了），于是「我到底是不是最新的」这个问题在设置页里根本
                  没有答案。版本号摆出来，起码有一半答案是白纸黑字的。 */}
              <Setting
                label={t("s.46e66f6321")}
                inline
                control={
                  <span className="text-[13px] text-[var(--ink-muted)] tabular-nums">
                    {appVersion || t("s.valueLoading")}
                  </span>
                }
              />
              <Setting
                label={t("s.a6df38586d")}
                tip={`${t("s.5fe7a5211b")}\n${t("s.6c26ecbfb3")}`}
                desc={diagnosticOf(updateLine) ? undefined : updateLine || t("s.1fd4658c44")}
                inline
                control={
                  <Btn onClick={onCheckUpdate} busy={updateBusy}>
                    {updateBusy ? t("s.5fc65af5b3") : t("s.72523c6421")}
                  </Btn>
                }
              />
            </SettingCard>
          </Block>
          </Section>
        ) : null}
        {shown("credits") ? (
          <Section label={tabLabels.credits} needle={needle}>
            <Credits />
          </Section>
        ) : null}
        </div>
        {needle ? (
          <p className="hidden [.settings-results:not(:has([data-setting]))+&]:block text-[13px] text-[var(--ink-muted)] mt-6 mb-0">
            {t("settings.searchNoHit")}
          </p>
        ) : null}
        </>
        </CatalogTransition>
    </PagePad>
  );
}

/** 每个动作在设置页里怎么称呼。键名和默认组合来自共享快捷键目录；
 *  必须调用时 t()，模块级会冻成默认中文。 */
function hotkeyLabels(): Record<string, string> {
  return {
    "toggle-vc": t("s.de2b71244c"),
    "toggle-mode": t("s.3848444f8c"),
    "prev-voice": t("s.6053ffffee"),
    "next-voice": t("s.5b6259b315"),
    "pitch-up": t("s.9f97186ee0"),
    "pitch-down": t("s.9c74c2a45e"),
    "toggle-monitor": t("s.6eb438dd5b"),
    "toggle-fx": t("s.bfdefad36e"),
    "toggle-window": t("s.22067787e1"),
  };
}

const HOTKEY_GROUP_TITLE = "text-[13px] text-[var(--ink)] m-0";

/** 快捷键按「变声 / 音频播放 / 编号音频」分组，顶部一个搜索框同时筛三组。 */
function HotkeyGroups({
  value,
  global,
  onChange,
  onRecording,
}: {
  value: (key: string, fallback: string) => string;
  global: (key: string) => boolean;
  onChange: (key: string, v: unknown) => Promise<void>;
  onRecording: (active: boolean) => Promise<boolean>;
}) {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<Record<string, string>>({});
  useEffect(() => {
    let alive = true;
    const refresh = () => void safeInvoke<{ key: string; state: string }[]>("legacy_hotkeys_status")
      .then((items) => { if (alive && items) setStatus(Object.fromEntries(items.map((item) => [item.key, item.state]))); });
    refresh();
    const off = listen("hotkeys://changed", refresh);
    return () => { alive = false; void off.then((stop) => stop()); };
  }, []);
  const labels = hotkeyLabels();
  const needle = query.trim().toLowerCase();
  const voiceRows = HOTKEYS.filter((h) => !needle || [labels[h.action] ?? h.action, prettyCombo(value(h.key, h.fallback))]
    .some((text) => text.toLowerCase().includes(needle)));
  return <>
    <SearchBox fit value={query} onChange={setQuery} placeholder={t("audio.hotkeySearch")}
      ariaLabel={t("audio.hotkeySearch")}
      className="w-full max-w-[400px]" />
    <div className="flex flex-col">
      <p className={HOTKEY_GROUP_TITLE}>{t("audio.hotkeyGroupVoice")}</p>
      {voiceRows.length === 0 ? <p className="text-[12.5px] text-[var(--meta)] m-0 py-2">{t("audio.hotkeyNoMatch")}</p> : voiceRows.map((h) => (
        <HotkeyRow
          key={h.key}
          label={labels[h.action] ?? h.action}
          value={value(h.key, h.fallback)}
          status={status[h.key]}
          onChange={(v) => onChange(h.key, v)}
          global={global(h.key)}
          onGlobalChange={(v) => onChange(`${h.key}_global`, v)}
          onRecording={onRecording}
        />
      ))}
    </div>
    <AudioHotkeyEditor group="playback" title={t("audio.hotkeyGroupPlayback")} query={query} />
    <AudioHotkeyEditor group="entries" title={t("audio.hotkeyGroupEntries")} query={query} />
  </>;
}

/** 把组合键写成用户读得懂的样子：CmdOrCtrl+F2 → Ctrl + F2。 */
function prettyCombo(v: string): string {
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);
  return v
    .split("+")
    .map((p) => (p === "CmdOrCtrl" ? (mac ? "Command" : "Ctrl") : p === "Super" ? (mac ? "Command" : "Win") : p))
    .join(" + ");
}

function hotkeyError(error: unknown): string {
  const text = String(error);
  const key = text.includes("audio_hotkey_conflict") ? "audio.hotkeyConflict"
    : text.includes("registration_failed") ? "audio.hotkeyTaken" : "audio.hotkeySaveFailed";
  return errorWithTitle(error, key, "settings");
}

function hotkeyStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    registered: t("audio.hotkeyRegistered"),
    window: t("audio.hotkeyWindow"),
    unbound: t("audio.hotkeyUnbound"),
    disabled: t("audio.hotkeyDisabled"),
    conflict: t("audio.hotkeyConflictStatus"),
  };
  return labels[status] ?? "";
}

/**
 * 按一下开始录，再按组合键就存下来。
 *
 * 只按修饰键不算 —— 按 Ctrl 的那一刻就存下「Ctrl」的话，用户永远录不出
 * Ctrl+F2：手指还没够到 F2 就已经存完了。
 */
function HotkeyRow({
  label,
  value,
  status,
  onChange,
  global: isGlobal,
  onGlobalChange,
  onRecording,
}: {
  label: string;
  value: string;
  /** registered / window / unbound / disabled / conflict，与音频快捷键同一套。 */
  status?: string;
  onChange: (v: string) => Promise<void>;
  /** 抢成全局（任何软件在前台都生效），还是只在本软件窗口里生效。 */
  global: boolean;
  onGlobalChange: (v: boolean) => Promise<void>;
  /** 进入 / 退出录制。录制期间全局快捷键要摘掉，否则按一下就真触发了。 */
  onRecording: (active: boolean) => Promise<boolean>;
}) {
  const [recording, setRecording] = useState(false);
  const [arming, setArming] = useState(false);
  const [recordError, setRecordError] = useState(false);
  const [saveError, setSaveError] = useState("");
  useErrorNoticeEffect(saveError, { key: `settings-hotkey-${label}`, feature: "settings" });
  const recordingRef = useRef(false);
  const armingRef = useRef(false);
  const restoreRef = useRef(onRecording);
  useEffect(() => { restoreRef.current = onRecording; }, [onRecording]);
  useEffect(() => () => {
    if (recordingRef.current || armingRef.current) {
      armingRef.current = false;
      void restoreRef.current(false);
    }
  }, []);

  const beginRecording = async () => {
    if (recordingRef.current || armingRef.current) return;
    armingRef.current = true;
    setArming(true);
    setRecordError(false);
    const ready = await onRecording(true).catch(() => false);
    if (armingRef.current && ready) {
      recordingRef.current = true;
      setRecording(true);
    } else if (ready) {
      void onRecording(false);
    } else {
      setRecordError(true);
    }
    armingRef.current = false;
    setArming(false);
  };

  const stopRecording = () => {
    if (armingRef.current) {
      armingRef.current = false;
      return;
    }
    if (!recordingRef.current) return;
    recordingRef.current = false;
    setRecording(false);
    void onRecording(false);
  };

  const commit = (combo: string) => {
    recordingRef.current = false;
    setRecording(false);
    setSaveError("");
    void onChange(combo)
      .catch((error) => setSaveError(hotkeyError(error)))
      .finally(() => onRecording(false));
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (e.key === "Escape") {
      stopRecording();
      return;
    }
    const combo = comboFromEvent(e.nativeEvent);
    if (!combo) return;

    commit(combo);
  };

  return (
    <div className="flex items-center py-2.5">
      <span className="text-[13px]">{label}</span>
      {/* 「全局」逐个可关。全局快捷键是**独占**的：Ctrl+F7 被我们抢走之后，
          用户在别的软件里就再也按不出它原本的功能了。关掉之后这个组合只在
          RVC Fabric 是当前窗口时有效，机器上其他软件照常用得着。 */}
      <Toggle
        look="compact"
        className="ml-auto mr-3"
        checked={isGlobal}
        onChange={(checked) => {
          setSaveError("");
          void onGlobalChange(checked).catch((error) =>
            setSaveError(hotkeyError(error)));
        }}
        label={t("s.a5644f4bbf")}
      />
      <button
        type="button"
        onClick={() => void beginRecording()}
        data-hotkey-recorder
        onBlur={stopRecording}
        onKeyDown={recording ? onKeyDown : undefined}
        className={[
          "px-2.5 py-1 rounded-[var(--rs)] border-0 cursor-pointer",
          "text-[12.5px] tabular-nums bg-transparent",
          "shadow-[inset_0_0_0_1px_var(--line)] transition-colors duration-200",
          "focus-visible:outline-2 focus-visible:outline-[var(--accent)] focus-visible:outline-offset-2",
          recording
            ? "text-[var(--accent-text)] shadow-[inset_0_0_0_1px_var(--accent)]"
            : "text-[var(--meta)] hover:text-[var(--ink)]",
        ].join(" ")}
      >
        {recording || arming ? t("s.31469944aa") : value ? prettyCombo(value) : t("audio.hotkeyRecord")}
      </button>
      {status ? <span className="ml-2 text-[12.5px] text-[var(--meta)]">{hotkeyStatusLabel(status)}</span> : null}
      {recordError ? <span role="alert" className="mx-2 text-[12.5px] text-[var(--danger-text)]">{t("audio.hotkeySuspendFailed")}</span> : null}
      {value ? <Btn onClick={() => commit("")}>{t("audio.hotkeyClear")}</Btn> : null}
    </div>
  );
}

/** Open a native picker and store the chosen image path. */
async function pickWallpaper(set: (k: string, v: unknown, now?: boolean) => void) {
  try {
    const p = await invoke<string | null>("pick_wallpaper");
    if (p) set("wallpaper_path", p, true);
  } catch {
    /* cancelled */
  }
}

/**
 * Memoised: App re-renders on every engine status tick (2.5x a second while
 * converting). Without this the whole page tree was rebuilt each time for a
 * mic-level change that only the dock cares about.
 */
export const SettingsPage = memo(SettingsPageImpl);
