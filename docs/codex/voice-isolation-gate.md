# 任务卡：「仅本人声音」加说话人确认门限（Neptune 分支）

## 背景（已实测）

真机联调发现：VoxLock 只在本人刚说完话时压低旁人；本人停顿后旁人再说话，或只有旁人说话时，输出基本不变。原版 VoxLock 代码结果相同。见 `docs/voice-isolation-v1.md`「真机联调」一节、`docs/research/voice-isolation-v2.md`。

我用 3D-Speaker CAM++（Apache-2.0）做了离线原型：对 VoxLock 的输出每 0.25 秒算一次「最近 1 秒有声部分」的声纹，与样本声纹的余弦相似度低于 0.5 就整块静音，确认通过后保持打开 0.5 秒。同一组日语年轻女声素材上的结果（输出相对输入的能量变化）：

| 段落 | 只有 VoxLock | 加门限 |
| --- | --- | --- |
| 本人 | +0.7 dB | +0.3 dB |
| 本人停顿后，旁人在房间里说话 | +0.5 dB | -90.8 dB |
| 旁人离麦克风同样近、无混响 | +0.7 dB | -20.8 dB |
| 两人同时说话 | +0.3 dB | -0.6 dB |

代价：本人开口后约 0.75 秒才放行。Personal VAD 2.0 已实测，分不出这几个声音，不用。

## 模型

- 文件：`assets/voice_isolation/speaker.onnx`（已放在本机，不进 Git，sha256 `53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b`）。来源 sherpa-onnx 的 `3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx`，原模型 ModelScope `iic/speech_campplus_sv_zh_en_16k-common_advanced`，Apache-2.0。
- 输入 `x` [N, T, 80]，输出 `embedding` [N, 192]。
- 特征：16 kHz、样本范围 [-1, 1]，`torchaudio.compliance.kaldi.fbank(wave[None], num_mel_bins=80, sample_frequency=16000, dither=0.0)`，再减去整段的帧均值（`f - f.mean(0)`），加 batch 维。输出做 L2 归一化。
- 原型脚本可参考（只读）：`C:\Users\Ka251\AppData\Local\Temp\claude\23bade64f6b3871a\35181117-4619-45a3-a429-ffaee1e93843\scratchpad\live\gate_sim.py`。

## 要做的事

1. `tools/voice_isolation.py`
   - `models_ready()` 把 `speaker.onnx` 加入必需文件。
   - 新增 `SpeakerGate`：构造时用完整样本（`load_sample` 之前的整段 16 kHz 音频，不只是挑出的 3 秒）算出参考声纹；`feed(y16)` 接收 VoxLock 本块输出，维护最近 1 秒缓冲，按 10 ms 帧取能量高于 -45 dBFS 的帧，累计不少于 0.3 秒时算相似度；返回本块是否放行。参数做成模块常量：窗口 1.0 秒、阈值 0.5、保持 0.5 秒、最短有声 0.3 秒、帧能量门 -45 dBFS。
   - ONNX 会话与 VoxLock 共用加载方式（CPU、线程数与现有一致）。
2. `BlockFeeder` 或 `realtime_block.py` 中调用 VoxLock 之后接入门限：门限关闭时，本块按现有「提取结果整块无声」的路径处理（跳过显卡、记账一致）；打开时行为不变。
3. `gui_v1.py` 的 `_worker_prepare_voice_iso`：在工作线程里构造门限，失败时与模型缺失同样处理（`model_missing`）。音频线程只用已就绪的实例。重新录制样本（`voice_iso_reload`）时一并重建参考声纹。
4. `app/src-tauri/src/voice_iso.rs` 的 `MODEL_FILES` 加入 `speaker.onnx`。
5. 测试 `tests/test_voice_isolation.py`：门限的单元测试（打桩 ONNX 会话，验证阈值、保持、最短有声、静音块不计算）；接入后「门限关闭时走无声路径」的测试。现有测试全部保持通过。
6. 在 `docs/voice-isolation-v1.md` 的「实现」表中补一行说明门限（模型、参数、延迟代价），并更新许可说明（`assets/voice_isolation/NOTICE` 或 `ATTRIBUTION` 中加入 3D-Speaker CAM++ 的 Apache-2.0 署名）。

## 不做的事

- 不改界面和文案。
- 不改附加资源清单和 ModelScope 上传（我来做）。
- 不新增配置项给用户调参数。

## 完成标准

- `Runtime\python.exe -m unittest discover -s tests -p "test_voice_isolation.py"` 全部通过。
- 每块额外耗时写进完成说明（本机实测）。
- 在本卡末尾写「完成说明」：改了哪些函数、测试结果、实测耗时。

## 完成说明

已按本卡接入 CAM++ 说话人确认门限。保留 `Neptune` 分支及原有 HEAD `b8729ee7`，未提交、未下载或上传文件、未安装依赖。未修改界面、界面文案、用户配置项或附加资源清单。

### 修改内容

| 文件 | 函数或位置 | 作用 |
| --- | --- | --- |
| `tools/voice_isolation.py` | `models_ready` | 必需文件加入 `speaker.onnx`。本机文件 SHA-256 已核对，与本卡一致。 |
| 同上 | `load_sample(path, full=True)` | 返回完整的 16 kHz 单声道 float32 录音，保留至少 3 秒的验证；省略 `full` 时维持原来选取最响 3 秒的行为。VoxLock 的 `Isolator` 仍自行选择 3 秒，CAM++ 使用完整录音。 |
| 同上 | `_session`、`_sessions` | 三个模型共用会话加载函数和缓存；均使用 CPUExecutionProvider、两线程、关闭自旋。 |
| 同上 | `SpeakerGate.__init__`、`_embedding` | 在工作线程用完整录音注册声纹；按卡指定的 Kaldi fbank 参数提取 80 维特征，减去整段帧均值，运行 CAM++ 并做 L2 归一化。 |
| 同上 | `SpeakerGate._voiced`、`feed`、`reset` | 最近 1 秒窗口，10 ms 帧，严格高于 -45 dBFS 的帧累计至少 0.3 秒才计算相似度；相似度达到 0.5 后放行并保持 0.5 秒。保持按样本数计时，静音块不推理、不延长保持。重置只清空历史和保持，不重复注册。参数均为模块常量。 |
| 同上 | `BlockFeeder.__init__`、`feed`、`reset` | 在 VoxLock 的定长输出之后应用门限；关闭时当前整块清零，仍持续推进提取器和 FIFO；门限异常沿用原有整块静音及单次日志处理。重置同时清空门限历史。 |
| `gui_v1.py` | `_worker_prepare_voice_iso` | 读取完整样本，在 worker 线程建立 `SpeakerGate`；成功后才发布 feeder。初始化失败报告 `model_missing`；`voice_iso_reload` 同时重建参考声纹。 |
| `tools/realtime_block.py` | `OfflineStream.__init__` | 离线流也使用完整样本建立同一门限，保持与实时链路一致。门限关闭后的 RVC 跳过与音高/SOLA 记账复用现有 `process_block`，未重写静音分支。 |
| `app/src-tauri/src/voice_iso.rs` | `MODEL_FILES` | 加入 `speaker.onnx`。Rust 文件仅改这一处常量。 |
| `tests/test_voice_isolation.py` | 新增 `SpeakerGateTests`，扩充 feeder、样本、worker 与实时接入测试 | 打桩 ONNX，验证完整样本注册、特征均值与归一化、阈值边界、最短有声、帧能量门、保持时间、静音免推理、窗口过期、重置、异常静音，以及关闭门限后不调用 RVC 并维持记账。 |
| `docs/voice-isolation-v1.md`、`assets/voice_isolation/ATTRIBUTION` | 实现表、许可说明、署名 | 补充 CAM++ 模型来源、固定参数、开口等待代价和 Apache-2.0 署名，明确历史联调结论不代表新增门限已完成真机验收。 |

### 测试结果

- 本卡指定命令通过：`Runtime\python.exe -m unittest discover -s tests -p "test_voice_isolation.py"`，**29 项通过，0 项跳过**，耗时 10.962 秒。包含全部原有测试和 11 项新增测试；真实模型离线流确实创建了 `SpeakerGate`。
- 原实时链路回归：`Runtime\python.exe -m unittest discover -s tests -p "test_realtime_block.py"`，**2 项通过**，耗时 4.519 秒。
- `rustfmt --check app/src-tauri/src/voice_iso.rs`、Python 语法检查和 `git diff --check` 通过。未运行整个 Tauri 构建或真实声卡联调。
- `speaker.onnx` 仍被 `.gitignore` 排除，文件哈希为 `53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b`。

测试前为当前验证进程设置以下环境变量；未修改 Runtime、录音或产品配置：

```powershell
$env:NUMBA_CACHE_DIR = Join-Path $env:TEMP 'rvc-voice-isolation-v1'
New-Item -ItemType Directory -Force $env:NUMBA_CACHE_DIR | Out-Null
$env:OMP_NUM_THREADS = '4'
$env:VOICE_ISOLATION_TEST_AUDIO_DIR = 'C:/Users/Ka251/AppData/Local/Temp/claude/23bade64f6b3871a/35181117-4619-45a3-a429-ffaee1e93843/scratchpad/tse/src'
.\Runtime\python.exe -m unittest discover -s tests -p "test_voice_isolation.py"
.\Runtime\python.exe -m unittest discover -s tests -p "test_realtime_block.py"
```

`NUMBA_CACHE_DIR` 避免当前测试账号写入既有不可写缓存；`OMP_NUM_THREADS=4` 与 GUI 启动设置一致。音频目录使原有 David/Zira 真实模型测试实际执行。

### 每块额外耗时

本机 Runtime Python 3.9.13、onnxruntime 1.15.1；CAM++ 使用 CPU 两线程，PyTorch 特征提取四线程。使用本卡同一临时目录 `scratchpad/live/` 下的 `enroll.wav`（完整 7 秒注册）和 `test.wav`（24 秒，包含本人、停顿、旁人、重叠说话）。先运行 VoxLock 和定长 FIFO，再单独计时 `SpeakerGate.feed`，共 96 个 250 ms 音频块；最终计时轮未同时运行测试套件。

| 块类型 | 数量 | 平均额外耗时 | P95 | 最大值 |
| --- | ---: | ---: | ---: | ---: |
| 全部块 | 96 | **6.057 ms** | 15.637 ms | 19.275 ms |
| 实际执行声纹推理 | 46 | **12.563 ms** | 18.324 ms | 19.275 ms |
| 静音或有声不足，跳过声纹推理 | 50 | **0.072 ms** | 0.095 ms | 0.150 ms |

计时包括滑动窗口、能量筛选、fbank、ONNX 和门限判断，不含会话加载、首次注册、VoxLock、RVC 或声卡传输。以上是计算耗时，不是开口放行等待。

本轮素材的输入在 0.26 秒首次出现高于 -45 dBFS 的帧，门限在 1.75–2.00 秒这一块首次放行。因此本卡背景中的约 0.75 秒仅是原型特定素材的结果，不是实现保证的固定等待时间。本轮使用完整 7 秒注册素材，未调整本卡的阈值、窗口、保持或最短有声参数；真实录音及声卡的联合复验仍待完成。

## 第二轮：缩短开口放行时间

### 实测原因（Claude，`test.wav` 逐块）

1. 新开的流里，本人开口后约 0.75 秒内 VoxLock 输出大部分被压低（每块有声仅 0.01 到 0.08 秒），门限凑不够 0.3 秒有声，无法计算。
2. 凑够之后，0.3 到 0.6 秒有声片段的相似度偏低（0.37 到 0.46），约 0.8 秒有声后才超过 0.5。

同一素材上改用麦克风输入（降采样后、VoxLock 之前的 16 kHz 音频）算相似度：本人段 0.50 秒这一块即为 0.54，0.75 秒为 0.57；旁人段（8 到 13 秒）输入最高 0.50，输出最高 0.54（10.75 秒，现有实现已在此块放行）。即取两者较大值不增加误放行，开口放行由约 2.0 秒提前到约 0.75 秒。

### 要做的事

1. `SpeakerGate.feed(y16, x16=None)`：另维护一份输入的最近 1 秒缓冲（规则与输出缓冲相同：同窗口、同帧能量门、同最短有声）。先按现有逻辑算输出相似度；只有输出未达阈值（或有声不足、本块输出无声）且本块输入有声时，才再算输入相似度。本块相似度取两者中已计算者的最大值，`self.similarity` 记录该值。输入为 `None` 时行为与现在完全一致。
2. `BlockFeeder.feed` 把本块送进 VoxLock 的输入同时传给门限。注意输入与输出的长度可能不同（FIFO/定长），各自按自己的长度维护缓冲，保持按样本数计时的逻辑以输出为准。
3. 离线流 `OfflineStream` 同步。
4. 测试：输入相似度达阈值而输出未达时放行；输出已达阈值时不计算输入（打桩计数）；输入为 None 时与旧行为一致；重置清空两份缓冲。现有测试全部通过。
5. 用同一 `enroll.wav`、`test.wav` 复测：首次放行时刻、旁人段（8 到 13 秒）放行块数、两人同时说话段（16 到 21 秒）放行比例，以及每块平均与 P95 额外耗时。写进本卡末尾「第二轮完成说明」。

不改阈值、窗口、保持时间等常量，不改界面和文案，不提交。

## 第二轮完成说明

已按第二轮要求完成。保留 `Neptune` 分支，未切换分支、未提交；未调整阈值、窗口、帧能量门、最短有声或保持时间，未修改界面和界面文案。

### 修改内容

- `SpeakerGate.feed(y16, x16=None)` 新增独立输入缓冲，两路各按自己的样本长度维护最近 1 秒。输出优先；输出相似度未达阈值、有声不足或本块输出静音时，仅在当前输入有声且输入窗口累计至少 0.3 秒有声的情况下计算输入相似度。`similarity` 保存本块已计算值中的最大值。
- 保持时间仍按输出样本数计时；`x16=None` 保持原行为。`reset` 清空两份缓冲、相似度和保持状态，保留参考声纹，不重复注册。
- `BlockFeeder.feed` 将送入 VoxLock 的同一份 16 kHz 输入传给门限；放行后仍输出 VoxLock 经 FIFO 定长处理的音频。`OfflineStream` 已复用该 `BlockFeeder`，因此同步应用第二轮逻辑，新增测试验证离线构造后的实际接线。
- `tests/test_voice_isolation.py` 新增 9 项测试，覆盖输入补充放行、输出达到阈值时跳过输入推理但继续维护输入历史、相似度取最大值、输出无声或不足、输入能量和窗口规则、`None` 兼容、双缓冲重置、不同长度下的保持计时和离线接线；原 feeder 测试增加输入透传断言。同步更新 `docs/voice-isolation-v1.md` 的技术实现说明。

### 测试结果

沿用上一轮列出的验证环境变量与 Runtime：

- `Runtime\python.exe -m unittest discover -s tests -p "test_voice_isolation.py"`：**38 项通过，0 项跳过**，耗时 14.351 秒，包含原有全部 29 项及真实本地模型测试。
- `Runtime\python.exe -m unittest discover -s tests -p "test_realtime_block.py"`：**2 项通过**，耗时 4.308 秒。
- 相关 Python 文件语法检查及 `git diff --check` 通过。

### 同素材复测

使用同一 `scratchpad/live/enroll.wav`（完整 7 秒注册）和 `test.wav`（24 秒），降采样至 16 kHz，以 250 ms 一块连续处理，共 96 块。VoxLock 和 FIFO 连续运行一次，保存每块输入及未门控输出；随后分别以 `feed(y16)` 和 `feed(y16, x16)` 串行运行两套独立门限，确保比较使用相同音频。FIFO 欠载为 0。CAM++ 使用 CPU 两线程，PyTorch 特征提取四线程，onnxruntime 1.15.1；计时期间未运行测试套件。

时间以 `test.wav` 起点为 0；放行时刻按该音频块收齐时计算。旁人段取 `[8, 13)` 秒，重叠说话段取 `[16, 21)` 秒，各 20 块；放行块数包含保持期间返回 `True` 的块。

| 指标 | 仅输出门限基线 | 第二轮：输出优先、输入补充 |
| --- | ---: | ---: |
| 首次放行块 | 1.75–2.00 秒 | **0.50–0.75 秒** |
| 首次放行时刻 | 2.00 秒 | **0.75 秒** |
| 首次放行相似度 | 0.563785 | 0.537849 |
| 旁人段放行块数 | 0 / 20 | **0 / 20** |
| 两人同时说话段放行比例 | 16 / 20（80%） | **16 / 20（80%）** |
| 每块平均额外耗时 | 5.444 ms | **8.404 ms** |
| 每块 P95 额外耗时 | 13.015 ms | **23.782 ms** |
| 每块最大额外耗时 | 13.831 ms | 27.133 ms |

本素材首次放行提前 1.25 秒；旁人段与重叠说话段的放行块数未增加。额外耗时为全部 96 块的 `SpeakerGate.feed` 耗时，包含双缓冲、能量筛选、fbank、ONNX 和门限判断，不含模型加载、参考声纹注册、VoxLock、RVC 或声卡传输。以上为本机离线复测，未进行新的声卡联调。
