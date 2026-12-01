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
