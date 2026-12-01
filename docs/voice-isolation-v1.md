# 仅本人声音 v1（Neptune）

## 功能

「声音效果」设置里新增开关「仅本人声音」。使用者先录制一段本人的声音样本，开启后，实时变声只处理本人的声音：旁人的说话声不会进入变声；本人不说话时，旁人的声音也不会触发变声输出。样本存放在 `User_Data/voice_isolation/sample.wav`，重新录制会替换旧样本，变声运行中也会立即生效。

界面名称在八种语言中为：仅本人声音、僅本人聲音、My voice only、自分の声のみ、내 목소리만、Solo mi voz、Ma voix uniquement、Только мой голос。命名由 Codex（GPT）与 Gemini 两轮讨论后一致选定。

## 实现

| 部分 | 位置 | 说明 |
| --- | --- | --- |
| 模型 | `assets/voice_isolation/` | VoxLock（Apache-2.0）`onnx/v2` 的 `enroll.onnx` 与 `chunk_int8.onnx`，修订号 `2413b292bc2c337bfc19a9802aaf3e011e68e9c4`。权重不进 Git，作为附加资源下载（清单 key 与 Release 标签均为 `voice-isolation`，分组 `realtime`）；许可证与 NOTICE 随安装包保存在该目录。 |
| 提取 | `tools/voice_isolation.py` | 移植自 VoxLock 的流式处理。CPU 推理，两条线程。创建时先用样本预热，避免开口时把本人误判为背景。出错时整块静音，绝不回退到麦克风原声。 |
| 说话人确认门限 | `tools/voice_isolation.py` 的 `SpeakerGate` | 使用 3D-Speaker CAM++（Apache-2.0）的 `speaker.onnx`，以完整录音注册声纹。VoxLock 输出和输入分别保留最近 1 秒，选取高于 -45 dBFS 的 10 ms 帧，累计至少 0.3 秒有声才比较声纹。优先检查输出，仅当输出未达 0.5 且本块输入有声时再检查输入，取已计算相似度的最大值；达到 0.5 后放行 VoxLock 输出并保持 0.5 秒，按输出样本数计时。两路当前块均静音时不重复计算或延长保持。任务卡素材第二轮实测首次在 0.50–0.75 秒块放行，并非固定缓冲延迟。 |
| 接入 | `tools/realtime_block.py` | 在 16 kHz 降采样之后提取，再交给变声模型。提取结果经过「响应阈值」门限；整块无声时跳过显卡。音量包络、DSP 变声、旁路原声都使用提取后的声音。来不及处理时也不跳过提取。 |
| 引擎 | `gui_v1.py` | 模型加载和样本注册在工作线程完成，音频线程只取用已就绪的实例。热键 `voice_iso`、`voice_iso_reload`，状态字段 `voice_iso_error`。 |
| 外壳 | `app/src-tauri/src/voice_iso.rs` | 录制样本（借用语音转换的录音器，使用设置里的输入设备，最长 8 秒、至少 4 秒），录完通知引擎重新读取。 |
| 界面 | `app/src/components/VoiceIso.tsx` | 开关与样本录制。缺少模型时，点开关会提示并跳转到「下载模型」的「实时变声」分类；没有样本时开关不可用。 |

VoxLock 提取链本身增加的延迟约为 42 毫秒：模型算法延迟 24 毫秒，加上帧对齐余量和降采样边界的 10 毫秒。每 0.25 秒音频的提取耗时约 67 毫秒（CPU 两线程，本机实测）。说话人确认门限另有上表所列的开口放行等待；下文的历史实测和真机联调均为加入该门限之前的结果，新增门限的引擎验证见 `docs/codex/voice-isolation-gate.md`，真机复验仍待完成。

## 实测

测试脚本与素材在会话临时目录，结论如下。素材：日语为真人语料（amitaro、つくよみちゃん、AI声優-朱花），中文和英语为系统合成语音与一段中文真人录音。

1. 旁人与本人同样近、同样大声、没有房间混响时，多数组合几乎压不住（旁人单独说话时输出仅下降 0 到 4 dB）。模型主要依靠距离与房间声学区分说话人，这一点与 Krisp 同类功能要求「佩戴耳机、处于封闭空间」一致。
2. 旁人在同一房间、音量低 6 dB、混响 0.5 秒时，中文、日语、英语均有效：旁人单独说话时输出下降 10 到 40 dB；两人同时说话时，本人声音的清晰度（SI-SDR）提高 4 到 12 dB。本人单独说话时声音基本无损。
3. 旁人刚开口的前一到两秒抑制较弱，之后才稳定。
4. 经过完整变声链路（Alice_JP 音色）：旁人单独说话的 4 秒里，大部分时间输出完全静音并跳过显卡；残留集中在说话人交接的半秒。

## 真机联调（2026-12-01）

开发版，输入 CABLE Output（向 CABLE Input 播放真人语料，模拟 +24 dB 增益的安静麦克风），输出 Voicemeeter AUX Input。本人 amitaro，旁人つくよみちゃん（低 6 dB，混响 0.5 秒）。

- 界面流程正常：没有样本时开关不可用；录制 8 秒样本后显示「已录制」，开关可用；开启变声后无报错，虚拟声卡检测读到 Voicemeeter Out B2。
- 样本按原始音量保存，不含麦克风增益。离线对比确认样本音量不影响效果。
- **旁人只在本人刚说完话时被压低。** 同一段旁人声音：紧接本人说话之后，输出降低 6.6 dB 到 11.6 dB；本人停顿 3 秒后再出现，或只有旁人说话，输出基本不变（-0.7 dB 到 +0.6 dB）。原版 VoxLock 代码结果相同，不是移植问题。上面「实测」第 2 条的测试素材里，旁人总是紧接本人出现，没有覆盖这种情况。
- 因此「本人不说话时，旁人的声音也不会触发变声输出」目前不成立。是否加说话人确认门限或更换模型，待定。

## 已知限制与待办

- VoxLock 只用英语训练。中文和日语在上述测试中有效，但缺少真实麦克风录音的系统评测。REAL-TSE 评测集覆盖普通话与英语，可用于后续评测；日语暂无公开评测集。
- 旁人离麦克风很近（例如同一副耳机旁边）时效果有限。
- 只在 CPU 上推理。本机 onnxruntime 1.15.1 的 CUDA 提供者创建失败；DirectML 未验证。
- 只支持一个样本。
- 权重内含的说话人编码器微调自 WeSpeaker ECAPA-TDNN512（VoxCeleb 训练）。WeSpeaker 文档标注其 VoxCeleb 预训练模型为 CC BY 4.0，模型页面标注 Apache-2.0，两者都允许商业再分发；CC BY 4.0 要求的署名写在 `assets/voice_isolation/ATTRIBUTION`。
- 额外的说话人确认模型为 ModelScope `iic/speech_campplus_sv_zh_en_16k-common_advanced`，使用 sherpa-onnx 导出的 `3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx`，本地命名为 `speaker.onnx`。3D-Speaker CAM++ 采用 Apache-2.0，项目、模型及 ONNX 来源署名已加入 `assets/voice_isolation/ATTRIBUTION`；来源：[3D-Speaker](https://github.com/modelscope/3D-Speaker)、[sherpa-onnx 导出脚本](https://github.com/k2-fsa/sherpa-onnx/blob/master/scripts/3dspeaker/export-onnx.py)。

## 参考

- 调研：`docs/research/voice-isolation-v1.md`
- 引擎任务卡与完成说明：`docs/codex/voice-isolation-engine.md`
- VoxLock：https://github.com/arbazsiddiqui/voxlock
