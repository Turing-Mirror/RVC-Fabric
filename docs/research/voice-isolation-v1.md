# 语音隔离调研 v1

检索日期：2026-12-01。调研范围按任务卡：Windows 本机 Python 实时 worker、单麦克风混音、用户提供本人语音样本、中文/日文/英文目标、NVIDIA CUDA / AMD 与 Intel DirectML / CPU。未下载任何模型权重；结论来自公开代码、模型卡、论文、官方产品说明及本仓库文件。没有对候选 ONNX 文件做实际加载或 GPU 算子验证。

## 1. 本仓库的实时基线

- 根 README 将产品描述为 Tauri/Rust 外壳加 Python Worker；实时主路径是 tools/realtime_block.py 的 process_block()。函数输入是设备采样率的单声道 float32 块；build_stream() 将输入重采样至 16 kHz。任务卡使用 0.25 秒块作为基线，代码兼容回退值也是 0.25 秒；GUI 中仍有 0.22 秒缺省值，因此实际块长取决于设置。来源：[根 README](../../README.md)、[调研任务卡](voice-isolation-brief.md)、[process_block()](../../tools/realtime_block.py#L335)、[build_stream()](../../tools/realtime_block.py#L105)、[block_geometry](../../tools/block_geometry.py#L51)、[GUI 默认值](../../gui_v1.py#L292)。
  > 原文：README “Python 3.9 + CUDA / DirectML”；任务卡“块长默认 0.25 秒”；代码 docstring “一块输入（单声道 float32，设备采样率，长 `s.block_frame`）进”；“new_freq=16000”；默认值 `("block_time", "block_time", 0.25, None)`；GUI 字段 `self.block_time: float = 0.22`。

- 当前 Windows CUDA 依赖写作未固定版本的 onnxruntime-gpu，DirectML 依赖写作未固定版本的 onnxruntime-directml。旧版 requirements/legacy/pyproject.toml 锁定的 onnxruntime-gpu 是 1.18.1，但它不是当前打包版号。本仓库当前实际打包的 ONNX Runtime 包版本：未查到。来源：[NVIDIA requirements](../../requirements/requirements.txt#L42)、[DirectML requirements](../../requirements/requirements-win-for-realtime_vc_gui-dml.txt#L29)、[legacy pyproject](../../requirements/legacy/pyproject.toml#L55)、[打包变体](../../scripts/package_meta.py#L30)。
  > 原文：“onnxruntime-gpu; sys_platform != 'darwin'”；DML 文件列出“onnxruntime-directml”；旧锁文件为“^1.18.1”。

- VoxLock Python 包要求 Python >=3.9、numpy >=1.24、onnxruntime >=1.17，并依赖 huggingface_hub、soundfile、soxr。ONNX 导出脚本指定 opset 17；ONNX Runtime 兼容表显示 1.17 支持 opset 20，因此 ORT 版本要求与 opset 数字本身相容。DirectML 文档说明其支持至 opset 20，但不支持 GridSample 2.0.5d 和 DeformConv，并注明该执行提供程序处于持续工程维护状态；不能只凭 opset 17 推定 VoxLock 的全部算子及 INT8 图都能在 DirectML 执行。来源：[VoxLock pyproject](https://raw.githubusercontent.com/arbazsiddiqui/voxlock/main/pyproject.toml)、[VoxLock 导出脚本](https://raw.githubusercontent.com/arbazsiddiqui/voxlock/main/export_onnx.py)、[ORT opset 兼容表](https://onnxruntime.ai/docs/reference/compatibility.html)、[DirectML 执行提供程序](https://onnxruntime.ai/docs/execution-providers/DirectML-ExecutionProvider.html)。
  > 原文：“onnxruntime>=1.17”；“opset_version=17”；ORT 版本表“1.17 | 1.15 | 20”；DirectML 文档“in sustained engineering”“supports up to ONNX opset 20”，并列出“GridSample 2.0.5d”和“DeformConv”。

备注（推断）：VoxLock 的 CPU ONNX 路径与仓库 Python worker 的版本边界看起来有机会对接；是否能在当前 CUDA、DirectML 和各 CPU 安装包中稳定运行，仍须以实际打包版做算子、精度、延迟和资源验证。若把每个 250 ms worker 块直接作为一个 VoxLock 推理块，公开的“块长加 24 ms”延迟模型会给出约 274 ms 的算法延迟；这只是块长相加的推算，不是本仓库实测，实际实现也可能把采集块与推理块分开。

## 2. VoxLock 核查

### 2.1 许可、语言和公开评测

- GitHub 源码许可为 Apache-2.0；模型卡也标为 Apache-2.0。NOTICE 说明权重由 REAL-TSE 的 tfmap_context_causal_100 微调而来，并注明原作者授权其推理代码及训练参数按 Apache-2.0 发布。VoxLock 权重与 demo 音频许可应分开看：NOTICE 将不同 demo 录音标为 CC BY-NC 4.0 或 CC BY 4.0，需按实际音频对应条款区分；CC BY-NC 项不用于商业再发行。来源：[VoxLock LICENSE](https://github.com/arbazsiddiqui/voxlock/blob/main/LICENSE)、[Hugging Face 模型卡](https://huggingface.co/arbazsiddiqui/voxlock)、[NOTICE](https://raw.githubusercontent.com/arbazsiddiqui/voxlock/main/NOTICE)。
  > 原文：LICENSE “Apache License Version 2.0”；模型卡“available under Apache-2.0”；NOTICE “fine-tuned from the REAL-TSE tfmap_context_causal_100 baseline”，并列出“CC BY-NC 4.0”及“CC BY 4.0”。

- 论文将模型明确描述为英语训练、16 kHz、单目标说话人。官方 README 的训练清单列有 LibriSpeech 模拟通话及 AMI 会议交叉说话数据；当前 README 评测表列 Krisp Voice Isolation Benchmark 与 AMI。查阅这些模型页、README 和论文时，未查到 VoxLock 的中文或日文量化评测结果。来源：[VoxLock 论文](https://arxiv.org/html/2610.40727)、[README 训练与评测](https://raw.githubusercontent.com/arbazsiddiqui/voxlock/main/README.md)。
  > 原文：论文“English-trained”；README “LibriSpeech callers”及“real AMI crosstalk”。

- README 报告 27M 参数、24 ms 算法延迟；单线程 Xeon 测试中，20 ms 块占 110% 单核、40 ms 占 77%、80 ms 占 61%。同一 README 报告 Krisp 265 条录音上的 WER 为 4.95%、背景说话泄漏为每分钟 0.11 个词；论文统计为 85.3 分钟仅有 9 个背景词进入转写。论文列出的评测为 WER、目标漏词和背景词泄漏，未查到 MOS/PESQ 听感质量指标。来源：[VoxLock README 性能表](https://raw.githubusercontent.com/arbazsiddiqui/voxlock/main/README.md)、[VoxLock 论文评测](https://arxiv.org/html/2610.40727)。
  > README 原文：“27M”；“20 ms”；“110%”；“Background words leaked / min” 0.11。论文注明“9 background words”来自 85.3 分钟背景单独说话音频，并称评测有“three metrics”。

### 2.2 ONNX 张量与块间状态

官方 Python exporter 用 float32 示例张量导出两张图，脚本写明 opset 17。下表按源码列出张量名称与可见形状；VoxLock 的 ONNX 文件没有下载，图文件的实际 I/O metadata 未查到。`chunk_int8.onnx` 由 FP32 图动态量化 LSTM 层。

| 图 | 输入（名称 / 形状） | 输出（名称 / 形状） | 类型及作用 |
|---|---|---|---|
| enroll.onnx | enroll [1, 48000]，导出示例 16 kHz / 3 秒 | enroll_n [257, Fe]；k [nband, heads, d_h, Fc]；v [nband, heads, Fc, d_h] | 原始导出示例为 float32；实际 ONNX I/O 类型未查到。样本条件张量每条通话计算一次后复用。 |
| chunk_int8.onnx | wav [1, K×128+384]；enroll_n [257, Fe]；k [nband, heads, d_h, Fc]；v [nband, heads, Fc, d_h]；h、c [layers, nband, hidden_size] | frames [1, K, 512]；h_out、c_out [layers, nband, hidden_size] | 导出示例输入为 float32；LSTM 内部使用动态 INT8 量化，图文件 I/O 类型未查到。每个混音块运行一次，h/c 是循环状态。 |

来源：[export_onnx.py](https://raw.githubusercontent.com/arbazsiddiqui/voxlock/main/export_onnx.py)、[量化脚本](https://raw.githubusercontent.com/arbazsiddiqui/voxlock/main/quantize.py)、[流式使用说明](https://raw.githubusercontent.com/arbazsiddiqui/voxlock/main/README.md)。
  > exporter 原文：“input_names=[\"enroll\"]”；“torch.randn(1, 48000)”；“input_names=[\"wav\", \"enroll_n\", \"k\", \"v\", \"h\", \"c\"]”；“wav (1, K*128+384)”；“frames (1, K, 512)”；“output_names=[\"frames\", \"h_out\", \"c_out\"]”；样本声纹特征“(Fc, 512)”。量化脚本：“float32 graphs”；“LSTMs in 8-bit (dynamic quantization)”。

enroll.onnx 对样本做 512 点 STFT、128 点 hop，得到幅度谱并沿频率维归一化为 enroll_n [257,Fe]；同时以 400 点窗、160 点 hop 计算 Kaldi fbank，经说话人编码器得到 [Fc,512] 帧级特征，再按频带投影成注意力 K/V。模型使用频谱矩阵与 K/V 张量作条件信息，不是单一固定维度向量。128 个采样点在 16 kHz 下是 8 ms hop；384 个采样点是相邻 chunk 重叠区。流式处理需保留 recurrent state；README 对人工指定的声音样本建议至少 3 秒。来源同上。
  > README 原文：“computed once”；“time-direction LSTMs”；“3 seconds or more”。

备注（推断）：exporter 的 enroll 输入示例为 [1,48000]，且导出调用没有给 enroll 声明 dynamic_axes；因此导出的图可能固定要求 3 秒输入。因为未检查实际 ONNX metadata，这一点须在接入前用发布文件确认。

### 2.3 延迟与已知问题

- 有样本时，stream(sample) 从第一个 chunk 开始隔离；live() 会先透传，直到检测到 3 秒目标语音。接口接受任意长度的 16 kHz float32 chunk，流式延迟为 chunk 长度加约 24 ms 算法延迟。来源：[VoxLock 流式 README](https://raw.githubusercontent.com/arbazsiddiqui/voxlock/main/README.md)、[论文部署节](https://arxiv.org/html/2610.40727)。
  > README 原文：“16 kHz float32”。论文原文：“24 ms algorithmic latency”。

- 目标说话人缺席时的公开指标是转写泄漏，不是波形级别残留响度或目标静音误通过率：Krisp 集合为 0.11 个背景词/分钟；论文 blind AMI 集合为 1.17 个背景词/分钟。其他目标静音指标：未查到。来源：[README Krisp 表](https://raw.githubusercontent.com/arbazsiddiqui/voxlock/main/README.md)、[论文 blind AMI 表](https://arxiv.org/html/2610.40727)。
  > 论文将该列定义为“background-only speech”。

- 论文指出自动取样依赖早期最响说话人；若背景人声先占优势，可能锁定错误说话人。live() 转入隔离时会先回放至多 30 秒历史以初始化循环状态，论文报告单 CPU 需 2–5 秒计算；Pipecat 1.3.0 将模型放到独立线程，固定 184 ms 延迟，避免阻塞 Pipecat 音频事件循环。README 还记录 1.2.1 曾修复 63 条电话录音中 3 条切换时把目标说话人静音的问题。来源：[论文限制与部署](https://arxiv.org/html/2610.40727)、[CHANGELOG](https://raw.githubusercontent.com/arbazsiddiqui/voxlock/main/CHANGELOG.md)。
  > 论文原文：“keeps the wrong person”。CHANGELOG 将已修复问题列为“3 of the 63 Krisp phone calls”。

- Python 依赖包含 numpy、onnxruntime、huggingface_hub、soundfile、soxr；Python 下限 3.9，与 README 中 worker 的 Python 3.9 下限一致。来源：[pyproject.toml](https://raw.githubusercontent.com/arbazsiddiqui/voxlock/main/pyproject.toml)、[本仓库 README](../../README.md)。
  > 原文：“requires-python = \">=3.9\"”；ORT 依赖为“onnxruntime>=1.17”。

备注（推断）：VoxLock 是本次调查中公开证据最完整的音频样本条件式 TSE：有流式接口、CPU 实测、ONNX 接口源码及明确权重授权。但其语言证据只覆盖英语，自动锁定依赖场景中早期目标语音，而且 250 ms 块并不等价于其 20–80 ms 性能测试块。

## 3. 同类模型和可发布性

### 3.1 WeSep / REAL-TSE

- WeSep 主仓库 2026-11-06 更新说明称 v0.1 为研究预览；模型训练与数据准备已支持，但官方预训练包、本地 CLI 和 ONNX/TorchScript/C++ 部署尚未发布。代码许可为 Apache-2.0。具体训练语言、实时延迟、参数量、预训练权重许可和 ONNX：未查到可部署的新包。来源：[WeSep README](https://raw.githubusercontent.com/wenet-e2e/WeSep/main/README.md)、[WeSep LICENSE](https://raw.githubusercontent.com/wenet-e2e/WeSep/main/LICENSE)。
  > README 原文：“Last updated: 2026-11-06”；“research preview”；“ONNX, TorchScript, and C++ deployment | To be updated”。LICENSE 原文：“Apache License Version 2.0”。

- REAL-TSE baseline 与新 WeSep v0.1 区分：挑战方提供四个 BSRNN checkpoint，分别为因果/非因果及两种 speaker cue。它们基于 Libri2Mix-100 合成数据，以 16 kHz 训练 150 epoch；Libri2Mix 是英语语音数据。因果基线的 STFT 配置对应 24 ms 算法延迟；挑战 online 轨道以端到端不超过 100 ms 为约束。实际该 checkpoint 的块响应、参数量：未查到。来源：[REAL-TSE Challenge](https://real-tse.github.io/challenge/)。
  > 原文：“trained on the Libri2Mix-100 dataset”；“trained on 16 kHz audio”；online BSRNN 的 STFT 配置为“24 ms”；挑战端到端限制为“≤ 100 ms”。

- baseline Python 推理代码 README 推荐 Python 3.10、PyTorch/TorchAudio 2.7.1，checkpoint 通过注册团队邮件提供。Ke Zhang 编写的推理代码和模型参数按 Apache-2.0，可商用、修改、格式转换与再分发；WeSpeaker ECAPA 等第三方参数仍受各自上游许可约束。该仓库未提供官方 ONNX 推理包。来源：[REAL-TSE baseline README](https://raw.githubusercontent.com/REAL-TSE/wesep-real-tse/main/README.md)、[挑战 checkpoint 说明](https://real-tse.github.io/challenge/)。
  > baseline README 原文：“python=3.10”；checkpoint 通过 email 发给“registered teams”；参数许可为“Apache-2.0”，允许“commercial use, modification, format conversion, and redistribution”。

- REAL-TSE 是 2026 年面向真实对话的挑战集，覆盖普通话和英语，有 online 低延迟及 offline 两条轨道。它适合作为中文/英文真实场景评测资源，但不是日语评测集。来源：[挑战说明](https://arxiv.org/abs/2607.15198)、[REAL-T 项目页](https://real-tse.github.io/)。
  > 论文原文：“evaluates Mandarin and English recordings”；设有“Online track”与“Offline track”。

### 3.2 ClearerVoice-Studio

- 推理包当前列出的 TSE 预训练模型是 16 kHz 的 AV_MossFormer2_TSE_16K；模型卡称其从多说话人视频依据脸部信息提取语音，不符合仅音频麦克风输入。audio-only 训练目录提供 SpEx+ 非因果 WSJ0-2mix checkpoint；Hugging Face 模型卡标为 Apache-2.0。音频 checkpoint 的训练集为英语 WSJ0-2mix；专用模型采样率、实时延迟、参数量和 ONNX：未查到。代码仓库为 Apache-2.0。来源：[ClearVoice 推理 README](https://raw.githubusercontent.com/modelscope/ClearerVoice-Studio/main/clearvoice/README.md)、[TSE 训练 README](https://raw.githubusercontent.com/modelscope/ClearerVoice-Studio/main/train/target_speaker_extraction/README.md)、[SpEx+ 模型卡](https://huggingface.co/alibabasglab/log_wsj0-2mix_speech_SpEx-plus_2spk)、[代码 LICENSE](https://raw.githubusercontent.com/modelscope/ClearerVoice-Studio/main/LICENSE)。
  > 推理列表写“Audio-Visual Target Speaker Extraction (16kHz)”；训练页写“SpEx+ (Non-causal)”及“WSJ0-2mix”；模型卡写“License: apache-2.0”；代码许可标题为“Apache License Version 2.0”。

### 3.3 SpeakerBeam

- 官方仓库发布 SpeakerBeam 方法实现及 Libri2Mix wav8k/min 训练配方，Python 3.8.6 测试。训练与测试语料为英语 Libri2Mix，采样率配置为 8 kHz。LICENSE 仅授权在内部测试、分析和评估方法；商业再分发不在该授权范围内。流式延迟、参数量、正式预训练 ONNX 权重：未查到。来源：[README](https://raw.githubusercontent.com/BUTSpeechFIT/speakerbeam/main/README.md)、[LICENSE](https://raw.githubusercontent.com/BUTSpeechFIT/speakerbeam/main/LICENSE.txt)。
  > README 原文：“tested with Python 3.8.6”；数据路径含“wav8k/min”；LICENSE 限定“internally for the purposes of testing, analyzing, and evaluating”。

### 3.4 Personalized DeepFilterNet / DNS 与 PercepNet

- 普通 DeepFilterNet 是全带宽 48 kHz 语音增强框架，代码为 MIT 或 Apache-2.0 双许可。2024 年 pDeepFilterNet2 论文加入 ECAPA-TDNN 说话人嵌入实现个性化增强；测试模型 2.31M 参数、RTF 约 0.025。论文列出 DNS5 personalized 与 Mozilla Common Voice 训练材料，但未给目标语种拆分；模型输入采样率、算法延迟、可下载权重、权重许可及 ONNX 包：未查到。来源：[DeepFilterNet README](https://raw.githubusercontent.com/Rikorose/DeepFilterNet/main/README.md)、[代码许可](https://raw.githubusercontent.com/Rikorose/DeepFilterNet/main/LICENSE)、[pDeepFilterNet2 论文](https://arxiv.org/html/2404.08022)。
  > DeepFilterNet README 原文：“Full-Band Audio (48kHz)”。LICENSE：“Licensed under either of”；“Apache License, Version 2.0”；“MIT license”。论文原文：“personalize … within DeepFilterNet2”；材料含“DNS5 personalized dataset”与“Mozilla Common Voice”；表格给出“2.31” Params (M)、“0.025” RTF。

- Personalized PercepNet 是论文级音频目标人声分离：48 kHz、10 ms 帧、30 ms look-ahead；PPN-512 为 8.5M 参数、PPN-1024 为 26.5M 参数，i7-8565U 单核实时测试分别占 4.7% 和 17.2%。训练使用 LibriSpeech、VoxCeleb1/2；未找到中文或日文实测。公开代码/权重许可、可下载 checkpoint 和 ONNX：未查到。来源：[Personalized PercepNet 论文](https://arxiv.org/html/2106.04129)。
  > 论文原文：“10-ms frames with 30 ms of look-ahead”；处理“48 kHz speech”；模型用“LibriSpeech, VoxCeleb1 and VoxCeleb2”；参数为“8.5M”与“26.5M”。

### 3.5 2026 年新增项目

- DAE-TSE 于 2026 年发布推理代码和预训练权重；GitHub 仓库和 Hugging Face 模型卡均标注 Apache-2.0，模型卡语言标签为 English。README 标注官方推理代码与预训练权重于 2026-08-06 发布，11 月另发布 KCE 与 backbone checkpoint。它以目标说话人说过的关键词/部分转写生成 cue，不要求干净 enrollment 语音。公开 recipe 用英语 LibriMix 16 kHz；依赖 Python 3.10+、CUDA、PyTorch 2.9.1，并以 whole-utterance 模式训练/推理。参数量、低延迟流式支持和 ONNX：未查到。来源：[DAE-TSE README](https://github.com/GnafiY/DAE-TSE/blob/main/README.md)、[DAE-TSE LICENSE](https://github.com/GnafiY/DAE-TSE/blob/main/LICENSE)、[DAE-TSE Hugging Face 模型卡](https://huggingface.co/GnafiY/DAE-TSE)。
  > README 原文：“2026-08-06”；“Official inference code and pretrained weights released”；“using only keywords (partial transcription)”；环境要求“Python 3.10+”；recipe 使用“wav16k/min”；LICENSE 原文“Apache License Version 2.0”；模型卡列出“License: apache-2.0”“Training data: LibriSpeech”“English”。

- StarTSE 于 2026 年提出分块自回归流式 TSE，在英语 Libri2Mix 上评估。论文摘要称其为面向 streaming TSE 的自回归模型；公开代码、模型权重、许可、采样率、参数量、固定延迟及 ONNX：未查到。来源：[StarTSE 论文](https://arxiv.org/abs/2604.19635)。
  > 论文原文：“the first autoregressive (AR) models tailored for streaming TSE”；实验使用“Libri2Mix”。

备注（推断）：现有公开方案中，REAL-TSE baseline 有可复现 Python 权重但还需自行处理部署和实时性能；ClearerVoice 的就绪 TSE 推理模型需要视频；SpeakerBeam 许可不满足商业再分发；DeepFilterNet 个性化和 PercepNet 证据主要是论文。未发现一款已公开证明同时满足中文/日文、纯音频、用户声音 enrollment、Windows 实时、商业可分发和官方 ONNX 的候选。

## 4. 说话人 VAD / 门控（不是分离）

### 4.1 Nomo-PVAD

- Nomo-PVAD 接受目标 enrollment 与 16 kHz 流，每 160 ms 输出目标说话人概率；它是检测器，不输出分离后音频。仓库含推理代码和权重，但没有训练代码。模型架构表报告总参数 18.16M、FP16 权重 36.6 MB。其代码和微调权重标注 Apache-2.0；用于 enrollment 的 ERes2NetV2 声纹模型另从 ModelScope 获取，仓库标注上游 Apache-2.0。来源：[Nomo-PVAD README](https://github.com/tuya/nomo-pvad)。
  > 原文：“every 160 ms”；“without training code”；“18.16M”；“Apache-2.0”；“speech_eres2netv2_sv_zh-cn_16k-common”。

- PVAD 训练语料和训练语言：未查到。源仓库明确没有训练代码；它使用的上游 enrollment backbone 名称含 zh-cn，但这不能证明 PVAD 微调训练只用中文或覆盖了哪些语言。部署延迟方面，仓库公开的是 160 ms 输出间隔，没有本机毫秒实测；README 链接的技术报告现返回 404。仓库建议默认阈值 0.7，高拒绝误报场景 0.7–0.85，均衡 0.6，高召回 0.5–0.6。来源：[Nomo-PVAD README](https://github.com/tuya/nomo-pvad)、[README 所链技术报告](https://tuya.com/model/doc/pvad)。
  > 原文：“threshold: 0.7”；技术报告页面返回 404。

### 4.2 Mellonella

- Mellonella 组合 DFN3 降噪、VAD、ECAPA-TDNN 声纹判断与 F0 辅助分数，再对音频做开关门控。文档推荐 θ_pass=0.30、θ_learn=0.80、α=0.8、β=0.2；同时说重叠说话时接受一些其他说话人泄漏。它不是逐时频点提取目标声纹的连续 TSE。来源：[README](https://raw.githubusercontent.com/penta2himajin/mellonella/main/README.md)、[gating.md](https://github.com/penta2himajin/mellonella/blob/main/docs/gating.md)。
  > gating 原文：“θ_pass … 0.30”；“θ_learn … 0.80”；“Some leakage … is acceptable”。

- 架构文档给出 48 kHz 输入/输出、16 kHz 决策；启用降噪时估计输出延迟约 45–65 ms，关闭时约 15–35 ms；说话人决策刷新间隔为 250–500 ms。另有 Linux x86_64 两 vCPU、ORT 1.25.1 benchmark：处理 2 秒音频的 sync offline path 为 101 ms，async path 为 97 ms；这是整段离线处理时间，不等于流式输出延迟。来源：[architecture.md](https://github.com/penta2himajin/mellonella/blob/main/docs/architecture.md)、[benchmarks.md](https://raw.githubusercontent.com/penta2himajin/mellonella/main/docs/benchmarks.md)。
  > 文档原文：“Total … NS on … ~45–65 ms”；“Decision-update interval: 250–500 ms”。benchmark 输入“2 s @ 16 kHz”，async “97 ms”。

- 项目 README 仍称 “Phase 1 PoC”、Python PoC、Rust + ONNX Runtime port 是未来工作；但同仓 architecture/benchmarks 已记录 Rust streaming API 与 Rust ONNX 微基准。当前成熟度说明存在文档不同步。来源：[README](https://raw.githubusercontent.com/penta2himajin/mellonella/main/README.md)、[架构文档](https://github.com/penta2himajin/mellonella/blob/main/docs/architecture.md)、[benchmarks.md](https://raw.githubusercontent.com/penta2himajin/mellonella/main/docs/benchmarks.md)。
  > README 原文：“API unstable, not production-ready”；benchmarks 记录 Rust “StreamingPipeline”。

备注（推断）：Nomo-PVAD 和 Mellonella 可作为“现在是不是目标本人在说话”的门控线索，不能替代“多人同时说话时只生成本人波形”的提取器。按其公开更新间隔，语音转换应用仍需处理短时误判和门控切换；Nomo-PVAD 的 160 ms 概率间隔不等于完整端到端延迟。

## 5. 目标说话人提取的跨语言敏感性

- VoxLock 论文直接说明 English-trained；公开结果覆盖 Krisp 电话录音和 AMI，而未报告中文或日文量化表现。REAL-TSE 2026 评测集覆盖普通话和英语，未覆盖日语。来源：[VoxLock 论文限制](https://arxiv.org/html/2610.40727)、[REAL-TSE 论文](https://arxiv.org/abs/2607.15198)。
  > REAL-TSE 原文：“Mandarin and English recordings”；VoxLock 原文：“English-trained”。

- 一项英文训练、普通话测试的双说话人分离与去混响实验，对照英文训练/英文测试的同模型结果：目标可懂度的 ESTOI 增益低 1.8 个百分点；STOI 增益低 2.9–4.9 个百分点；ΔSDR 低 1.5–1.8 dB。PESQ 增益反而高 0.1–0.2；该论文对主观可懂度未发现语言与处理的显著交互作用。因此证据显示有客观指标落差，但不能概括成“英语模型在中文必然失效”。这项实验不是 VoxLock，也不是相同的现代 BSRNN。来源：[JASA/PMC 论文](https://pmc.ncbi.nlm.nih.gov/articles/PMC8637753/)。
  > 论文原文将比较称为“training on English-language speech materials and testing on Mandarin-language speech materials”；表 II 给出 ESTOI 差 −1.8、STOI 差 −2.9/−4.9、ΔSDR 差 −1.5/−1.8。

- Mellonella 文档中的多语种门控测试报告，单一 θ_pass=0.30 时 ja TPR=0.59、zh-CN FPR=0.33；启用 AS-Norm 后 ja TPR 从 0.67 到 0.85，但 zh-CN FPR 从 0.23 增到 0.42。作者同时标注 cohort 含测试说话人的结构问题仍在修正中。该结果是项目自述 PoC 测量，不是同行评审模型比较。来源：[Mellonella gating.md](https://github.com/penta2himajin/mellonella/blob/main/docs/gating.md)。
  > 原文：“ja TPR = 0.59”；“zh-CN FPR = 0.33”；“in progress”。

备注（推断）：跨语言风险应按目标模型和实际中文/日语设备录音分别测量。公开的英语到普通话实验没有证明目标提取在中文不可用；它说明了指标可能发生变化。当前资料没有足够的日语 TSE 定量证据。门控模型的 ja/zh-CN 数据则显示全局阈值可能带来相反的漏检与误放风险。

## 6. 同类商业产品的官方功能表述

以下只记录厂商或产品官方页面的公开文案，不据此推测内部模型或结构。

- Krisp 的 Background Voice Cancellation 产品 PDF 声称会检测并取消附近其他人声，只留下主说话人；页面同时写明需佩戴耳机且处于封闭空间。来源：[Krisp 官方产品 PDF](https://resources.krisp.ai/hubfs/One%20Pager/Krisp-Background-Voice-Cancellation.pdf)。
  > 原文：“detects and cancels all other nearby human voices, resulting in only the primary speaker’s voice”。

- NVIDIA Broadcast FAQ 将麦克风功能称为 Noise Removal，描述为移除令人分心的背景声音；另列 Room Echo Removal 过滤回声和混响。该 FAQ 没有在这两项说明中声称“只保留注册目标说话人”。来源：[NVIDIA Broadcast FAQ](https://www.nvidia.com/en-us/geforce/broadcasting/broadcast-app/faq/)。
  > 原文：“Remove distracting background sounds”；“filter out echo and reverb”。

- 大饼 AI 变声中国区 App Store 版本记录宣称“有效过滤周围人声与环境杂音”，并称早期智能降噪能过滤“环境杂音及部分人声”。这是产品页面文案，未给可比测试指标或技术规格。来源：[App Store 官方产品页](https://apps.apple.com/cn/app/%E5%A4%A7%E9%A5%BCai%E5%8F%98%E5%A3%B0/id6754679552)。
  > 原文：“有效过滤周围人声与环境杂音”；“有效过滤环境杂音及部分人声”。

备注（推断）：产品宣传中的“背景人声过滤”范围和效果不能直接映射为 RVC Fabric 所需的 enrollment-conditioned TSE；公开文案本身没有提供算法、延迟、跨语言或目标缺席误放测试数据。
