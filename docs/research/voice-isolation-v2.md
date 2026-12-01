# 仅本人声音 v2：目标说话人缺席与实时方案调研

调研日期：2026-12-01

## 1. 问题术语与已验证方法

简报描述的关键场景是目标说话人暂时或持续不发声、输入中只有其他人说话。论文常称 **target speaker absent (AT)**、**inactive speaker (IS)** 或 **target speaker presence/absence detection**。目标说话人提取通常称 **target speaker extraction (TSE)**；在提取之外判断目标是否活跃，也称 **speaker-conditioned / personal VAD (pVAD)**。

- **Universal Speaker Extraction in the Presence and Absence of Target Speakers for Speech of One and Two Talkers**（Borsdorf 等，Interspeech 2021）：把单人/双人输入与目标在场/缺席组合成四种训练条件；目标缺席时训练模型输出静音。论文原文：“the target speaker can either be present or absent”。[论文 PDF](https://www.isca-archive.org/interspeech_2021/borsdorf21_interspeech.pdf)；[作者的数据与脚本仓库](https://github.com/mborsdorf/UniversalSpeakerExtraction)。仓库提供数据清单和混音脚本；未查到可直接部署的预训练权重。

- **Listen only to me! How well can target speech extraction handle false alarms?**（Delcroix 等，Interspeech 2022）：比较两种 IS 处理法：训练提取器在目标缺席时直接输出零（TSE-IS），或在提取后用声纹验证二次判断（TSE-V）。平均 10 秒注册音频时，TSE-IS 的 IS 检测 EER 为 11.6%，TSE-V 为 8.9%，增加训练说话人后的 TSE-V(360) 为 6.3%；TSE-V(360) 使用 15–20 秒注册音频时约为 5% EER。TSE-V 增加一次验证处理；TSE-IS 延迟较低但检测较弱。论文原文：“the target speaker is sometimes silent in practice, i.e., inactive speaker (IS).”[论文 PDF](https://www.isca-archive.org/interspeech_2022/delcroix22_interspeech.pdf)

- **Speaker Extraction with Detection of Presence and Absence of Target Speakers**（Zhang 等，Interspeech 2023）：TSEJoint 把目标检测分支与提取器联合训练，并在检测判为缺席时将输出门控为零。论文报告双说话人测试 EER 10.0%、单说话人测试 EER 6.0%；双说话人目标缺席时门控输出衰减为 −180.4 dB。论文原文：“jointly performs target speaker detection and extraction”。未查到该论文提供可直接商用部署的权重或 CPU 实时率。[论文 PDF](https://www.isca-archive.org/interspeech_2023/zhang23k_interspeech.pdf)

- **REAL-TSE Challenge（SLT 2026）**把真实对话中的在线目标提取作为单独赛道，要求端到端算法延迟不超过 100 ms，并以目标活动时间的 precision、recall、F1 等指标评价输出时间。它是目前较贴近本问题的公开评测协议；这些时间指标能反映目标不活跃区间的误输出，但不等同于“目标全程缺席时输出能量”指标。官方原文：“must not exceed 100 ms”。[赛题与规则](https://real-tse.github.io/challenge/)；[公开基线及 REAL-T 评测结果](https://github.com/REAL-TSE/REAL-TSE-Challenge)

## 2. 个性化 VAD、降噪与目标提取模型

### pVAD：当前最接近“检测本人在不在说话”的小模型

- **Personal VAD 2.0 独立复现版（wq2012）**：代码与 Hugging Face 模型卡标为 Apache-2.0；有约 1.09M 参数的因果流式 Conformer，INT8 TFLite 权重 1.367 MB。模型输出目标语音、非目标语音、非语音三类；前端为 32 ms 窗、10 ms 步长并按 3 倍抽帧，帧输出步长约 30 ms。作者在 8 种语言、40 名未见说话人的自建复现测试中报告拼接多说话人集合 micro-mAP 0.883，带房间混响/噪声的 MTR 集合 mAP 0.722。模型卡原文：“This is not an officially supported Google product.” 这是独立复现，不是 Google 原始内部模型。**CPU RTF、目标设备耗时和端到端算法延迟未查到**；30 ms 是输出帧步长，不是实测推理时间。它输出检测概率，不负责音频增强。来源：[代码、Apache-2.0 LICENSE 与复现指标](https://github.com/wq2012/personal_vad)；[E3/E4 模型卡、权重与许可](https://huggingface.co/wq2012/personal-vad-v2-conformer-film-dvector-cos)。

- **Tuya nomo-pvad**：仓库代码和其微调权重声明 Apache-2.0；提供约 35 MB 的 PyTorch 权重（文档列出 18.16M 参数、FP16 36.6 MB），没有 ONNX 权重。模型每 160 ms 给出目标说话人概率，并建议部署时使用阈值和状态迟滞。文档原文：“at 160 ms intervals”。因此当前公开接口的决策粒度已经超过 100 ms；技术报告链接未能提供可核对的准确率或 CPU RTF。来源：[仓库 Apache-2.0 LICENSE](https://github.com/tuya/nomo-pvad/blob/master/LICENSE)；[README、权重说明和阈值建议](https://github.com/tuya/nomo-pvad/blob/master/README.md)

- **Personal VAD 1.0/2.0 原论文**：Google 的 pVAD 将每帧分为目标语音、非目标语音、非语音，作为流式端侧 ASR 前的门控。Personal VAD 2.0 论文报告模型大小与 FLOPs：E3 为 4.0 MB、9.58M FLOPs；8-bit E4 为 1.0 MB、9.58M FLOPs。论文设定受限左上下文、无右上下文，但未给可复用的绝对 CPU 耗时或 RTF。原始权重、推理代码和单独权重许可未查到；论文报告的是 ASR WER，不是音频增强波形，也未给目标全程缺席时的空输出能量指标。论文原文：“The quantized model has only 1/4 model size”。来源：[Personal VAD 1.0](https://arxiv.org/abs/1908.04284)；[Personal VAD 2.0 论文 PDF 与模型表](https://arxiv.org/pdf/2204.03793)。

### 个性化降噪与流式 TSE

- **Personalized PercepNet**（Giri 等，Interspeech 2021）：个人声纹嵌入条件化实时降噪器，同时输出目标活动 VAD；VAD 训练标签要求目标活跃帧为 1、其他帧为 0。论文采用 10 ms 帧和 30 ms look-ahead，即 40 ms 算法处理窗口；PPN-512 有 8.5M 参数，在 1.8 GHz Intel i7-8565U 上约占单核 4.7%，论文原文：“PPN-512 requires 4.7% ... for real-time operation”。实验使用目标与干扰人声混合，并展示目标停顿期间的逐帧 VAD，但没有报告目标整段从未出现时的空输出能量或 TA/TP 指标。未查到公开模型权重、推理代码及权重许可。来源：[论文 PDF](https://cdn.amazon.science/bd/10/01cbe5304de5892648931472d56b/personalized-percepnet-real-time-low-complexity-target-voice-separation-and-enhancement.pdf)。

- **DeepFilterNet**：官方代码和所带通用模型权重为 MIT 或 Apache-2.0 双许可，支持实时噪声抑制；官方仓库描述的是全频带语音增强，没有找到个性化分支、目标声纹条件或“目标缺席时静音”的模型分支。它可以压制环境噪声，不能据此认定它会压制旁人说话。该仓库所带模型文件大小、CPU RTF、端到端延迟和目标缺席指标未查到。仓库原文：“real-time noise reduction on your mic”。来源：[官方 README](https://github.com/Rikorose/DeepFilterNet)；[MIT LICENSE](https://github.com/Rikorose/DeepFilterNet/blob/main/LICENSE-MIT)；[Apache-2.0 LICENSE](https://github.com/Rikorose/DeepFilterNet/blob/main/LICENSE-APACHE)。

- **Microsoft Personalized DNS Challenge**：微软第 4 届 DNS 挑战论文描述了 pDCCRN 与 speaker embedding 基线；同一论文说明目标样本为“primary talker in presence of neighboring talkers”，即目标说话人仍在讲话、旁边有人干扰，并未报告目标全程缺席时的空输出指标。论文原文：“we do not release the trained model or training code of baseline model.” 因而该基线的权重、文件大小、CPU RTF、算法延迟与单独权重许可均未查到。较新的 DNS-Challenge 仓库包含 pDNS 合成脚本；仓库代码为 MIT，文档为 CC BY 4.0，这不代表第 4 届 pDCCRN 权重已经公开。来源：[微软挑战论文 PDF](https://www.microsoft.com/en-us/research/wp-content/uploads/2021/11/ICASSP_2022_4th_Deep_Noise_Suppression_Challenge.pdf)；[pDNS 脚本与仓库](https://github.com/microsoft/DNS-Challenge)；[MIT LICENSE-CODE](https://github.com/microsoft/DNS-Challenge/blob/master/LICENSE-CODE)；[CC BY 4.0 LICENSE](https://github.com/microsoft/DNS-Challenge/blob/master/LICENSE)。

- **SpeakerBeam-SS**（Sato 等，Interspeech 2024）：基于因果 Conv-TasNet 与 S4D 的流式 TSE。无 look-ahead 时论文报告 20 ms 算法延迟、7.93M 参数、CPU RTF 0.36；RTF 在一核 AMD EPYC 7502P 上以 C++ 对 100 段音频逐帧测量。40 ms look-ahead 版本总算法延迟 60 ms、RTF 0.36；120 ms look-ahead 版本为 140 ms。论文原文：“the maximum algorithmic latency ... is the same as the window length”。测试是两说话人加噪声的提取质量，不是目标缺席检测；未查到官方代码仓库、权重、模型文件大小或明确商用许可证。来源：[Interspeech 2024 论文 PDF](https://www.isca-archive.org/interspeech_2024/sato24_interspeech.pdf)。

- **X-TF-GridNet**：官方仓库提供训练/推理代码与 WHAMR! 训练模型，报告模型 7.79M 参数、68.32 GMAC/s；仓库根目录未见许可证文件，权重文件大小、在线延迟、CPU RTF、目标缺席输出指标均未查到。仓库原文标题：“A Time-Frequency Domain Target Speaker Extraction Network with Adaptive Speaker Embedding Fusion”。不能按其分离分数推定它适合麦克风实时门控。来源：[官方代码与模型说明](https://github.com/HaoFengyuan/X-TF-GridNet)。

- **WeSep / REAL-TSE 基线**：较新的 WeSep v0.1 上游项目仍标注为研究预览，官方预训练模型与部署接口尚未完成，原文：“production deployment is not yet supported”。另一个独立的 REAL-TSE 基线仓库提供因果/非因果 BSRNN 权重下载；仓库原文说明：“the model parameters trained by him are released under Apache-2.0”，第三方 WeSpeaker 参数仍适用其上游许可。模型在 REAL-T 真实对话数据上报告目标活动 timing 指标；BSRNN_EMB_CAUSAL 的 EVAL1 timing F1 为 0.803、EVAL2 为 0.831。**权重文件大小、该模型的 CPU RTF 和逐模型延迟未查到**；不能只凭赛道的 100 ms 上限推定任一权重已在目标 CPU 上实时。来源：[WeSep v0.1 状态](https://github.com/wenet-e2e/WeSep)；[REAL-TSE 因果基线、Apache-2.0 声明与指标](https://github.com/REAL-TSE/wesep-real-tse)；[挑战基线指标](https://github.com/REAL-TSE/REAL-TSE-Challenge)。

- **ClearerVoice-Studio**：仓库为 Apache-2.0，提供 AV_MossFormer2_TSE_16K 预训练提取模型，但此模型是音视频模型，使用目标人物唇部线索；其示例配置以 3 秒窗口解码。模型清单原文：“Audio-visual Speaker Extraction Conditioned on Face (Lip) Recording (16kHz)”。它不是仅用麦克风音频的 100 ms 以内门控模型。权重大小、CPU RTF、算法延迟和目标缺席指标未查到。来源：[模型清单](https://github.com/modelscope/ClearerVoice-Studio/blob/main/clearvoice/README.md)；[Apache-2.0 LICENSE](https://github.com/modelscope/ClearerVoice-Studio/blob/main/LICENSE)；[AV-TSE 配置](https://github.com/modelscope/ClearerVoice-Studio/blob/main/clearvoice/clearvoice/config/inference/AV_MossFormer2_TSE_16K.yaml)。

- **Look Once to Hear**（CHI 2024）：论文报告嵌入式 CPU 可在 6.24 ms 内处理 8 ms 音频块；原文：“can process 8 ms of audio chunks in 6.24 ms on an embedded CPU”。实验使用不足 5 秒的嘈杂注册音频。GitHub LICENSE 是 University of Washington 的非商业许可，明确限制只作非商业用途；仓库未见可直接下载的预训练模型。论文研究干扰环境下目标提取，没有报告目标从未发声时的空输出指标；模型大小与 RTF 未查到。来源：[论文](https://doi.org/10.1145/3613904.3642057)；[仓库 LICENSE](https://github.com/vb000/LookOnceToHear/blob/main/LICENSE)。

- **VoiceFilter-Lite**：Google 的流式目标语音过滤方案面向端侧 ASR，其输出是 ASR 前端特征，不是可直接接入 RVC 的增强波形。未查到公开代码仓库、模型权重、许可、大小、CPU 延迟/RTF 或目标缺席输出指标。论文标题原文：“Streaming Targeted Voice Separation for On-Device Speech Recognition”。来源：[Google 官方论文](https://research.google/pubs/voicefilter-lite-streaming-targeted-voice-separation-for-on-device-speech-recognition/)。

## 3. 说话人验证模型与短窗门控

标准说话人验证（SV）是把注册音频和当前音频变成嵌入，再按相似度阈值接受/拒绝。VoxCeleb 全句 EER 不能代表 0.5–1 秒的实时“本人/旁人”门控。2026 年 11 月的预印本在真实语音流量上比较约 1 秒与 700 ms 裁剪：TitaNet-Small 的 700 ms EER 为 31.51%，3D-Speaker CAM++ 为 33.36%，通用 ECAPA-TDNN 为 51.35%。这是特定生产数据上的目标/背景说话人验证，不是 VoxCeleb 标准测试，也没有证明与每个公开权重完全相同；应作为短窗风险证据，不应直接当作本项目预期错误率。论文原文：“Full-duration chunks dominate 700 ms crops for every architecture.”[预印本及表格](https://arxiv.org/abs/2611.09516)

- **3D-Speaker CAM++**：代码及 ModelScope 公布的权重许可为 Apache-2.0。公开的 `speech_campplus_sv_zh-cn_16k-common` 权重为 28.86 MB，面向 200k 中文说话人；VoxCeleb-O recipe 中标准 CAMPPLUS 为 7.18M 参数、EER 0.73%，CAM++-lm 为同参数量、EER 0.65%，两者不能不加区分地归到同一个 checkpoint。官方 ONNX Runtime 路径报告 CPU RTF 0.049（Intel Xeon Platinum 8163、3 秒输入）；这是特定服务器上的嵌入提取结果，不是目标设备的 700 ms 耗时。该官方路径未列 ONNX 文件大小；第三方 sherpa-onnx 文件约 28.2 MB。短窗 700 ms 生产 EER 33.36% 见上文，未证明与这里列出的 ModelScope 权重完全相同。原文表格：“CAMPPLUS | 7.18M | 0.73”。来源：[代码 Apache-2.0 LICENSE 与模型](https://github.com/modelscope/3D-Speaker/blob/main/LICENSE)；[VoxCeleb-O 结果和 ModelScope 模型链接](https://github.com/modelscope/3D-Speaker/blob/main/egs/voxceleb/sv-cam%2B%2B/README.md)；[ModelScope 权重、大小与许可](https://www.modelscope.cn/models/damo/speech_campplus_sv_zh-cn_16k-common)；[ONNX 导出与 CPU RTF](https://github.com/modelscope/3D-Speaker/blob/main/runtime/onnxruntime/README.md)；[第三方 ONNX 大小](https://huggingface.co/spaces/k2-fsa/speaker-diarization)。

- **WeSpeaker ResNet34**：代码仓库为 Apache-2.0，官方提供 ONNX 权重，26.5 MB；官方 recipe 的 VoxCeleb1-O 全句 EER 为 0.867%，模型约 6.63M 参数。该 checkpoint 的 0.5–1 秒 EER 与 CPU RTF 未查到。许可信息不完全一致：WeSpeaker 官方预训练文档称模型遵循训练数据许可并以 VoxCeleb/CC BY 4.0 为例；对应 Hugging Face 模型卡标为 Apache-2.0。官方文档原文：“The pretrained model in WeNet follows the license of it's corresponding dataset.” 部署前应按实际权重版本核对并保留署名。来源：[代码 Apache-2.0 LICENSE](https://github.com/wenet-e2e/wespeaker/blob/master/LICENSE)；[ONNX 权重及模型卡许可](https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34)；[官方预训练文档与许可说明](https://github.com/wenet-e2e/wespeaker/blob/master/docs/pretrained.md)；[全句结果](https://github.com/wenet-e2e/wespeaker/blob/master/examples/voxceleb/v2/README.md)。

- **WeSpeaker ECAPA512**：官方 ONNX 权重 24.9 MB，官方 VoxCeleb1-O recipe 全句 EER 0.856%，模型 14.65M 参数。短窗 EER 与 CPU RTF 未查到；许可同样要核对官方预训练文档与权重卡上的不同声明。表格原文：“ECAPA_TDNN_GLOB_c1024-ASTP-emb192 | 14.65M | 0.856”。来源：[ONNX 权重及模型卡许可](https://huggingface.co/Wespeaker/wespeaker-voxceleb-ecapa-tdnn512)；[官方预训练文档](https://github.com/wenet-e2e/wespeaker/blob/master/docs/pretrained.md)；[全句结果](https://github.com/wenet-e2e/wespeaker/blob/master/examples/voxceleb/v2/README.md)。

- **NVIDIA NeMo TitaNet-Small**：NGC 官方模型包为 35.77 MB；官方卡说明模型许可遵循 NeMo Toolkit 许可，非单独标成 MIT/Apache 的许可字段。社区有约 40.3 MB 的 ONNX 转换，但不是此 NGC 页面提供的官方 ONNX 文件。NGC 卡的性能段落描述的是 TitaNet-L，不能把其 1.08% EER 套用到 Small；短窗生产评测中 TitaNet-Small 的 700 ms EER 为 31.51%。CPU RTF 未查到。NGC 原文：“License to use this model is covered by the license of the NeMo Toolkit”。来源：[NGC 模型卡与大小](https://catalog.ngc.nvidia.com/orgs/nvidia/nemo/models/titanet_small/1.19.0)；[第三方 ONNX 文件](https://huggingface.co/moxley321/gemma_3_1b/blob/main/nemo_en_titanet_small.onnx)。

### 流式门控窗口的公开证据

- TSE-V 论文的 10 秒、15–20 秒是**注册音频**长度，并非实时判定窗口；验证模块在提取后运行。[来源：Delcroix 等论文](https://www.isca-archive.org/interspeech_2022/delcroix22_interspeech.pdf)
- pVAD 直接逐帧输出目标活动，公开复现的步长约 30 ms；Tuya nomo-pvad 的公开接口按 160 ms 给概率，并建议高误接受代价时使用 0.7–0.85 阈值与迟滞状态机。文档原文：“A higher threshold makes acceptance more conservative.” [来源：Personal VAD 模型卡](https://huggingface.co/wq2012/personal-vad-v2-conformer-film-dvector-cos)；[Tuya nomo-pvad README](https://github.com/tuya/nomo-pvad/blob/master/README.md)
- 近期短窗声纹研究实际比较 700 ms 与约 1 秒 VAD 片段，显示短窗错误明显高于全句 VoxCeleb 指标。[研究及 EER 表格](https://arxiv.org/abs/2611.09516) 未查到跨产品统一的 SV 门控窗口标准，也未查到上述声纹模型在本项目目标 CPU 上处理 0.5–1 秒音频的实测耗时。

## 4. 结论与解读

**原始事实结论：**截至本次调研，未查到一套同时具备明确商用权重许可、公开权重大小、音频波形输出、明确的目标全程缺席测试、算法延迟不超过 100 ms，且在目标 CPU 上给出实时 RTF 的现成模型。

**解读：**

1. 更贴近失效原因的控制量是“目标本人此刻是否在说话”。可先评估三分类 pVAD，并用它控制现有提取/变声链路的硬静音门；这比把通用噪声抑制或全句声纹 EER 当作旁人抑制证明更直接。
2. 当前最值得先做本机性能验证的公开门控候选是 wq2012 的 Personal VAD 2.0 独立复现：许可和权重可查、TFLite 权重小、输出步长短，但必须补做目标 CPU RTF 和真实麦克风 false-accept 测量。Tuya nomo-pvad 可作另一个基线，但 160 ms 粒度不符合 100 ms 门限。
3. 如要直接替换/增强 TSE，REAL-TSE 的因果 BSRNN 是可复现的商用许可研究基线；应先测实际 CPU、查看目标连续缺席时输出能量，并把它与 pVAD 门控分开评估。论文中的 SpeakerBeam-SS 则有很好的 CPU/延迟数据，但没有公开可核对的商用权重，且没有目标缺席指标。
4. 简报给出的现有输入块长是 250 ms。若 100 ms 是端到端响应上限，仅把模型换成 30–40 ms 算法窗口仍不足以满足要求；输入分块、调度和输出门的延迟也必须一起纳入测量。
5. 简报中的真机表现证明当前链路在目标停顿及目标缺席时仍会放过旁人，但不足以判断根因是训练负样本、模型时序状态、门限还是分块调度；需要用标注过的“目标发声 / 目标停顿 / 旁人单独发声”录音分别测量。
