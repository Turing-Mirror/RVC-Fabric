import { useErrorNotice, useErrorNoticeEffect } from "../components/ErrorNote";
import { errorWithTitle } from "../lib/diagnostics";
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent, type MouseEvent, type ReactNode } from "react";
import { Icon, Popover, SearchBox, TextInput, anchorOf, useLatest, usePageLeave, usePresence, type Anchor } from "trm-ui";
import { invoke } from "../lib/invoke";
import { listen } from "../lib/listen";
import { Btn, PageHead, PagePad } from "../components/ui";
import { MoreMenuPopup, type PopupAnchor } from "../components/MoreMenu";
import { Collapse, Leave } from "../components/Presence";
import { Curtain, FlowList } from "../components/Motion";
import { HelpMark, Tooltip } from "../components/Tooltip";
import { Select, Slider, SliderValue, Toggle } from "../components/controls";
import { askConfirm } from "trm-ui/fabric";
import { promptAudioTools } from "../lib/downloadModels";
import { useI18n } from "../i18n";
import { useAudioWaveform } from "../lib/useAudioWaveform";
import { WaveformRange } from "../components/WaveformRange";
import { AudioHotkeyEditor } from "../components/AudioHotkeyEditor";
import { SeekBar } from "../components/SeekBar";
import type { PlaybackStatus, VoicePlaybackStatus } from "../lib/audioPlayback";
import { joinClauses } from "../lib/text";

type Source = {
  id: string;
  path: string;
  kind: "file" | "directory";
  mode: "reference" | "copy";
  excludes: string[];
};
type Asset = {
  id: string;
  path: string;
  origin: string;
  source_ids: string[];
  available: boolean;
  excluded_source_ids?: string[];
};
type Entry = {
  id: string;
  asset_id: string;
  name: string;
  number: number | null;
  start: number;
  end: number | null;
  looped: boolean;
};
type Library = {
  revision: number;
  sources: Source[];
  assets: Asset[];
  entries: Entry[];
};
type Device = { id: string; name: string };
type PreviewStatus = PlaybackStatus;
type AudioVolumeStatus = { volume: number; muted: boolean };

const EMPTY: Library = { revision: 0, sources: [], assets: [], entries: [] };

type Props = {
  /** 「输出设备」旁的「更改」：去设置页的设备分页改输出设备。 */
  onOpenDeviceSettings?: () => void;
};

export function AudioPage({ onOpenDeviceSettings }: Props = {}) {
  const { t } = useI18n();
  const [library, setLibrary] = useState<Library>(EMPTY);
  const [devices, setDevices] = useState<Device[]>([]);
  const [deviceId, setDeviceId] = useState("");
  // 插播和变声从同一个设备出去：设置页的「输出设备」。这里只显示，不另外选。
  const [outputName, setOutputName] = useState("");
  const [sourceId, setSourceId] = useState("");
  const [selectedId, setSelectedId] = useState("");
  const [search, setSearch] = useState("");
  const [showExcluded, setShowExcluded] = useState(false);
  const [copy, setCopy] = useState(false);
  const [recursive, setRecursive] = useState(true);
  const [number, setNumber] = useState("");
  const [entryName, setEntryName] = useState("");
  const [clipName, setClipName] = useState("");
  const [clipStart, setClipStart] = useState("0");
  const [clipEnd, setClipEnd] = useState("");
  const [preview, setPreview] = useState<PreviewStatus | null>(null);
  const [voice, setVoice] = useState<VoicePlaybackStatus | null>(null);
  const [voiceInstances, setVoiceInstances] = useState<VoicePlaybackStatus[]>([]);
  const [volume, setVolume] = useState<AudioVolumeStatus>({ volume: 1, muted: false });
  const [monitor, setMonitor] = useState(true);
  const [previewVolume, setPreviewVolume] = useState(1);
  const previewFrom = useRef<{ entryId: string; start: number; end: number | null; shift: number } | null>(null);
  const [volumePop, setVolumePop] = useState<{ anchor: Anchor; trigger: HTMLElement } | null>(null);
  const volumePresence = usePresence(Boolean(volumePop));
  const volumePopShown = useLatest(volumePop);
  const [busy, setBusy] = useState(false);
  const [voicePreparing, setVoicePreparing] = useState(false);
  const [exportBusy, setExportBusy] = useState(false);
  const [scanActive, setScanActive] = useState(false);
  const [scanned, setScanned] = useState(0);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  useErrorNoticeEffect(error, { key: "audio-library", feature: "other" });
  const { tip } = useErrorNotice();
  // 来源行的「⋯」/右键菜单：绑定的是被点开的那条来源，跟左侧当前筛选无关。
  const [srcMenu, setSrcMenu] = useState<{ anchor: PopupAnchor; align: "left" | "right"; source: Source } | null>(null);
  // 关菜单时把焦点还给打开它的那枚按钮（右键打开的还给同一行的 ⋯）。
  const menuReturnFocus = useRef<HTMLElement | null>(null);
  // 只有 Esc / 点菜单项 / 再点同一枚 ⋯ 这类「用户主动收菜单」才还焦点；
  // 外点、Tab 离开把焦点留在用户新指的地方（比如刚点进去的搜索框）。
  const menuRestore = useRef(false);

  usePageLeave(() => {
    setError("");
    setNotice("");
    setSrcMenu(null);
  });

  const acceptLibrary = useCallback((next: Library) => {
    setLibrary((previous) => next.revision >= previous.revision ? next : previous);
  }, []);

  // 安装包不带 ffmpeg：进音频页时缺了就问一声（每次启动只问一次）。
  useEffect(() => {
    promptAudioTools();
  }, []);

  useEffect(() => {
    let alive = true;
    void invoke<Library>("audio_library_get")
      .then((value) => { if (alive) acceptLibrary(value); })
      .catch((cause) => { if (alive) setError(errorWithTitle(cause, "audio.readFailed", "other")); });
    void invoke<Device[]>("audio_preview_devices")
      .then((value) => { if (alive) setDevices(value); })
      .catch(() => { if (alive) setDevices([]); });
    void invoke<Record<string, unknown>>("config_get")
      .then((cfg) => {
        if (alive && typeof cfg.audio_preview_device_id === "string") {
          setDeviceId(cfg.audio_preview_device_id);
        }
        if (alive && typeof cfg.sg_output_device === "string") {
          setOutputName(cfg.sg_output_device);
        }
        if (alive) setMonitor(cfg.audio_music_monitor !== false);
        if (alive && typeof cfg.audio_preview_volume === "number") setPreviewVolume(cfg.audio_preview_volume);
      })
      .catch(() => {});
    void invoke<AudioVolumeStatus>("audio_voice_volume_get")
      .then((value) => { if (alive && value) setVolume(value); })
      .catch(() => {});
    const listener = listen("audio-library://changed", () => {
      void invoke<Library>("audio_library_get").then(acceptLibrary).catch(() => {});
    });
    const volumeListener = listen<AudioVolumeStatus>("audio-volume://changed", (event) => {
      if (alive && event.payload) setVolume(event.payload);
    });
    const scanListener = listen<number>("audio-library://scan", (event) => setScanned(event.payload));
    return () => {
      alive = false;
      void listener.then((off) => off());
      void volumeListener.then((off) => off());
      void scanListener.then((off) => off());
    };
  }, [t, acceptLibrary]);

  useEffect(() => {
    let active = true;
    const poll = async () => {
      try {
        const status = await invoke<PreviewStatus>("audio_preview_status");
        if (active) setPreview(status);
      } catch {
        if (active) setPreview(null);
      }
      try {
        const [status, instances] = await Promise.all([
          invoke<VoicePlaybackStatus>("audio_voice_status"),
          invoke<VoicePlaybackStatus[]>("audio_voice_instances"),
        ]);
        if (active) {
          setVoice(status);
          setVoiceInstances(instances);
        }
      } catch {
        if (active) {
          setVoice(null);
          setVoiceInstances([]);
        }
      }
    };
    void poll();
    const timer = window.setInterval(poll, 200);
    return () => { active = false; window.clearInterval(timer); };
  }, []);

  // 点别处、Esc、换页滚动都关菜单。打开时按钮自己 stopPropagation，不会刚开就关。
  // 菜单自己内部滚动（项太多超出窗口时）不算换页滚动：data-more-menu 豁免。
  useEffect(() => {
    if (!srcMenu) return;
    const close = () => setSrcMenu(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") menuRestore.current = true;
      if (e.key === "Escape" || e.key === "Tab") setSrcMenu(null);
    };
    const onScroll = (e: Event) => {
      if ((e.target as Element | null)?.closest?.("[data-more-menu]")) return;
      close();
    };
    window.addEventListener("click", close);
    window.addEventListener("contextmenu", close);
    window.addEventListener("keydown", onKey);
    window.addEventListener("resize", close);
    window.addEventListener("scroll", onScroll, true);
    return () => {
      window.removeEventListener("click", close);
      window.removeEventListener("contextmenu", close);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [srcMenu]);

  // 菜单关上后按关闭原因决定焦点去向；那一行（来源被移除）不在了就放过。
  // preventScroll：还焦点别把刚滚过的来源栏拽回按钮所在处。
  useEffect(() => {
    if (srcMenu) return;
    if (!menuRestore.current) return;
    menuRestore.current = false;
    const el = menuReturnFocus.current;
    if (el && document.contains(el)) el.focus({ preventScroll: true });
  }, [srcMenu]);

  /** 行尾「⋯」：右缘对齐按钮；同一条再点一下是关上。 */
  const openSourceMenu = (e: MouseEvent<HTMLButtonElement>, source: Source) => {
    e.stopPropagation();
    menuReturnFocus.current = e.currentTarget;
    const r = e.currentTarget.getBoundingClientRect();
    // 再点同一枚 ⋯ 是「主动收菜单」：还焦点；开新菜单默认不还。
    const closing = srcMenu?.source.id === source.id;
    menuRestore.current = Boolean(closing);
    setSrcMenu(closing
      ? null
      : { anchor: { left: r.left, right: r.right, top: r.top, bottom: r.bottom }, align: "right", source });
  };

  /** 行上右键：菜单贴着指针开，左缘对齐。焦点还给本行的 ⋯ 按钮。 */
  const openSourceMenuAt = (x: number, y: number, source: Source, row: HTMLElement) => {
    menuReturnFocus.current = row.querySelector<HTMLElement>("[data-source-menu]");
    setSrcMenu({ anchor: { left: x, right: x, top: y, bottom: y }, align: "left", source });
  };

  const assetById = useMemo(() => new Map(library.assets.map((asset) => [asset.id, asset])), [library.assets]);
  const sourceNames = useMemo(() => {
    const leaves = library.sources.map((source) => source.path.split(/[\\/]/).filter(Boolean));
    const counts = new Map<string, number>();
    for (const parts of leaves) {
      const name = parts[parts.length - 1] ?? "";
      counts.set(name, (counts.get(name) ?? 0) + 1);
    }
    return new Map(library.sources.map((source, index) => {
      const parts = leaves[index];
      const name = parts[parts.length - 1] ?? source.path;
      return [source.id, (counts.get(name) ?? 0) > 1 ? source.path : name];
    }));
  }, [library.sources]);
  const selected = library.entries.find((entry) => entry.id === selectedId);
  const selectedAsset = selected && assetById.get(selected.asset_id);
  const waveform = useAudioWaveform(selectedAsset?.available ? selectedAsset.path : null);
  const selectedExcluded = selectedAsset && sourceId
    ? selectedAsset.excluded_source_ids?.includes(sourceId) === true
    : false;
  const shown = useMemo(() => {
    const query = search.trim().toLocaleLowerCase();
    return library.entries
      .filter((entry) => {
        const asset = assetById.get(entry.asset_id);
        const excluded = sourceId
          ? asset?.excluded_source_ids?.includes(sourceId) === true
          : (asset?.excluded_source_ids?.length ?? 0) === asset?.source_ids.length;
        return asset && excluded === showExcluded && (!sourceId || asset.source_ids.includes(sourceId)) &&
          (!query || entry.name.toLocaleLowerCase().includes(query));
      })
      .sort((a, b) => (a.number ?? Number.MAX_SAFE_INTEGER) - (b.number ?? Number.MAX_SAFE_INTEGER) ||
        a.name.localeCompare(b.name));
  }, [library.entries, assetById, sourceId, search, showExcluded]);

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (cause) {
      const code = String(cause);
      if (code.includes("audio_tools_missing")) promptAudioTools({ force: true });
      if (code.includes("audio_scan_cancelled")) {
        setNotice(t("audio.scanCancelled"));
      } else if (code.includes("audio_export_cancelled")) {
        setNotice(t("audio.exportCancelled"));
      } else setError(errorWithTitle(cause, code.includes("audio_number_taken") ? "audio.numberTaken"
        : code.includes("audio_clip_invalid") ? "audio.clipInvalid"
        : code.includes("audio_preview_device_is_") ? "audio.previewDeviceInvalid"
        : code.includes("audio_voice_engine_active") ? "audio.voiceEngineActive"
        : code.includes("audio_voice_device_is_preview") ? "audio.voiceDeviceInvalid"
        : code.includes("audio_voice_device_missing") ? "audio.chooseVoiceDevice"
        : code.includes("audio_voice_device_locked") ? "audio.voiceDeviceLocked"
        : code.includes("audio_voice_output_failed") ? "audio.microphoneBridgeFailed"
        : code.includes("audio_music_capacity_reached") ? "audio.playbackCapacity"
        : code.includes("audio_playback_cancelled") ? "audio.playbackCancelled"
        : code.includes("audio_relink_conflict") || code.includes("audio_relink_shared_asset") ? "audio.relinkConflict"
        : code.includes("audio_relink_outside_source") ? "audio.relinkOutsideSource"
        : code.includes("audio_relink_kind_mismatch") ? "audio.relinkKindMismatch"
        : code.includes("audio_export_exists") ? "audio.exportExists"
        : code.includes("audio_tools_missing") ? "audio.toolsMissing"
        : "audio.operationFailed", "other"));
    } finally {
      setBusy(false);
    }
  };

  const seekVoice = (instanceId: number | null, seconds: number) => {
    void invoke<VoicePlaybackStatus>("audio_voice_seek", { instanceId, seconds })
      .then(setVoice).catch((cause) => setError(errorWithTitle(cause, String(cause).includes("audio_playback_cancelled")
        ? "audio.playbackCancelled" : "audio.operationFailed", "other")));
  };

  const changePreviewVolume = (value: number) => {
    setPreviewVolume(value / 100);
    void invoke("config_set", { patch: { audio_preview_volume: value / 100 } })
      .catch((cause) => setError(errorWithTitle(cause, "audio.operationFailed", "settings")));
  };

  const toggleLoop = () => {
    if (!selected) return;
    void invoke<Library>("audio_library_set_loop", { entryId: selected.id, looped: !selected.looped })
      .then(acceptLibrary)
      .catch((cause) => setError(errorWithTitle(cause, "audio.operationFailed", "other")));
  };

  const changeVolume = (command: string, args?: Record<string, unknown>) => {
    void invoke<AudioVolumeStatus>(command, args).then(setVolume)
      .catch((cause) => setError(errorWithTitle(cause, "audio.operationFailed", "other")));
  };

  const pick = (kind: "file" | "directory") => {
    void run(async () => {
      const paths = await invoke<string[]>("audio_library_pick", { kind });
      if (paths.length === 0) return;
      setScanned(0);
      setScanActive(true);
      try {
        acceptLibrary(await invoke<Library>("audio_library_import", { paths, copy, recursive }));
      } finally {
        setScanActive(false);
      }
    });
  };

  const relink = (kind: "file" | "directory", scope: "source" | "asset", id: string) => {
    void run(async () => {
      const replacement = await invoke<string | null>("audio_library_pick_replacement", { kind });
      if (!replacement) return;
      const command = scope === "source" ? "audio_library_relink_source" : "audio_library_relink_asset";
      const args = scope === "source" ? { sourceId: id, replacement } : { assetId: id, replacement, replaceScannedDuplicate: false };
      if (scope === "source") {
        setScanned(0);
        setScanActive(true);
      }
      try {
        try {
          acceptLibrary(await invoke<Library>(command, args));
        } catch (cause) {
          if (scope !== "asset" || !String(cause).includes("audio_relink_duplicate_target")) throw cause;
          if (await askConfirm(t("audio.relinkDuplicateConfirm"))) {
            acceptLibrary(await invoke<Library>(command, { ...args, replaceScannedDuplicate: true }));
          }
        }
      } finally {
        setScanActive(false);
      }
    });
  };

  const chooseEntry = (entry: Entry) => {
    setSelectedId(entry.id);
    setEntryName(entry.name);
    setNumber(entry.number?.toString() ?? "");
    setClipName("");
    setClipStart(String(Number(entry.start.toFixed(2))));
    setClipEnd(entry.end == null ? "" : String(Number(entry.end.toFixed(2))));
  };

  const blurOnEnter = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter") event.currentTarget.blur();
  };

  const saveName = () => {
    if (!selected) return;
    const name = entryName.trim();
    if (!name) {
      setEntryName(selected.name);
      return;
    }
    if (name === selected.name) return;
    void run(async () => {
      acceptLibrary(await invoke<Library>("audio_library_rename_entry", { entryId: selected.id, name }));
    });
  };

  const saveNumber = () => {
    if (!selected) return;
    const parsed = number.trim() === "" ? null : Number(number);
    if (parsed === (selected.number ?? null)) return;
    if (parsed != null && (!Number.isSafeInteger(parsed) || parsed <= 0)) {
      tip(t("audio.numberInvalid"));
      return;
    }
    void run(async () => {
      acceptLibrary(await invoke<Library>("audio_library_set_number", { entryId: selected.id, number: parsed }));
    });
  };

  const addClip = () => {
    if (!selectedAsset) return;
    const start = Number(clipStart);
    const end = clipEnd.trim() ? Number(clipEnd) : null;
    if (!clipName.trim() || !Number.isFinite(start) || start < 0 ||
      (end != null && (!Number.isFinite(end) || end <= start))) {
      tip(t("audio.clipInvalid"));
      return;
    }
    void run(async () => {
      const updated = await invoke<Library>("audio_library_add_clip", {
        assetId: selectedAsset.id, name: clipName, start, end,
      });
      acceptLibrary(updated);
      setSelectedId(updated.entries[updated.entries.length - 1].id);
      setEntryName(clipName.trim());
      setNumber("");
      setClipName("");
    });
  };

  const applyRange = () => {
    if (!selected) return;
    const start = Number(clipStart);
    const end = clipEnd.trim() ? Number(clipEnd) : null;
    if (!Number.isFinite(start) || start < 0 || (end != null && (!Number.isFinite(end) || end <= start))) {
      tip(t("audio.rangeInvalid"));
      return;
    }
    void run(async () => {
      acceptLibrary(await invoke<Library>("audio_library_set_range", { entryId: selected.id, start, end }));
    });
  };

  const exportClip = () => {
    if (!selected) return;
    const start = Number(clipStart);
    const end = clipEnd.trim() ? Number(clipEnd) : null;
    if (!Number.isFinite(start) || start < 0 || (end != null && (!Number.isFinite(end) || end <= start))) {
      tip(t("audio.rangeInvalid"));
      return;
    }
    setExportBusy(true);
    void run(async () => {
      const path = await invoke<string | null>("audio_library_export", { entryId: selected.id, start, end });
      if (path) setNotice(t("audio.exported"));
    }).finally(() => setExportBusy(false));
  };

  // 试听中换了监听设备：从当前位置在新设备上接着放。
  const changeDevice = (id: string) => {
    setDeviceId(id);
    void (async () => {
      try {
        await invoke("config_set", { patch: { audio_preview_device_id: id } });
        const from = previewFrom.current;
        const status = await invoke<PreviewStatus>("audio_preview_status");
        if (!from || (status.state !== "playing" && status.state !== "paused")) return;
        if (!id) {
          setPreview(await invoke<PreviewStatus>("audio_preview_stop"));
          return;
        }
        const played = status.played_frames / Math.max(1, status.sample_rate);
        const start = from.start + played;
        previewFrom.current = { ...from, start, shift: from.shift + played };
        let next = await invoke<PreviewStatus>("audio_preview_start", { entryId: from.entryId, deviceId: id, start, end: from.end });
        if (status.state === "paused") next = await invoke<PreviewStatus>("audio_preview_pause", { paused: true });
        setPreview(next);
      } catch (cause) {
        setError(errorWithTitle(cause, String(cause).includes("audio_preview_device_is_") ? "audio.previewDeviceInvalid" : "audio.operationFailed", "other"));
      }
    })();
  };

  const startPreview = () => {
    if (!selected || !deviceId) {
      tip(t("audio.chooseDevice"));
      return;
    }
    const start = Number(clipStart);
    const end = clipEnd.trim() ? Number(clipEnd) : null;
    if (!Number.isFinite(start) || start < 0 || (end != null && (!Number.isFinite(end) || end <= start))) {
      tip(t("audio.rangeInvalid"));
      return;
    }
    previewFrom.current = { entryId: selected.id, start, end, shift: 0 };
    void run(async () => {
      setPreview(await invoke<PreviewStatus>("audio_preview_start", {
        entryId: selected.id,
        deviceId,
        start,
        end,
      }));
    });
  };

  const previewPlaying = preview?.state === "playing";
  const previewLabel = t(previewPlaying ? "audio.pause" : preview?.state === "paused" ? "audio.resume" : "audio.preview");
  const previewActive = preview?.state === "playing" || preview?.state === "paused";
  const stopPreview = () => {
    void invoke<PreviewStatus>("audio_preview_stop")
      .then(setPreview).catch((cause) => setError(errorWithTitle(cause, "audio.operationFailed", "other")));
  };
  const togglePreview = () => {
    if (previewActive) {
      void invoke<PreviewStatus>("audio_preview_pause", { paused: previewPlaying })
        .then(setPreview).catch((cause) => setError(errorWithTitle(cause, "audio.operationFailed", "other")));
      return;
    }
    startPreview();
  };

  const startVoice = (mode: "replace" | "overlay") => {
    if (!selected || !outputName) {
      tip(t("audio.chooseVoiceDevice"));
      return;
    }
    setVoicePreparing(true);
    void run(async () => {
      setVoice(await invoke<VoicePlaybackStatus>("audio_voice_start", {
        entryId: selected.id,
        mode,
      }));
    }).finally(() => setVoicePreparing(false));
  };

  // 换设备接着放时，新的一段从中途开始；显示仍按整段计。
  const previewShift = previewFrom.current?.shift ?? 0;
  const previewPlayed = preview ? preview.played_frames / Math.max(1, preview.sample_rate) + previewShift : 0;
  const previewLength = preview ? preview.length_frames / Math.max(1, preview.sample_rate) + previewShift : 0;
  const progress = previewLength > 0 ? Math.min(100, previewPlayed / previewLength * 100) : 0;
  const unplayable = (asset?: Asset) => !asset || asset.available === false || selectedExcluded ||
    (asset.excluded_source_ids?.length ?? 0) === asset.source_ids.length;
  const sourceCount = (id: string) => library.entries.filter((entry) => assetById.get(entry.asset_id)?.source_ids.includes(id)).length;
  // 双击条目：直接替换播放到语音，与常见音效板的用法一致
  const playNow = (entry: Entry) => {
    chooseEntry(entry);
    if (!outputName || unplayable(assetById.get(entry.asset_id))) return;
    setVoicePreparing(true);
    void run(async () => {
      setVoice(await invoke<VoicePlaybackStatus>("audio_voice_start", { entryId: entry.id, mode: "replace" }));
    }).finally(() => setVoicePreparing(false));
  };

  return (
    <PagePad fill>
      <PageHead title={t("audio.title")} actions={
        <>
          <Toggle look="compact" className="mr-1" checked={copy} onChange={setCopy} label={t("audio.copyFiles")} />
          <Toggle look="compact" className="mr-2" checked={recursive} onChange={setRecursive} label={t("audio.recursive")} />
          <Btn onClick={() => pick("file")} disabled={busy}>{t("audio.importFiles")}</Btn>
          <Btn onClick={() => pick("directory")} disabled={busy}>{t("audio.importFolders")}</Btn>
        </>
      } />
      {notice ? <p role="status" className="flex-none text-[13px] text-[var(--meta)] mt-4 mb-0">{notice}</p> : null}
      {scanActive ? <div className="flex-none flex items-center gap-3 mt-4 text-[12.5px] text-[var(--meta)]" role="status">
        <span>{t("audio.scanProgress", { count: scanned })}</span>
        <Btn onClick={() => void invoke("audio_library_scan_cancel")}>{t("audio.cancelScan")}</Btn>
      </div> : null}

      {/* 浏览区（三栏）占页头以下的剩余高度；语音输出栏贴在底部，紧挨着 Dock。
          正在播放的段多了只在栏内滚动，栏高有上限。 */}
      <div className="mt-4 flex-1 min-h-0 flex flex-col"
        style={{ "--audio-source-w": "clamp(140px, 16cqw, 184px)" } as CSSProperties}>
      {/* 三栏常驻：任何窗口宽都保留来源栏。来源栏宽吃 --audio-source-w 这一个基准，
          随页宽收缩、不瓜分富余宽度；各栏在自己内部滚动 */}
      <div className="flex-1 min-h-0 grid gap-6 max-[1020px]:gap-4 items-stretch grid-rows-[minmax(0,1fr)] grid-cols-[var(--audio-source-w)_minmax(0,1fr)_minmax(260px,380px)]">
        <aside aria-label={t("audio.sources")} className="min-h-0 overflow-y-auto overscroll-contain">
          <div className="text-[12.5px] text-[var(--meta)] mb-2 px-2.5">{t("audio.sources")}</div>
          <div className="flex flex-col gap-0.5">
            <SourceBtn on={sourceId === ""} label={t("audio.all")} count={library.entries.length} onClick={() => { setSourceId(""); setSelectedId(""); }} />
            {library.sources.map((source) => (
              <SourceBtn key={source.id} on={sourceId === source.id} label={sourceNames.get(source.id) ?? source.path} title={source.path} count={sourceCount(source.id)}
                menuLabel={t("audio.sourceMenu")}
                menuOpen={srcMenu?.source.id === source.id}
                onMenu={(e) => openSourceMenu(e, source)}
                onContextMenu={(e, row) => openSourceMenuAt(e.clientX, e.clientY, source, row)}
                onClick={() => { setSourceId(source.id); setSelectedId(""); }} />
            ))}
          </div>
        </aside>

        <section aria-label={t("audio.entries")} className="min-w-0 min-h-0 flex flex-col">
          <div className="flex-none flex items-stretch gap-3 flex-nowrap">
            <SearchBox fit value={search} onChange={setSearch} placeholder={t("audio.search")}
              className="flex-1 min-w-[72px]" />
            <label title={t("audio.showExcluded")} className="min-w-0 flex items-center gap-1.5 px-3 rounded-[var(--rs)] shadow-[inset_0_0_0_1px_var(--line)] text-[12.5px] text-[var(--meta)] cursor-pointer">
              {/* design-allow: 勾选框样式与 Toggle 不同。 */}
              <input type="checkbox" className="trm-check" checked={showExcluded} onChange={(e) => setShowExcluded(e.target.checked)} />
              <span className="truncate">{t("audio.showExcluded")}</span>
            </label>
          </div>
          {/* 换来源时底板不动：留下的条目滑到新位置，不属于这个来源的收拢 */}
          <div className="mt-3 flex-1 min-h-0 overflow-y-auto overscroll-contain">
            <div className="bg-[var(--group)] rounded-[var(--r)] p-1.5">
              <FlowList items={shown} keyOf={(entry) => entry.id} render={(entry) => {
                const asset = assetById.get(entry.asset_id);
                const on = entry.id === selectedId;
                const playing = voiceInstances.some((instance) => instance.name === entry.name);
                return (
                  <button type="button" onClick={() => chooseEntry(entry)} onDoubleClick={() => playNow(entry)} aria-pressed={on}
                    className={`w-full text-left flex items-center gap-3 px-2.5 py-2 rounded-[var(--rs)] border-0 cursor-pointer transition-colors ${on ? "bg-[var(--accent-soft)]" : "bg-transparent hover:bg-[color-mix(in_srgb,var(--ink)_5%,transparent)]"}`}>
                    <span className={`w-9 flex-none text-right tabular-nums text-[12.5px] ${entry.number != null ? "text-[var(--ink-muted)]" : "text-[var(--meta)]"}`}>{entry.number ?? t("s.noNumber")}</span>
                    <span className={`min-w-0 truncate text-[13px] ${on ? "text-[var(--accent-text)] font-medium" : "text-[var(--ink)]"}`}>{entry.name}</span>
                    {playing ? <span aria-hidden className="flex-none flex items-end gap-[2px] h-3">{[0, 1, 2].map((i) => <span key={i} className="eq-bar w-[2px] rounded-full bg-[var(--accent)]" style={{ animationDelay: `${i * 0.18}s` }} />)}</span> : null}
                    <span className="ml-auto flex-none text-[11.5px] text-[var(--meta)]">{asset?.available === false ? t("audio.missing") : entry.start > 0 || entry.end != null ? t("audio.clip") : entry.looped ? t("audio.loop") : ""}</span>
                  </button>
                );
              }} />
              <Collapse open={!shown.length}>
                <p className="text-[13px] text-[var(--meta)] py-4 px-2.5 m-0">
                  {search.trim() ? t("audio.emptySearch") : showExcluded ? t("audio.emptyExcluded") : t("audio.empty")}
                </p>
              </Collapse>
            </div>
          </div>
        </section>

        <aside aria-label={selected?.name ?? t("audio.entries")} className="min-w-0 min-h-0 overflow-y-auto overscroll-contain rounded-[var(--r)]">
          {/* 第一次选中时编辑栏拉开；之后换选中项只有标题滚动换字，底板不动 */}
          <Curtain className="h-full" fallback={(
            <div className="h-full min-h-[220px] grid place-items-center rounded-[var(--r)] border border-dashed border-[var(--line)] bg-[color-mix(in_srgb,var(--group)_55%,transparent)] px-6">
              <p className="m-0 max-w-[300px] text-center text-[12.5px] text-[var(--meta)] leading-relaxed">{t("audio.editEmpty")}</p>
            </div>
          )}>
            {selected && selectedAsset ? <div className="max-h-full overflow-y-auto overscroll-contain bg-[var(--group)] rounded-[var(--r)] p-4 space-y-4">
              <div>
                <TextInput look="bare" aria-label={t("audio.entryName")} value={entryName} onChange={setEntryName}
                  onBlur={saveName} onKeyDown={blurOnEnter} disabled={busy}
                  className="block w-full text-[15px] font-semibold" />
                <div className="mt-1 text-[11.5px] text-[var(--meta)] break-all">{selectedAsset.path}</div>
              </div>
              {selectedAsset.available === false ? <div className="flex items-center gap-2 text-[12.5px] text-[var(--meta)]">
                <span>{t("audio.missing")}</span>
                {selectedAsset.path === selectedAsset.origin ?
                  <Btn disabled={busy} onClick={() => relink("file", "asset", selectedAsset.id)}>{t("audio.relinkFile")}</Btn> : null}
              </div> : null}
              <div className="flex flex-wrap gap-2">
                <Tooltip text={t("audio.playToVoiceHint")}>
                  <Btn primary disabled={busy || !outputName || unplayable(selectedAsset)} onClick={() => startVoice("replace")}>{t("audio.playToVoice")}</Btn>
                </Tooltip>
                <Tooltip text={t("audio.overlayToVoiceHint")}>
                  <Btn disabled={busy || !outputName || unplayable(selectedAsset)} onClick={() => startVoice("overlay")}>{t("audio.overlayToVoice")}</Btn>
                </Tooltip>
              </div>
              <div className="flex items-center gap-3 text-[12.5px] text-[var(--meta)]">{t("audio.localOutput")}
                <div>
                  <Select value={deviceId} options={[{ id: "", label: t("audio.deviceUnselected") }, ...devices.map((device) => ({ id: device.id, label: device.name }))]}
                    onChange={changeDevice} width={200} ariaLabel={t("audio.localOutput")} />
                </div>
              </div>
              {preview && preview.state !== "idle" ? <div className="text-[12.5px] text-[var(--meta)]">
                {preview.state === "error" ? <p role="alert" className="m-0">{t("neptune.previewFailed")}</p> : null}
                {joinClauses([preview.name, t("s.metaPlayback", { v0: previewPlayed.toFixed(1), v1: previewLength.toFixed(1) })])}
                <div className="h-1.5 mt-2 rounded-full bg-[var(--line)] overflow-hidden"><div className="h-full bg-[var(--accent)]" style={{ width: `${progress}%` }} /></div>
              </div> : null}
              <div>
                <div className="text-[12.5px] text-[var(--meta)]">{t("audio.fixedNumber")}</div>
                <div className="mt-1 flex items-stretch gap-2">
                  <TextInput type="number" min="1" step="1" value={number} onChange={setNumber} aria-label={t("audio.fixedNumber")}
                    onBlur={saveNumber} onKeyDown={blurOnEnter} disabled={busy} className="w-[120px]" />
                  <Tooltip text={previewLabel} triggerClassName="flex">
                    <Btn ariaLabel={previewLabel} disabled={busy || unplayable(selectedAsset)} onClick={togglePreview}>
                      <Icon name={previewPlaying ? "pause" : "play"} size={16} />
                    </Btn>
                  </Tooltip>
                  <Tooltip text={t("audio.stop")} triggerClassName="flex">
                    <Btn ariaLabel={t("audio.stop")} disabled={!previewActive} onClick={stopPreview}>
                      <Icon name="square" size={16} />
                    </Btn>
                  </Tooltip>
                  <Tooltip text={t("audio.loopByDefault")} triggerClassName="flex">
                    <Btn ariaLabel={t("audio.loopByDefault")} on={selected.looped} onClick={toggleLoop}>
                      <Icon name="cycle" size={16} />
                    </Btn>
                  </Tooltip>
                  <Tooltip text={t("audio.previewVolume")} triggerClassName="flex">
                    <Btn ariaLabel={t("audio.previewVolume")} on={Boolean(volumePop)}
                      onClick={(event) => setVolumePop(volumePop ? null : { anchor: anchorOf(event.currentTarget), trigger: event.currentTarget })}>
                      <Icon name={previewVolume > 0 ? "volume" : "volumeOff"} size={16} />
                    </Btn>
                  </Tooltip>
                  {volumePresence.mounted && volumePopShown ? (
                    <Popover anchor={volumePopShown.anchor} trigger={volumePopShown.trigger} leaving={!volumePop}
                      label={t("audio.previewVolume")} onClose={() => setVolumePop(null)}>
                      <div className="w-[220px] px-3 py-2">
                        <Slider value={Math.round(previewVolume * 100)} min={0} max={100} step={1}
                          ariaLabel={t("audio.previewVolume")} onChange={changePreviewVolume} />
                      </div>
                    </Popover>
                  ) : null}
                </div>
              </div>
              {waveform.duration > 0 ? <WaveformRange duration={waveform.duration} peaks={waveform.peaks}
                start={Number.isFinite(Number(clipStart)) ? Number(clipStart) : 0}
                end={clipEnd.trim() && Number.isFinite(Number(clipEnd)) ? Number(clipEnd) : waveform.duration}
                disabled={busy} label={t("neptune.waveform")}
                onRangeChange={(start, end) => {
                  setClipStart(String(Math.min(start, waveform.duration, Number(start.toFixed(2)))));
                  setClipEnd(String(Math.min(end, waveform.duration, Number(end.toFixed(2)))));
                }} /> : null}
              {waveform.duration > 0 ? <p className="text-[12.5px] text-[var(--meta)] m-0">{t("neptune.waveformHint")}</p> : null}
              {waveform.loading ? <p className="text-[12.5px] text-[var(--meta)] m-0">{t("neptune.waveformLoading")}</p> : null}
              {waveform.error ? <p className="text-[12.5px] text-[var(--meta)] m-0">{t("neptune.waveformFailed")}</p> : null}
              <div className="grid grid-cols-2 gap-2">
                <label className="text-[12.5px] text-[var(--meta)]">{t("audio.startSeconds")}
                  <TextInput type="number" min="0" step="0.01" value={clipStart} onChange={setClipStart} className="block mt-1" />
                </label>
                <label className="text-[12.5px] text-[var(--meta)]">{t("audio.endSeconds")}
                  <TextInput type="number" min="0" step="0.01" value={clipEnd} onChange={setClipEnd} className="block mt-1" />
                </label>
              </div>
              <Fold label={t("audio.clipSection")}>
                <div className="flex items-end gap-2 flex-wrap">
                  <label className="text-[12.5px] text-[var(--meta)] flex-1 min-w-[140px]">{t("audio.clipName")}
                    <TextInput value={clipName} onChange={setClipName} className="block mt-1" />
                  </label>
                  <Btn disabled={busy} onClick={addClip}>{t("audio.addClip")}</Btn>
                </div>
                <div className="flex gap-2 flex-wrap">
                  <Btn disabled={busy} onClick={applyRange}>{t("audio.applyRange")}</Btn>
                  <Btn disabled={busy || selectedAsset.available === false} onClick={exportClip}>{t("audio.exportWav")}</Btn>
                  {exportBusy ? <Btn onClick={() => void invoke("audio_library_export_cancel")}>{t("audio.cancelExport")}</Btn> : null}
                </div>
              </Fold>
              <Fold label={t("audio.hotkeySection")}>
                <AudioHotkeyEditor key={selected.id} entryId={selected.id} entries={library.entries} title="" />
              </Fold>
              {sourceId ? <div>
                {selectedExcluded
                  ? <Btn disabled={busy} onClick={() => void run(async () => { acceptLibrary(await invoke<Library>("audio_library_restore", { sourceId, path: selectedAsset.origin })); })}>{t("audio.restore")}</Btn>
                  : <Btn disabled={busy} onClick={() => void run(async () => { acceptLibrary(await invoke<Library>("audio_library_exclude", { sourceId, assetId: selectedAsset.id })); })}>{t("audio.exclude")}</Btn>}
              </div> : null}
            </div> : null}
          </Curtain>
        </aside>
      </div>

      {/* 底部的语音输出栏：输出设备、总音量，以及正在输出到语音的每一段，每段一行。
          贴着 Dock 放，像是 Dock 往上多出的一层；只在这一页有。 */}
      <section aria-label={t("audio.voiceOutput")} className="mt-1.5 flex-none flex flex-col px-2 pt-1.5 pb-3">
        {voiceInstances.length > 0 ? <div className="max-h-[112px] mb-2 overflow-y-auto overscroll-contain flex flex-col gap-1" aria-label={t("audio.activePlayback")}>
          {voiceInstances.map((instance) => <div key={instance.instance_id}
            className="rise flex items-center gap-2.5 text-[12.5px] text-[var(--meta)]">
            <span aria-hidden className="flex-none flex items-end gap-[2px] h-3 w-3">{[0, 1, 2].map((i) => <span key={i} className={`${instance.state === "paused" ? "" : "eq-bar"} w-[2px] h-[3px] rounded-full bg-[var(--accent)]`} style={{ animationDelay: `${i * 0.18}s` }} />)}</span>
            <span className="w-[160px] flex-none truncate text-[12.5px] text-[var(--ink)]" title={instance.name}>{instance.name}</span>
            <div className="flex-1 min-w-[120px]">
              <SeekBar label={instance.name}
                position={instance.played_frames / Math.max(1, instance.sample_rate)}
                length={instance.length_frames / Math.max(1, instance.sample_rate)}
                onSeek={(seconds) => seekVoice(instance.instance_id, seconds)} />
            </div>
            <span className="flex-none tabular-nums text-right whitespace-nowrap">
              <SliderValue value={instance.played_frames / Math.max(1, instance.sample_rate)} min={0}
                max={instance.length_frames / Math.max(1, instance.sample_rate)} step={0.1}
                onChange={(seconds) => seekVoice(instance.instance_id, seconds)} format={(seconds) => t("s.0cc05a38ad", { v0: seconds.toFixed(1) })}
                ariaLabel={instance.name} disabled={!(instance.length_frames > 0)} className="tabular-nums" />
              {t("audio.totalSeconds", { v0: (instance.length_frames / Math.max(1, instance.sample_rate)).toFixed(1) })}
            </span>
            <Btn onClick={() => void invoke<VoicePlaybackStatus>("audio_voice_pause", {
              paused: instance.state !== "paused", instanceId: instance.instance_id,
            }).catch((cause) => setError(errorWithTitle(cause, "audio.operationFailed", "other")))}>{t(instance.state === "paused" ? "audio.resume" : "audio.pause")}</Btn>
            <Btn onClick={() => void invoke<VoicePlaybackStatus>("audio_voice_replay", {
              instanceId: instance.instance_id,
            }).then(setVoice).catch((cause) => setError(errorWithTitle(cause, String(cause).includes("audio_playback_cancelled")
              ? "audio.playbackCancelled" : "audio.operationFailed", "other")))}>{t("audio.replay")}</Btn>
            <Btn on={instance.looping} onClick={() => void invoke<VoicePlaybackStatus>("audio_voice_loop", {
              instanceId: instance.instance_id, looping: !instance.looping,
            }).then(setVoice).catch((cause) => setError(errorWithTitle(cause, "audio.operationFailed", "other")))}>{t("audio.loop")}</Btn>
            <Btn onClick={() => void invoke<VoicePlaybackStatus>("audio_voice_stop_instance", {
              instanceId: instance.instance_id,
            }).then(setVoice).catch((cause) => setError(errorWithTitle(cause, "audio.operationFailed", "other")))}>{t("audio.stop")}</Btn>
          </div>)}
        </div> : null}
        <div className="flex-none flex items-center gap-x-4 gap-y-2 flex-wrap">
          <div className="flex items-center gap-1.5 text-[12.5px] text-[var(--meta)] min-w-0">
            <span className="flex-none inline-flex items-center gap-1">{t("audio.voiceDevice")}<HelpMark title={t("audio.voiceOutputNote")} /></span>
            <span className="min-w-0 max-w-[240px] truncate text-[12.5px] text-[var(--ink)]" title={outputName || undefined}>{outputName || t("audio.noVoiceDevice")}</span>
            {onOpenDeviceSettings ? <Btn onClick={onOpenDeviceSettings}>{t("audio.changeVoiceDevice")}</Btn> : null}
          </div>
          <div className="flex items-center gap-2 text-[12.5px] text-[var(--meta)] min-w-[240px] flex-1 max-w-[360px]">
            <span className="flex-none whitespace-nowrap">{t("audio.masterVolume")}</span>
            <div className="flex-1">
              <Slider
                value={volume.muted ? 0 : Math.round(volume.volume * 100)}
                min={0} max={100} step={1}
                onChange={(v) => changeVolume("audio_voice_volume_set", { volume: v / 100 })}
              />
            </div>
            <Tooltip text={t(volume.muted ? "audio.unmute" : "audio.mute")} triggerClassName="flex">
              <Btn ariaLabel={t(volume.muted ? "audio.unmute" : "audio.mute")} on={volume.muted} onClick={() => changeVolume("audio_voice_volume_toggle")}>
                <Icon name={volume.muted ? "volumeOff" : "volume"} size={16} />
              </Btn>
            </Tooltip>
          </div>
          <Toggle
            look="compact"
            checked={monitor}
            onChange={(enabled) => { void invoke<boolean>("audio_voice_monitor_set", { enabled })
              .then(setMonitor).catch((cause) => setError(errorWithTitle(cause, "audio.operationFailed", "other"))); }}
            label={t("audio.monitorMusic")}
          />
          <span className="ml-auto">
            <Btn disabled={voiceInstances.length === 0 && !voicePreparing} onClick={() => void invoke<VoicePlaybackStatus>("audio_voice_stop").then((status) => {
              setVoice(status);
              setVoiceInstances([]);
            }).catch((cause) => setError(errorWithTitle(cause, "audio.operationFailed", "other")))}>{t("audio.stopAll")}</Btn>
          </span>
        </div>
        {voice?.state === "error" ? <p role="alert" className="flex-none text-[12.5px] text-[var(--danger-text)] mt-2 mb-0">{t("audio.voicePlaybackFailed")}</p> : null}
      </section>
      </div>

      {/* 来源行的「⋯」/右键菜单。菜单项绑定 srcMenu.source —— 被点开的那一条，
          刷新/重新定位/移除都发它的稳定 ID，与左侧当前筛选无关。
          执行与 Esc 收菜单才把焦点还给行尾 ⋯；Tab 离开保持焦点走向。 */}
      <Leave>{srcMenu ? <MoreMenuPopup id="audio-source-menu" anchor={srcMenu.anchor} align={srcMenu.align} onClose={(reason) => {
        menuRestore.current = reason !== "tab";
        setSrcMenu(null);
      }} items={[
        { label: t("audio.refresh"), disabled: busy, action: () => void run(async () => {
          setScanned(0);
          setScanActive(true);
          try { acceptLibrary(await invoke<Library>("audio_library_refresh", { sourceId: srcMenu.source.id })); }
          finally { setScanActive(false); }
        }) },
        ...(srcMenu.source.mode === "reference" ? [{
          label: t("audio.relinkSource"), disabled: busy,
          action: () => relink(srcMenu.source.kind, "source", srcMenu.source.id),
        }] : []),
        { label: t("audio.removeSource"), danger: true, disabled: busy, action: () => void run(async () => {
          if (!(await askConfirm(t("audio.removeConfirm")))) return;
          acceptLibrary(await invoke<Library>("audio_library_remove_source", { sourceId: srcMenu.source.id }));
          if (sourceId === srcMenu.source.id) { setSourceId(""); setSelectedId(""); }
        }) },
      ]} /> : null}</Leave>
    </PagePad>
  );
}

/** 左栏的一个来源：名称与条目数；行尾「⋯」/行上右键开来源菜单。选中的底色略深。 */
/** A section of the edit panel that starts folded. */
function Fold({ label, children }: { label: string; children: ReactNode }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return <div>
    <button type="button" aria-expanded={open} onClick={() => setOpen((value) => !value)}
      className="w-full text-left border-0 bg-[var(--surface)] rounded-[var(--rs)] px-3 py-2 cursor-pointer flex justify-between items-center">
      <span className="text-[13px] text-[var(--ink)]">{label}</span>
      <span className="text-[12.5px] text-[var(--meta)]">{open ? t("s.5d5815647c") : t("s.b0e24833f7")}</span>
    </button>
    <Collapse open={open}>
      <div className="pt-3 space-y-3">{children}</div>
    </Collapse>
  </div>;
}

function SourceBtn({ on, label, title, count, onClick, menuLabel, menuOpen, onMenu, onContextMenu }: {
  on: boolean;
  label: string;
  title?: string;
  count: number;
  onClick: () => void;
  /** 传了才挂行尾 ⋯ 与右键（「全部音频」没有来源可管）。 */
  menuLabel?: string;
  /** 这一行的菜单正开着：aria-expanded 用，也让 ⋯ 常显不被 hover 收回。 */
  menuOpen?: boolean;
  onMenu?: (e: MouseEvent<HTMLButtonElement>) => void;
  onContextMenu?: (e: MouseEvent<HTMLElement>, row: HTMLElement) => void;
}) {
  const row = useRef<HTMLDivElement>(null);
  return (
    <div ref={row} className="group relative"
      onContextMenu={onContextMenu ? (e) => {
        e.preventDefault();
        e.stopPropagation();
        onContextMenu(e, row.current ?? e.currentTarget);
      } : undefined}>
      <button type="button" onClick={onClick} aria-pressed={on} aria-label={title}
        className={`w-full flex items-center gap-2 px-2.5 py-1.5 ${onMenu ? "pr-7" : ""} rounded-[var(--rs)] border-0 cursor-pointer text-left text-[13px] transition-colors ${on ? "bg-[color-mix(in_srgb,var(--ink)_7%,transparent)] text-[var(--ink)] font-medium" : "bg-transparent text-[var(--ink-muted)] hover:text-[var(--ink)] hover:bg-[color-mix(in_srgb,var(--ink)_4%,transparent)]"}`}>
        <span className="min-w-0 truncate" title={title}>{label}</span>
        <span className={`flex-none text-[11.5px] text-[var(--meta)] tabular-nums font-normal ${onMenu ? "" : "ml-auto"}`}>{count}</span>
      </button>
      {onMenu ? <button type="button" data-source-menu aria-label={menuLabel} aria-haspopup="menu"
        aria-expanded={menuOpen ?? false} aria-controls={menuOpen ? "audio-source-menu" : undefined}
        onClick={onMenu}
        className={`absolute right-0.5 top-1/2 -translate-y-1/2 w-6 h-6 grid place-items-center rounded-[var(--rs)] border-0 cursor-pointer text-[13px] leading-none bg-transparent hover:text-[var(--ink)] focus-visible:outline-2 focus-visible:outline-[var(--accent)] focus-visible:outline-offset-[-1px] ${menuOpen ? "opacity-100 text-[var(--accent-text)]" : "opacity-0 text-[var(--meta)]"} group-hover:opacity-100 group-focus-within:opacity-100 transition-[opacity,color]`}>
        ⋯
      </button> : null}
    </div>
  );
}
