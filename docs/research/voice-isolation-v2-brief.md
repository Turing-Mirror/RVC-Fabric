# 调研任务：仅本人声音 v2（目标说话人不在场）

## 背景

RVC Fabric 的「仅本人声音」用 VoxLock（`onnx/v2`，Apache-2.0）做实时目标说话人提取，CPU 推理，块长 0.25 秒。真机联调发现：旁人只在本人刚说完话时被压低（6 到 12 dB）；本人停顿 3 秒后旁人再说话，或只有旁人说话时，输出基本不变。也就是模型在「目标说话人不在场」时不起作用。我们需要本人不说话时，旁人的声音不进入变声。

## 要查的问题

1. 学术上这个问题叫什么（如 target speaker absent / inactive speaker / TSE with speaker presence detection），有哪些论文和方法专门解决。列出论文标题、年份、链接、方法一句话。
2. 有没有开源、可商用（MIT、Apache-2.0、BSD、CC BY 等）、能流式或低延迟（算法延迟 100 毫秒以内）、可在 CPU 或 ONNX 上实时运行的目标说话人提取或个性化降噪模型，并且对「目标不在场」做过训练或评测。重点核查：
   - Personalized speech enhancement / personalized VAD 类（如 pVAD、PercepNet 个性化版、DeepFilterNet 个性化分支、Microsoft pDNS 挑战的开源方案）；
   - 其他流式 TSE（如 SpeakerBeam 流式版、X-TF-GridNet、TSE 的 Conv-TasNet 变体、WeSep、ClearerVoice-Studio 中的 TSE 模型）。
   每个给出：仓库链接、许可证（附原文所在文件）、权重是否公开及大小、延迟、实时率、是否报告了目标不在场的指标（如 TA/TP、空输出能量）。
3. 说话人确认（speaker verification）门限方案：小型、可商用、有 ONNX 权重的声纹模型（如 3D-Speaker CAM++、WeSpeaker ResNet34/ECAPA、NeMo TitaNet-small），给出许可证、权重大小、对 0.5 到 1 秒短语音的 EER（如有）、CPU 耗时。以及业界把声纹确认用于流式门控（gating）的做法和常用窗口长度。

## 输出要求

- 写到 `docs/research/voice-isolation-v2.md`，中文。
- 先列原始事实，每条附出处链接和原文引用（英文原文即可）；解读少写，并明确标注「解读」。
- 不确定的写「未查到」，不要推测。
- 不要修改仓库里的其他文件。
