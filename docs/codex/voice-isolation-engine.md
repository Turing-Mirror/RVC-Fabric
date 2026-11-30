# 任务卡：「仅本人声音」引擎部分（Neptune 分支）

## 目标

实时变声链路新增一个开关 `voice_iso`（布尔，默认 false）。开启后，用 VoxLock 目标说话人提取模型，只把使用者本人的声音送进变声；旁人的说话声被去掉；本人不说话时，旁人的声音不触发变声。界面、录音、Rust 配置由 Claude 做，**你只做引擎（Python）部分**。

当前分支是 `Neptune`。不要切换分支，不要提交，不要改 `app/` 下的任何文件。

## 已知事实（已实测）

- 模型文件已放在 `assets/voice_isolation/enroll.onnx` 与 `assets/voice_isolation/chunk_int8.onnx`（来自 https://huggingface.co/arbazsiddiqui/voxlock 的 `onnx/v2/`，修订号 `2413b292bc2c337bfc19a9802aaf3e011e68e9c4`，Apache-2.0）。
- Runtime 里的 onnxruntime 1.15.1 能加载这两个模型。创建 `InferenceSession` 时**必须**写 `providers=["CPUExecutionProvider"]`（该版本有 CUDA/TensorRT 提供者，不写会报错；CUDA 在这台机器上创建失败，只用 CPU）。`SessionOptions.intra_op_num_threads = 2`，并加 `so.add_session_config_entry("session.intra_op.allow_spinning", "0")`。实测 2 线程处理 0.25 秒音频约 68 ms。
- 输入输出：
  - `enroll.onnx`：输入 `enroll` [1, 48000] float32（16 kHz、恰好 3 秒）；输出 `enroll_n` [257, 376]、`k` [32, 2, 64, 298]、`v` [32, 2, 298, 64]。
  - `chunk_int8.onnx`：输入 `wav` [1, S]、`enroll_n`、`k`、`v`、`h` [6, 32, 256]、`c` [6, 32, 256]；输出 `frames` [1, K, 512]、`h_out`、`c_out`。
- 参考实现（Apache-2.0）在 `<会话临时目录>/voxlock-src/core.py`。照它的 `Stream` 类移植流式逻辑：常量 `SR=16000, HOP=128, NFFT=512, PAD=256`，`WIN2` 为平方汉宁窗，`GAIN=-0.5`；`fit_sample` / `loud_sample` 取样本里最响的 3 秒。新文件头部注明移植自 VoxLock（Apache-2.0）及原仓库地址。
- 已知模型行为：LSTM 状态从零开始、且一开始就有人说话时，可能把本人误判为背景。所以创建流以后，先把样本本身推一遍、再推 0.2 秒静音，丢掉这部分输出，然后调用一次 `flush()` 再开始处理真实输入（flush 会重置重叠相加状态、保留 LSTM 状态）。

## 要做的事

### 1. 新文件 `tools/voice_isolation.py`

- `MODEL_DIR = ROOT / "assets" / "voice_isolation"`；`sample_path()` 返回 `User_Data/voice_isolation/sample.wav`（用户数据目录的判定与 `app/src-tauri/src/paths.rs` 的 `user_data` 一致：`User_Data` 存在、或 `UserData` 不存在时用 `User_Data`，否则用 `UserData`）。
- `models_ready() -> bool`、`load_sample(path) -> np.ndarray`（任意格式读成 16 kHz 单声道 float32，用 Runtime 里已有的 soundfile / librosa；不足 3 秒抛出 `ValueError`）。
- `class Isolator`：
  - `__init__(sample_16k)`：建两个会话（可做模块级缓存，避免每次开关重复加载），跑 enroll，按上面的方法预热。
  - `push(x16: np.ndarray) -> np.ndarray`：流式，输出量随帧对齐浮动。
  - `reset()`：用同一个样本重新建流并预热。
- `class BlockFeeder`：把可变长度输出变成**每块恰好 `n` 个样本**：内部 FIFO 预先放 `DELAY = 512` 个零（覆盖 384 的算法延迟和 128 的帧对齐抖动）；`feed(x16) -> np.ndarray(len=len(x16))`，不足时补零（理论上不会发生，发生时计数）。
- 任何异常都不能往外抛到音频线程：`feed` 出错时返回等长全零（**宁可静音，不能漏出旁人声音**），并只记录一次日志。

### 2. `tools/realtime_block.py`

- `build_stream(s)`：额外建
  - `s.iso_res`：与 `s.input_wav_res` 同形状、同设备的零张量（提取后的 16 kHz 环形缓冲）；
  - `s.iso_dev`：与 `s.input_wav` 同形状的零张量（提取后的设备采样率环形缓冲）；
  - `s.resampler_up = tat.Resample(16000, samplerate)`；
  - `s.iso_gate_hist = np.zeros(480, float32)`；
  - 若 `s.iso`（`BlockFeeder` 或 None，由外部设置）存在则调用其 `reset()`。
- 新函数 `_iso_feed(s) -> float`，在 `input_wav_res` 本块更新**之后**调用，返回本块提取结果的峰值：
  1. 取已定稿的 16 kHz 段 `x = s.input_wav_res[-(B + 160):-160]`（`B = s.block_frame_16k`；最后 160 个样本下一块还会被重写，不能送进模型）。转成 numpy 后 `y = s.iso.feed(x)`。
  2. 门限：沿用用户的「响应阈值」`gui_config.threhold`（低于 -60 时按 -60）。对 `y` 每 160 个样本一帧，用 `iso_gate_hist`（前 480 个样本）加本帧组成 640 样本窗口算 RMS dB，低于阈值则把这一帧置零；更新 `iso_gate_hist`。
  3. `s.iso_res` 左移 `B` 并把 `y` 写到末尾。
  4. `s.iso_dev`：左移 `block_frame`，再写 `s.iso_dev[-(block_frame + zc):] = s.resampler_up(s.iso_res[-(B + 320):])[zc:]`（与现有降采样那一步对称：两个 10 ms 的上下文，丢掉前 zc 个、重写末尾 zc 个）。注意设备与长度，长度不等时截断或补零并写注释说明。
- `process_block`：只在 `iso_on = s.iso is not None and bool(getattr(s.gui_config, "voice_iso", False))` 时改变行为，关闭时**逐位不变**（`tests/test_realtime_block.py` 必须照样通过）。
  - 原有的静音分支（`peak < 2e-5`）：在 `return None` 之前，若 `iso_on`，先把 `input_wav_res` 的处理照旧做完，再调用 `_iso_feed(s)`，保持提取流连续。静音分支对 `fx` / `im` 模式不返回 None 的现有行为不要改。
  - 正常分支：降采样写完 `input_wav_res` 之后，若 `iso_on`，`iso_peak = _iso_feed(s)`；若 `s.function == "vc"` 且 `iso_peak < 2e-5`，执行与原静音分支相同的记账（`_pitch_skip_blocks += 1`、`sola_buffer.mul_(0.88)`）并返回 None。
  - 推理：`iso_on` 时 `feat16 = s.iso_res`，否则维持原样。
  - `fx` / `im` 模式：`iso_on` 时 `infer_wav = s.iso_dev[s.extra_frame:].clone()`。
  - 音量包络（`rms_mix_rate < 1`）：`iso_on` 时输入包络取 `s.iso_dev[s.extra_frame:]`。
  - 现有「来不及就跳过输入降噪」的逻辑保持，但**提取永远不跳过**。
- `_SETTING_KEYS` 加 `("voice_iso", "voice_iso", False, bool)`。
- `OfflineStream`：若 `settings.voice_iso` 为真且样本与模型可用，建 `BlockFeeder`，用于离线测试。

### 3. `gui_v1.py`

- `GUIConfig` 加 `voice_iso: bool = False`；`_values_from_config_file` 读 `voice_iso`。
- 启动流（`build_stream` 之前）与 `_worker_apply_hot` 收到 `voice_iso` 时：在 worker 线程里（不是音频线程）按需创建或丢弃 `self.iso`：开启且模型与样本都在 → 建 `BlockFeeder(Isolator(load_sample(...)), ...)`；缺模型或缺样本 → `self.iso = None`，并在状态里写 `voice_iso_error`，值为 `"model_missing"` 或 `"sample_missing"`，正常时为 null（通过现有的 `write_status` / `_worker_write_status` 写入）。
- 热推里新增 `voice_iso_reload`（真值）：样本重新录制后由界面推送，引擎重新读样本、重建 `Isolator`。
- 把 `voice_iso` 加入 Python 侧的热键列表（如果引擎有与 `app/src-tauri/src/config.rs` 的 `HOT_KEYS` 对应的列表；没有就不用加）。

### 4. 测试 `tests/test_voice_isolation.py`

- 模型缺失时跳过。
- `BlockFeeder` 每块输出长度恰好等于输入；连续 40 块后总延迟等于 512 个样本（用脉冲检验）。
- 用 `scratchpad/tse/src/` 下的音频（`david-*.wav` 为本人、`zira-*.wav` 为旁人，路径做成可选参数；找不到就跳过）合成「只有旁人」的 4 秒，经过 `Isolator` 后输出能量低于输入至少 6 dB；「只有本人」时能量差在 ±3 dB 内。
- `OfflineStream` 跑一遍 `voice_iso=True`（用 tests 里现有的假模型），不报错、输出长度正确。
- 运行：`Runtime\python.exe -m pytest tests/test_voice_isolation.py tests/test_realtime_block.py -q`，两者都要通过。

## 不做的事

- 不改 `app/`、不改 Rust、不改界面文字和翻译。
- 不下载任何文件，不安装依赖。
- 不提交。

## 完成标准

上面的测试通过；在本文件末尾追加「完成说明」一节：改了哪些文件、每个函数的作用、实测的每块耗时，以及任何偏离本卡的地方和理由。

## 完成说明

2026-12-01：引擎实现及任务测试完成。保持 `Neptune`，未提交、未切换分支、未下载文件、未安装依赖。本次只编辑以下五个文件；工作区中其他协作者的 `app/`、`.gitignore` 和研究文档改动均保留。

### 文件与函数

| 文件 | 函数或方法 | 作用 |
| --- | --- | --- |
| `tools/voice_isolation.py`（新增） | `sample_path`、`models_ready` | 按 Rust 的当前/旧版用户目录规则定位样本，检查两个本地模型文件。 |
| 同上 | `loud_sample`、`fit_sample` | 在前 30 秒中选最响的连续 3 秒，转换为单声道 float32，拒绝不足 3 秒或非有限值的样本。 |
| 同上 | `load_sample` | 用 soundfile 读入、合并声道，必要时由 librosa 解码或重采样，返回 16 kHz 的 3 秒样本。 |
| 同上 | `_sessions` | 缓存两个 ONNX 会话；固定使用 CPU、两条推理线程并关闭线程自旋，不下载模型。 |
| 同上 | `_Stream.__init__`、`_start` | 初始化独立的 LSTM 状态，以及帧缓存、反射填充和重叠相加状态。`_start` 保留 LSTM。 |
| 同上 | `_Stream._run`、`push`、`flush` | 按 VoxLock 的 128 样本步长运行模型，使用平方汉宁窗归一化重叠相加；`flush` 结束当前片段并保留 LSTM 状态。 |
| 同上 | `Isolator.__init__`、`reset`、`push` | 注册说话人；每次建流/重置先推样本及 0.2 秒静音，再 flush 并丢弃预热输出；随后处理真实输入。 |
| 同上 | `BlockFeeder.__init__`、`_clear`、`reset`、`feed` | FIFO 初始填 512 个零，每次返回与输入等长的 float32；欠载补零并记录次数及样本数；异常后整块静音，只记录一次日志，重置前保持静音。 |
| `tools/realtime_block.py` | `build_stream` | 建立两种采样率的提取缓冲、上采样器、480 样本门限历史，并在工作线程重置现有 feeder。 |
| 同上 | `_iso_feed` | 只提交末尾待重写的 160 样本之前的定稿段；执行 640 样本 RMS 门限；更新 16 kHz 和设备采样率缓冲；对上采样长度差异截断/补零。 |
| 同上 | `process_block` | 接入 VC、FX、IM 的提取结果及音量包络；静音与超时块也推进提取流；提取结果静音时跳过 RVC 并保留原有音高/SOLA 记账。关闭时走原处理路径。 |
| 同上 | `settings_from_config`、`OfflineStream.__init__` | 通过 `_SETTING_KEYS` 读取默认关闭的 `voice_iso`；离线启用时使用本地模型和样本建立相同提取链。 |
| `gui_v1.py` | `GUIConfig.__init__`、`GUI.__init__`、`set_values`、`_values_from_config_file` | 初始化、读取并应用 `voice_iso`、feeder 和错误状态。 |
| 同上 | `start_vc`、`_start_dsp_only` | 在 worker 启动阶段、`build_stream` 之前准备提取器；纯 DSP 也准备公共缓冲供热启用使用。 |
| 同上 | `audio_infer_dsp` | 输入等待结束后检查开关，启用时调用公共 `process_block`，避免纯 DSP 回调绕过提取；公共链已执行的增益和限幅不重复执行。 |
| 同上 | `_worker_prepare_voice_iso`、`_worker_apply_hot` | 在 worker 线程创建/丢弃 feeder，支持 `voice_iso_reload`；新样本预热完成后才发布新实例。 |
| 同上 | `_worker_write_status`、`worker_main`、`_worker_start` | 状态持续携带 `voice_iso_error`，启动时清除旧错误；保存启动配置时保留 `voice_iso`。 |
| `tests/test_voice_isolation.py`（新增） | `FeederTests`、`SampleTests`、`WorkerTests`、`RealtimeIsolationTests`、`LocalModelTests` | 验证延迟、等长输出、故障静音、样本处理、热重载、门限、静音/超时连续推进、VC/FX/IM 路径、真实模型能量与离线流。支持环境变量或直接运行文件时的 `--audio-dir`。 |
| 本任务卡 | 完成说明 | 记录实现、验证、耗时和适配。 |

移植来源已写入新模块头部。上游参考为 [VoxLock](https://github.com/arbazsiddiqui/voxlock)，模型使用任务卡指定的本地修订，未替换权重。

### 验证结果

- `tests/test_voice_isolation.py` 与原 `tests/test_realtime_block.py` 共 **20 项通过，0 项跳过**，最终一轮耗时 12.937 秒。
- 40 块脉冲测试使用真实流式分帧/重叠相加代码和恒等帧模型，覆盖 4000、160 以及交替的 1/127/257/911 样本块长。输出延迟均为 **512 个 16 kHz 样本（32 ms）**，没有欠载；该数字不包含重采样、RVC、SOLA 或声卡延迟。
- 真实 ONNX 测试用 `david-0.wav` 注册，其他 David 录音组成 4 秒本人输入，Zira 录音组成 4 秒旁人输入；两种输入分别从重新预热后的流开始。相对输入的输出能量如下：

| 输入 | 输出能量变化 | 要求 |
| --- | ---: | --- |
| 只有旁人 | **-13.19 dB** | 不高于 -6 dB |
| 只有本人 | **+0.65 dB** | 在 ±3 dB 内 |

- `OfflineStream(voice_iso=True)` 使用真实提取模型和原测试中的假 RVC 模型完成处理，输出长度正确、数值有限、feeder 无欠载。
- 关闭开关时，三组 RVC 参数（`defaults`、`gate_pv_fx`、`resample_nr`）与修改前 `HEAD:tools/realtime_block.py` 的输出逐位一致。纯 DSP 回调在 -60/-40 dB 门限及输入/输出增益下，也与修改前 `HEAD:gui_v1.py` 的输出逐位一致。
- 额外运行了 worker、RMS 门、分块几何、DSP、音频环形缓冲和模型切换回归。该轮 149 项中 147 项通过，2 项原有错误：`test_worker_features.py` 的预热模拟对象缺少 `_pending_model_lock`，以及 `test_dsp_voice.py` 引用不存在的 `app/src/lib/nativeDialog.ts`。已核对 `_cmd_prewarm` 与 HEAD 完全相同，HEAD 中也没有该 TypeScript 文件；本次未修改这些测试或 `app/`。

以上为引擎离线及回调模拟验证，未做真实声卡与界面的联合验收。

### 实测每块耗时

本机 Runtime 为 Python 3.9.13、onnxruntime 1.15.1；CPUExecutionProvider、两线程、关闭自旋。最后一轮在 32 个 250 ms 音频块上测得 `Isolator.push`：平均 **67.23 ms**，P95 **71.77 ms**，最大 **73.49 ms**。不含会话加载、注册、预热和后续 RVC 推理，因此不表示整条链路或端到端延迟。

### 适配与复现

1. 任务卡指定的 `Runtime\python.exe -m pytest tests/test_voice_isolation.py tests/test_realtime_block.py -q` 已尝试，但该 Runtime 没有 pytest，返回 `No module named pytest`。遵守不安装依赖的限制，新增测试采用 unittest，实际以 Runtime 自带 unittest 运行两个相同测试文件；将来有 pytest 时也可直接收集这些测试。
2. 当前测试账号不能写入既有 Numba 缓存目录，直接导入 librosa 会在临时文件创建处反复重试。验证进程通过 `NUMBA_CACHE_DIR` 改用系统临时目录，未修改 Runtime 或产品配置。
3. 源码另有纯 DSP 的独立回调；只改 `process_block` 会让该回调绕过开关。因此补充了 `_start_dsp_only` 的准备和 `audio_infer_dsp` 的按需分流。关闭时保留原 numpy 处理路径，并已与 HEAD 对照验证。
4. `_iso_feed` 增加可选 feeder 参数，供每块持有固定实例；热重载后在音频块边界清空旧提取及 SOLA 历史，避免并发替换导致同一块混用实例或带入旧声音。模型创建和预热仍全部在 worker 线程。
5. 缺失或无法读取的样本使用 `sample_missing`，缺失或无法初始化的模型使用 `model_missing`；处理过程发生异常则由 feeder 静音并锁定到下一次重置，不退回原麦克风。没有发现独立的 Python `HOT_KEYS` 列表，无需新增列表。

本机可复现命令如下。音频路径可替换为其他包含 `david-*.wav`、`zira-*.wav` 的目录；找不到音频或模型时只跳过相应真实模型测试。

```powershell
$env:NUMBA_CACHE_DIR = Join-Path $env:TEMP 'rvc-voice-isolation-v1'
New-Item -ItemType Directory -Force $env:NUMBA_CACHE_DIR | Out-Null
$env:VOICE_ISOLATION_TEST_AUDIO_DIR = '<会话临时目录>/tse/src'
@'
import sys, unittest
sys.path[:0] = ['.', 'tests']
suite = unittest.TestSuite(
    unittest.defaultTestLoader.loadTestsFromName(name)
    for name in ('test_voice_isolation', 'test_realtime_block')
)
result = unittest.TextTestRunner(verbosity=2).run(suite)
sys.exit(not result.wasSuccessful())
'@ | .\Runtime\python.exe -u -
```
