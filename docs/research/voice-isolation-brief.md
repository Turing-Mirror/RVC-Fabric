# 调研任务卡：只保留本人声音（目标说话人提取）

## 背景

RVC Fabric 计划在海王星分支（Neptune）增加一项实时功能：麦克风同时收到多人的声音时，只把使用者本人的声音交给实时变声，其他人的声音不进入变声。使用者事先录一段自己的声音作为样本。功能放在「声音效果」设置里，与现有的输入降噪（TorchGate）并列。

实时处理入口是 `tools/realtime_block.py` 的 `process_block()`。变声模型的内容特征在 16 kHz 上提取，设备采样率一般是 44.1 kHz 或 48 kHz，块长默认 0.25 秒。运行环境是 Windows，Python 引擎，已经带有 PyTorch 和 onnxruntime（版本见 `requirements/` 与 `scripts/package_meta.py`），显卡可能是 NVIDIA、AMD（DirectML）或 Intel，也可能只有 CPU。

目标语言：中文、日语、英语，能多支持就多支持。

## 要查的问题

1. **VoxLock**（https://github.com/arbazsiddiqui/voxlock ，权重 https://huggingface.co/arbazsiddiqui/voxlock ）
   - 权重文件的许可证，以 Hugging Face 页面和仓库原文为准。
   - 训练数据的语言。是否有中文、日语或其他非英语的评测结果。
   - `enroll.onnx` 与 `chunk_int8.onnx` 的输入输出张量名称、形状、类型，流式状态如何在块之间传递。声音样本在模型里怎样变成向量。
   - Python 包的依赖，以及对 onnxruntime 最低版本和 opset 的要求。与本仓库现有 onnxruntime 版本是否兼容。
   - 有没有已知问题（issues 里关于延迟、语言、音质、目标说话人沉默时的残留）。
2. **能处理中文和日语的同类模型**：只靠声音（不需要摄像头）、能流式、能在 Windows 本机运行、许可证允许商用发行。至少覆盖 WeSep 的预训练模型、REAL-TSE 基线、ClearerVoice-Studio、SpeakerBeam、个性化 DeepFilterNet 或个性化 DNS 一类方案，以及 2026 年新出的项目。每个写清：训练语言、采样率、延迟、参数量、许可证（代码与权重分开）、是否提供 ONNX。
3. **说话人门控类方案**（只判断"是不是本人在说话"，不做分离）：Nomo-PVAD（https://github.com/tuya/nomo-pvad ）的训练语言、判定间隔、延迟，以及 Mellonella（https://github.com/penta2himajin/mellonella ）门控方案在 docs 里的阈值与延迟数据。
4. **目标说话人提取模型对语言是否敏感**：有没有论文或评测说明英文训练的模型在中文、日语上的效果下降程度。
5. **同类产品公开的功能说明**：Krisp 的 Background Voice Cancellation、NVIDIA Broadcast，以及国内变声软件（如大饼 AI 变声）关于"过滤周围人声"的官方说明。只摘官方原文，不推测实现。

## 输出要求

- 写到 `docs/research/voice-isolation-v1.md`，中文。
- 只列原始事实：每条附出处链接和原文摘录（英文原文保留原文）。你的判断写在每节最后的「备注」里，并标明是推断。
- 查不到就写"未查到"，不要补全或猜测。
- 不下载模型权重，不改动仓库里除这个输出文件以外的任何文件，不提交。
