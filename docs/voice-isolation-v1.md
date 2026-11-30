# 仅本人声音 v1（Neptune）

## 功能

「声音效果」设置里新增开关「仅本人声音」。使用者先录制一段本人的声音样本，开启后，实时变声只处理本人的声音：旁人的说话声不会进入变声；本人不说话时，旁人的声音也不会触发变声输出。样本存放在 `User_Data/voice_isolation/sample.wav`，重新录制会替换旧样本，变声运行中也会立即生效。

界面名称在八种语言中为：仅本人声音、僅本人聲音、My voice only、自分の声のみ、내 목소리만、Solo mi voz、Ma voix uniquement、Только мой голос。命名由 Codex（GPT）与 Gemini 两轮讨论后一致选定。

## 实现

| 部分 | 位置 | 说明 |
| --- | --- | --- |
| 模型 | `assets/voice_isolation/` | VoxLock（Apache-2.0）`onnx/v2` 的 `enroll.onnx` 与 `chunk_int8.onnx`，修订号 `2413b292bc2c337bfc19a9802aaf3e011e68e9c4`。权重不进 Git，作为附加资源下载（清单 key 与 Release 标签均为 `voice-isolation`，分组 `realtime`）；许可证与 NOTICE 随安装包保存在该目录。 |
| 提取 | `tools/voice_isolation.py` | 移植自 VoxLock 的流式处理。CPU 推理，两条线程。创建时先用样本预热，避免开口时把本人误判为背景。出错时整块静音，绝不回退到麦克风原声。 |
| 接入 | `tools/realtime_block.py` | 在 16 kHz 降采样之后提取，再交给变声模型。提取结果经过「响应阈值」门限；整块无声时跳过显卡。音量包络、DSP 变声、旁路原声都使用提取后的声音。来不及处理时也不跳过提取。 |
| 引擎 | `gui_v1.py` | 模型加载和样本注册在工作线程完成，音频线程只取用已就绪的实例。热键 `voice_iso`、`voice_iso_reload`，状态字段 `voice_iso_error`。 |
| 外壳 | `app/src-tauri/src/voice_iso.rs` | 录制样本（借用语音转换的录音器，使用设置里的输入设备，最长 8 秒、至少 4 秒），录完通知引擎重新读取。 |
| 界面 | `app/src/components/VoiceIso.tsx` | 开关与样本录制。缺少模型时，点开关会提示并跳转到「下载模型」的「实时变声」分类；没有样本时开关不可用。 |

增加的延迟约为 42 毫秒：模型算法延迟 24 毫秒，加上帧对齐余量和降采样边界的 10 毫秒。每 0.25 秒音频的提取耗时约 67 毫秒（CPU 两线程，本机实测）。

## 实测

测试脚本与素材在会话临时目录，结论如下。素材：日语为真人语料（amitaro、つくよみちゃん、AI声優-朱花），中文和英语为系统合成语音与一段中文真人录音。

1. 旁人与本人同样近、同样大声、没有房间混响时，多数组合几乎压不住（旁人单独说话时输出仅下降 0 到 4 dB）。模型主要依靠距离与房间声学区分说话人，这一点与 Krisp 同类功能要求「佩戴耳机、处于封闭空间」一致。
2. 旁人在同一房间、音量低 6 dB、混响 0.5 秒时，中文、日语、英语均有效：旁人单独说话时输出下降 10 到 40 dB；两人同时说话时，本人声音的清晰度（SI-SDR）提高 4 到 12 dB。本人单独说话时声音基本无损。
3. 旁人刚开口的前一到两秒抑制较弱，之后才稳定。
4. 经过完整变声链路（Alice_JP 音色）：旁人单独说话的 4 秒里，大部分时间输出完全静音并跳过显卡；残留集中在说话人交接的半秒。

## 已知限制与待办

- VoxLock 只用英语训练。中文和日语在上述测试中有效，但缺少真实麦克风录音的系统评测。REAL-TSE 评测集覆盖普通话与英语，可用于后续评测；日语暂无公开评测集。
- 旁人离麦克风很近（例如同一副耳机旁边）时效果有限。
- 只在 CPU 上推理。本机 onnxruntime 1.15.1 的 CUDA 提供者创建失败；DirectML 未验证。
- 只支持一个样本。
- 权重内含的说话人编码器微调自 WeSpeaker ECAPA-TDNN512（VoxCeleb 训练）。WeSpeaker 文档标注其 VoxCeleb 预训练模型为 CC BY 4.0，模型页面标注 Apache-2.0，两者都允许商业再分发；CC BY 4.0 要求的署名写在 `assets/voice_isolation/ATTRIBUTION`。

## 参考

- 调研：`docs/research/voice-isolation-v1.md`
- 引擎任务卡与完成说明：`docs/codex/voice-isolation-engine.md`
- VoxLock：https://github.com/arbazsiddiqui/voxlock
