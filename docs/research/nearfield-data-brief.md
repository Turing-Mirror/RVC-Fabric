# 调研任务：近场人声模型的训练数据与 FastEnhancer 训练方法

用途：训练一个流式语音增强模型（FastEnhancer 结构，16 kHz），保留近处本人干声，去掉远处或带混响的他人声音和噪声。模型随商业软件分发，因此**所有数据必须允许商业用途**（训练出的权重随产品分发）。

只输出原始事实，附原文引用和链接；个人解读少写并标明「解读」。结果写进本文件末尾「调研结果」一节。

## 要查的事

1. 干净人声数据集，中文、日文、英文各至少两个候选。每个写：许可证原文（名称与链接）、是否允许商用、是否要求署名、总时长、采样率、录音条件（近讲、无混响程度）、下载地址（Hugging Face、OpenSLR 等，能直接 wget 的最好）、压缩包大小。候选包括但不限于：Mozilla Common Voice、LibriTTS-R、AISHELL-3、DNS Challenge clean speech、VCTK、JVS、JSUT、ReazonSpeech、Emilia、MLS、EARS。明确标出禁止商用（NC、仅研究）的。
2. 噪声数据集：DNS Challenge noise、FSD50K、MUSAN、DEMAND、WHAM! noise、AudioSet 衍生等。同样写许可证、是否可商用、大小、下载地址。FSD50K 这类逐条许可的，写清如何筛出可商用的部分。
3. 房间脉冲响应：真实 RIR 数据集（如 DNS 带的 RIR、OpenSLR SLR26/28、BUT ReverbDB、MIT IR Survey）的许可证；以及用 pyroomacoustics、gpuRIR 模拟 RIR 的现行版本与安装方式。
4. FastEnhancer（github.com/aask1357/fastenhancer）：仓库中的训练配置（各尺寸的 channels、rf 块数、n_fft、hop、损失函数、优化器、学习率、batch、训练步数）、数据集准备脚本、ONNX 流式导出脚本、依赖版本；论文报告的训练时长与 GPU。引用配置文件原文。
5. 「近场／主说话人增强」「去除背景人声」的公开论文或开源项目（不需注册声音的），各写一句做法和链接。
6. Google Colab 各 GPU（T4、L4、A100、H100、G4）每小时计算单元消耗和分配的 CPU 核数、内存，引用官方或可信来源。

## 调研结果

核查日期：2026-12-01。以下区分数据、标注、源码和训练配置的许可；未找到可靠依据的字段写明「未核实」或「未报告」。下载大小保留发布页的单位；标为「HEAD」的字节数来自本次 HTTP 200 响应的 `Content-Length`，不代表已完整下载并校验大文件。本次没有训练模型或分配付费 Colab 实例。

### 1. 干净人声数据

#### 1.1 许可证的共同条款

| 许可证原文 | 商用 | 署名及分发条件 |
| --- | --- | --- |
| [Apache License, Version 2.0](https://www.apache.org/licenses/LICENSE-2.0) | 允许。 | 分发许可材料或其衍生作品时保留许可证、相关版权及归属声明；存在 NOTICE 时按第 4 节保留。 |
| [CC0 1.0 Universal](https://creativecommons.org/publicdomain/zero/1.0/legalcode) | 允许；官方说明包含 “even for commercial purposes”。 | 不附带版权署名条件；数据入口另列的访问条件仍需单独记录。 |
| [Creative Commons Attribution 4.0 International](https://creativecommons.org/licenses/by/4.0/legalcode) | 允许；官方说明包含 “for any purpose, even commercially”。 | 分享许可材料及其改编材料时署名、链接许可并注明修改。 |
| [Creative Commons Attribution-ShareAlike 3.0 Unported](https://creativecommons.org/licenses/by-sa/3.0/legalcode) | 允许。 | 署名；分享改编材料时适用相同许可要求。 |
| [Creative Commons Attribution-NonCommercial 4.0 International](https://creativecommons.org/licenses/by-nc/4.0/legalcode) | **不允许商业使用。** | 署名不能代替商业授权。原文：“You may not use the material for commercial purposes.” |

这些条款适用于各自定义的许可材料、改编材料或衍生作品；下列数据页大多没有另行规定「训练权重」的许可归属，不能据此统一断言权重必须开源或完全没有分发义务。

#### 1.2 中文

| 数据集 | 许可原文、商用、署名 | 时长、采样率、录音条件 | 下载与压缩包大小 |
| --- | --- | --- | --- |
| **AISHELL-3** | [OpenSLR SLR93](https://www.openslr.org/93/) 原文：“License: Apache License v.2.0”。**允许商用**；保留 Apache-2.0 相关声明。 | 约 **85 h、218 人、88,035 条**；44.1 kHz、16 bit；安静室内，高保真麦克风距说话人 **20 cm**。论文未给出无混响保证或统一 RT60。[论文 §2](https://arxiv.org/html/2010.11567v1#S2) | [data_aishell3.tgz](https://www.openslr.org/resources/93/data_aishell3.tgz)；页面 19G；HEAD **19,057,141,777 B**。公开直链。 |
| **AISHELL-1** | [OpenSLR SLR33](https://www.openslr.org/33/) 原文：“License: Apache License v.2.0”。**允许商用**；保留相关声明。论文也明确写明 Apache 2.0；资源页正文的 “free for academic use” 没有写成仅限学术。[论文](https://arxiv.org/html/1709.05522v1) | 论文表述为 **170+ h、400 人**；公开麦克风录音下采样至 **16 kHz、16 bit**；安静室内。原始采集同时使用高保真麦克风和手机，不能将全部设备条件都写成无响室近讲；未报告统一 RT60。 | [data_aishell.tgz](https://www.openslr.org/resources/33/data_aishell.tgz)，页面 15G，HEAD **15,582,913,665 B**；[补充词典等](https://www.openslr.org/resources/33/resource_aishell.tgz)，页面 1.2M。 |
| **Common Voice 中文 `zh-CN`** | **CC0-1.0，可商用，无版权署名要求**；另有禁止识别说话人及重新托管/分享数据的入口条款，见 1.4。 | 最新核实版本 27.0：**1,074.96 h，总验证时长 240.11 h**；MP3；众包录音，无统一近讲距离、无响室或低混响保证。 | 官方 Mozilla Data Collective 入口，需按入口流程取得下载权限；归档 **22,978,420,467 B，约 21.40 GiB**。详见 1.4。 |

#### 1.3 日文

| 数据集 | 许可原文、商用、署名 | 时长、采样率、录音条件 | 下载与压缩包大小 |
| --- | --- | --- | --- |
| **Common Voice Japanese `ja`** | [官方 27.0 数据页](https://mozilladatacollective.com/datasets/cmu5xbhnf00fmnq07z9p3aa70)：“CC0-1.0”。**可商用，无版权署名要求**；有额外入口条款，见 1.4。 | **726.23 h，总验证时长 372.60 h**；MP3，采集设备及环境不统一，不保证干声。 | 官方页归档名 `common-voice-scripted-speech-27-0-japane-ea5ad4e9.tar.gz`；**15,417,014,005 B，约 14.36 GiB**，门户标为 14.36 GB；需通过 Mozilla Data Collective 下载。 |
| **Emilia-YODAS 日文子集** | [发布者数据卡](https://huggingface.co/datasets/Amphion/Emilia-Dataset#notes) 将 **Emilia-YODAS** 指定为 **CC BY 4.0，可商用，需署名**。原文片段：“Emilia-YODAS dataset under the CC-BY license”。这不是原 Emilia 的许可。 | 日文约 **1.1k h**；Emilia-YODAS 全部语言约 **113.9k h**；24 kHz、MP3/WebDataset。由网络音视频经分离、说话人分段、VAD 和质量筛选得到，不是原始无响室录音。[处理方法](https://arxiv.org/html/2501.15907v1#S3) | 同一 HF 仓库，路径选择 `Emilia-YODAS/JA/*.tar`；数据卡列整个 Emilia-YODAS 为 **2.1 TB、1,983 个 tar**，未单列 JA 总包大小；需 HF 账户并接受访问条款。 |
| **JSUT v1.1** | [作者原始条款](https://sites.google.com/site/shinnosuketakamichi/publication/jsut) 对**音频**列出学术研究、非商业研究和个人使用。原文：“Non-commercial research, including research conducted within commercial organizations”。**公开下载许可不直接允许商用，须另行联系授权**。文本的 CC BY-SA 等许可不能套用到音频；商业署名要求须以另行协议为准。 | **10 h、1 位女性**；48 kHz；作者明确为无响室录音。麦克风距离未在页面给出。 | 作者页提供 Google 下载及备用 Drive 链接；**2.7 GB**。不是无条件匿名 wget 直链。 |
| **JVS** | [作者原始条款](https://sites.google.com/site/shinnosuketakamichi/research-topics/jvs_corpus) 对**音频**也是学术、非商业研究和个人使用；原文：“If you want to use for commercial purposes, please see below.” **需另行商业授权**；标签的 CC BY-SA 4.0 不等于音频商用授权。公开音频不得整体再分发。 | **30 h、100 位专业说话人**；公开版 **24 kHz**，录音棚；包含普通、耳语及假声。作者另提可商谈的 48 kHz/24 bit 高质量版本，不能与公开版混写。 | 作者页的 Google Drive zip，**3.5 GB**。 |
| **ReazonSpeech** | [官方数据卡](https://huggingface.co/datasets/reazon-research/reazonspeech) 指定 [CDLA-Sharing-1.0](https://cdla.dev/sharing-1-0/)，同时要求用途限于日本著作权法第 30-4 条。原文片段：“SOLELY FOR THE PURPOSE OF JAPANESE COPYRIGHT ACT ARTICLE 30-4”。**有用途条件，不能写成面向任意地域和用途的无条件商业音频授权**。CDLA §3.1 要求发布数据时保留归属；§3.5 对计算结果本身不附加义务或限制。 | 当前卡为 **35,000+ h、16 kHz FLAC**；日本地面电视节目，非纯干净人声库，可能有背景音乐、多人声及混响。 | HF 官方仓库受访问条件约束；卡列 tiny **600 MB/8.5 h**、small **6 GB/100 h**、medium **65 GB/1,000 h**、large **330 GB/5,000 h**、all **2.3 TB/35,000 h**。 |

**解读：**日文已列出两个公开许可允许商业使用的候选（Common Voice、Emilia-YODAS），但二者都没有无响室近讲保证；JSUT、JVS 虽更符合干净录音条件，其公开音频许可不能直接用于本任务的商业训练。Emilia-YODAS 与原 Emilia 必须按目录区分。

#### 1.4 Common Voice 的版本、时长与下载变化

[官方数据文档](https://common-voice.github.io/common-voice-docs/en/datasets/) 原文：“As of Common Voice 23.0, all Common Voice datasets are exclusively available for download through Mozilla Data Collective!” 数据语言包许可为 CC0。当前核实版本为 **`cv-corpus-27.0-2026-09-11`**；不能继续把旧版本 HF 仓库视作最新官方完整下载源。

以下时长及精确字节数来自 [Mozilla 官方 27.0 清单](https://github.com/common-voice/cv-dataset/blob/65ca2460d5e686ea03902a932bbca09b322dc4b0/datasets/scripted-speech/cv-corpus-27.0-2026-09-11.json)，不是把全量时长当作已验证可用时长。

| 语言 | 总时长 | 已验证时长 | 归档字节数 | 约合 GiB |
| --- | --- | --- | --- | --- |
| 中文 `zh-CN` | 1,074.96 h | 240.11 h | 22,978,420,467 | 21.40 |
| 日文 `ja` | 726.23 h | 372.60 h | 15,417,014,005 | 14.36 |
| 英文 `en` | 3,795.90 h | 2,826.80 h | 94,956,262,763 | 88.43 |

[官方目录](https://commonvoice.mozilla.org/en/datasets) 提供各语言入口。发布格式是 MP3；本次核实的官方清单和入口未给出全体文件统一采样率，**不将其写成统一的 16 kHz PCM**。录音由志愿者通过不同设备和环境提交，验证票不是无混响质量认证。

[日文 27.0 入口的使用条款](https://mozilladatacollective.com/datasets/cmu5xbhnf00fmnq07z9p3aa70) 还禁止试图识别说话人，以及重新托管或重新分享该数据集。该限制针对数据访问/传播，与 CC0 没有版权署名要求应分别记载；本次未登录或生成个人下载 URL。

#### 1.5 英文及多语言候选

| 数据集 | 许可原文、商用、署名 | 时长、采样率、录音条件 | 下载与压缩包大小 |
| --- | --- | --- | --- |
| **LibriTTS-R** | [OpenSLR SLR141](https://www.openslr.org/141/) 原文：“License: CC BY 4.0”。**可商用、需署名**；资源页另要求引用数据论文。 | 约 **585 h、24 kHz**；由 LibriVox 派生，使用 **Miipher** 恢复模型改善 LibriTTS 音质；样本组成与 LibriTTS 一致。不是新采集的无响室干声，也没有统一近讲距离。 | [train_clean_100.tar.gz](https://www.openslr.org/resources/141/train_clean_100.tar.gz)：页面 8.1G、HEAD **8,129,817,509 B**；[train_clean_360.tar.gz](https://www.openslr.org/resources/141/train_clean_360.tar.gz) 28G；[train_other_500.tar.gz](https://www.openslr.org/resources/141/train_other_500.tar.gz) 46G。dev_clean 1.3G、dev_other 975M、test_clean 1.2G、test_other 1.0G；[恢复失败清单](https://www.openslr.org/resources/141/libritts_r_failed_speech_restoration_examples.tar.gz) 106K。子集名称来自 LibriSpeech，不应直接当成 LibriTTS-R 的实测时长。 |
| **VCTK 0.92** | [官方 README 的 COPYING](https://datashare.ed.ac.uk/server/api/core/bitstreams/bb7edd96-5d96-4c0e-8989-1e45597e7b72/content) 指定 **CC BY 4.0，可商用、需署名**。原文片段：“Creative Commons License: Attribution 4.0 International”。不要照抄 DNS README 对旧 VCTK 的 ODC-By 描述来覆盖 0.92。 | 约 **44 h 独立语音内容、110 人**；发布版48 kHz/16 bit，原录音96 kHz/24 bit；DPA4035 与 Sennheiser MKH800 双麦克风，半无响室；未在发布页给出统一嘴麦距离。[录音说明](https://datashare.ed.ac.uk/handle/10283/3443)、[时长对照表](https://sp-uhh.github.io/ears_dataset/) | [官方 ZIP 直链](https://datashare.ed.ac.uk/server/api/core/bitstreams/535f4286-e54c-4038-838c-a02285e32cb2/content)，页面 **10.94 GB**，HEAD **11,747,302,977 B**。双麦克风版本不是两倍的独立说话内容。 |
| **MLS English** | [OpenSLR SLR94](https://www.openslr.org/94/)：“License: CC BY 4.0”。**可商用、需署名**。 | 英文约 **44.5k h**；全库约50k h，8种语言，**没有中文或日文**；16 kHz；LibriVox 有声书、不同录音环境，不保证近讲无混响。[论文](https://arxiv.org/html/2012.03411v1) | [FLAC tar.gz](https://dl.fbaipublicfiles.com/mls/mls_english.tar.gz) **2.4T**；[Opus tar.gz](https://dl.fbaipublicfiles.com/mls/mls_english_opus.tar.gz) **651G**；官方页另有100GB分卷清单。Opus版是另一种有损编码，不能当作同等 PCM 母版。 |
| **Common Voice English** | **CC0-1.0，可商用、无版权署名要求**；额外入口条款见1.4。 | 27.0总计 **3,795.90 h**，已验证 **2,826.80 h**；MP3，录音环境不统一。 | 官方 Mozilla Data Collective；**94,956,262,763 B，约88.43 GiB**。 |
| **EARS** | [发布者 LICENSE](https://github.com/facebookresearch/ears_dataset/blob/main/LICENSE) 首行为 “Attribution-NonCommercial 4.0 International”。**CC BY-NC 4.0，禁止商用，需署名；不纳入商业训练数据。** | **100 h、107人、48 kHz**；无响室，麦克风距人约1 m；覆盖耳语、叫喊、情绪和自由发言。[原始论文](https://www.isca-archive.org/interspeech_2024/richter24_interspeech.pdf) | [官方 release](https://github.com/facebookresearch/ears_dataset/releases/tag/dataset)，107个说话人 ZIP；本次 GitHub API 文件大小合计 **69,165,795,600 B**。单包示例 [p001.zip](https://github.com/facebookresearch/ears_dataset/releases/download/dataset/p001.zip) **592,079,092 B**。 |
| **原 Emilia / Emilia-Large 中的 Emilia 部分** | [官方数据卡 Notes 与访问条款](https://huggingface.co/datasets/Amphion/Emilia-Dataset#notes) 明确原 Emilia **CC BY-NC 4.0，仅非商业用途**，尽管 HF 顶部标签为 `cc-by-4.0`。**禁止商用，需署名**；不能用顶部标签覆盖细分语料条款。 | 当前原 Emilia约 **101.7k h**，其中中49.9k、英46.8k、日1.7k h；24 kHz；网络节目、访谈、播客等，经自动分离和质量筛选，不保证原始干声。 | 同一官方 HF 仓库的 `Emilia/` 目录；数据卡列 **2.4 TB、2,360 tar**。Emilia与Emilia-YODAS合计215.6k h，不能把两部分都标成可商用。 |

#### 1.6 DNS Challenge clean speech

[DNS 官方 README 的 Dataset licenses](https://github.com/microsoft/DNS-Challenge#dataset-licenses) 明确数据沿用上游条款，原文：“The datasets are provided under the original terms that Microsoft received such datasets.” **仓库代码的 MIT 不是所有音频的统一许可。**

- **英语 read_speech**：DNS3论文记录约 **562.72 h**，来自LibriVox，有主观质量筛选，16 kHz宽带版及48 kHz全带版；原始质量和混响程度不统一。[DNS3论文 §3](https://arxiv.org/html/2101.01902v1#S3)；[LibriVox 的公共领域说明](https://librivox.org/pages/public-domain/)声明在美国属于公共领域，并要求美国以外使用者核查当地版权。它不是全球统一的CC0授权；无CC-BY式署名条件，但地域边界仍应保留。
- **中文 mandarin_speech**：DNS3论文将来源列为THCHS-30与AISHELL，Apache-2.0；论文列185.41 h。该数值是论文对应版本统计，不能代替当前归档重算；与单独下载AISHELL的训练集存在来源重叠。
- **整个 clean 目录**还有CREMA-D、PTDB-TUG、VocalSet、VoxCeleb、VCTK等不同来源及许可，不能统一标成CC0、CC BY或MIT。DNS3论文总时长表、后续扩展说明及当前多语言目录覆盖范围不同，本节不拼成一个虚构的统一最新小时数。

[官方 DNS3 下载脚本](https://github.com/microsoft/DNS-Challenge/blob/master/download-dns-challenge-3.sh) 的宽带直链及本次HEAD大小：

| 部分 | 直链 | 压缩字节数 | README中的解压大小 |
| --- | --- | --- | --- |
| 英语 read_speech | [datasets.clean.read_speech.tar.bz2](https://dns3public.blob.core.windows.net/dns3archive/datasets/datasets.clean.read_speech.tar.bz2) | 41,108,774,930 B | 61G |
| 中文 mandarin_speech | [datasets.clean.mandarin_speech.tar.bz2](https://dns3public.blob.core.windows.net/dns3archive/datasets/datasets.clean.mandarin_speech.tar.bz2) | 12,785,490,145 B | 21G |

官方脚本默认只请求HTTP头，实际下载命令是注释状态；无需Git LFS。DNS5的整个clean_fullband解压约827G、噪声58G、RIR5.9G，**这些是解压大小，不是各自压缩包大小**。[DNS5目录说明](https://github.com/microsoft/DNS-Challenge#data-info)

### 2. 噪声数据

| 数据集或子集 | 许可、商用、署名 | 内容、大小与下载 |
| --- | --- | --- |
| **DNS Challenge noise** | [微软列出的上游许可](https://github.com/microsoft/DNS-Challenge#dataset-licenses) 区分AudioSet、Freesound和DEMAND；不是统一MIT。Freesound原文：“Only files with CC0 licenses were selected”，该部分**CC0可商用，无版权署名要求**。AudioSet部分的音频授权问题见本表后说明。 | DNS3论文的噪声约 **181 h**；16 kHz宽带版[noise.tar.bz2](https://dns3public.blob.core.windows.net/dns3archive/datasets/datasets.noise.tar.bz2)，HEAD **15,326,402,926 B**、解压20G。DNS5全带噪声解压58G；[官方脚本](https://github.com/microsoft/DNS-Challenge/blob/master/download-dns-challenge-5-noise-ir.sh)写压缩噪声约39GB，并将 `audioset_000…006` 与 `freesound_000…001` 分包。 |
| **FSD50K v1.0** | [发布者许可说明](https://zenodo.org/records/4060432) 原文：“Each clip has its own license”。整个整理成果为 **CC BY 4.0**；音频逐条为CC0、CC BY **3.0**、CC BY-NC **3.0**或Sampling+1.0。**只筛CC0/CC BY的部分可作为一般商用候选**；BY需署名，NC禁止商用；Sampling+不等同CC BY。页面还要求商业使用者联系作者，该联系尚未发生。 | **51,197条、108.3 h、44.1 kHz/16 bit单声道**。附件总计约 **24.7 GB**；dev音频6分卷约18.4GB，eval音频2分卷约6.3GB；[metadata.zip](https://zenodo.org/records/4060432/files/FSD50K.metadata.zip?download=1) **6,700,838 B**；[ground_truth.zip](https://zenodo.org/records/4060432/files/FSD50K.ground_truth.zip?download=1) **334,701 B**；[doc.zip](https://zenodo.org/records/4060432/files/FSD50K.doc.zip?download=1) **6,984 B**。[全部文件](https://zenodo.org/records/4060432#files)提供匿名直链。 |
| **MUSAN** | [OpenSLR SLR17](https://www.openslr.org/17/) 总体为 **CC BY 4.0**；[原始论文 §2](https://arxiv.org/html/1510.08484v1#S2)说明只纳入可商业使用的内容，并在每个子目录的LICENSE逐条连接录音、许可与归属。原文：“we only include content that allows for commercial use”。**可商用，按具体来源保留署名**；不能丢弃子目录许可而只留一个总标签。 | 全库约 **109 h、16 kHz WAV**，包含约60h语音、42h31m音乐、**6h/929条噪声**；6h噪声不含可理解的语音，但可能有含混人群声。[musan.tar.gz](https://www.openslr.org/resources/17/musan.tar.gz)，页面11G，HEAD **11,086,114,085 B**。 |
| **DEMAND** | [官方Zenodo记录](https://zenodo.org/records/1227121)正文声明 **CC BY-SA 3.0**，但页面底部Rights元数据写 **CC BY 4.0**；两者均允许商用，均要求署名，前者另有相同方式共享条件。**保留这一冲突，不能仅抄元数据删除SA条件**。 | 多环境16通道噪声；16/48kHz分别提供。该记录附件总计 **7.4GB**，包括两种采样率，不能算作7.4GB独立录音。[DKITCHEN_16k.zip](https://zenodo.org/records/1227121/files/DKITCHEN_16k.zip?download=1) **110.5MB**；对应48k版337.0MB；其余环境见官方文件表。 |
| **WHAM! noise / WHAM!48kHz** | [官方页面](http://wham.whisper.ai/)将噪声数据指定为 **CC BY-NC 4.0**，原文许可名：“Creative Commons Attribution-NonCommercial 4.0 International License”。**禁止商用，需署名，不纳入商业训练。**使用其WSJ0混音版本还涉及另行取得的WSJ0许可。 | 原版[wham_noise.zip](https://my-bucket-a8b4b49c25c811ee9a7e8bba05fa24c7.s3.amazonaws.com/wham_noise.zip)标为 **17GB，解压35GB**；[high_res_wham.zip](https://my-bucket-a8b4b49c25c811ee9a7e8bba05fa24c7.s3.amazonaws.com/high_res_wham.zip)标为 **68.1GB，解压76GB**；原始环境噪声在湾区商业场所录制，48k版本另有分卷清单。官方HTTP页面本次可读取，HTTPS网页抓取超时；许可和链接由HTTP原页核实。 |
| **AudioSet及基于它抓取的音频** | [Google官方入口](https://research.google.com/audioset/download.html)列 **数据CC BY 4.0、ontology CC BY-SA 4.0**；入口实际提供YouTube片段索引CSV及预计算特征，**没有对全部YouTube原始声轨给出统一商业音频授权**。标注/特征可依相应许可使用、需署名；原声及第三方音频镜像的商用权限**未确认**。 | 官方提供约208万条片段索引；预计算128维特征包 **2.4GB**，不是可直接混进训练样本的WAV噪声库。[官方features.tar.gz](https://storage.googleapis.com/us_audioset/youtube_corpus/v1/features/features.tar.gz)。任何衍生库都应区分它新增标注的许可与音频本身许可。 |

**DNS中的AudioSet部分：**微软README将其列为CC BY 4.0，而Google下载页明确列出的交付物是索引和特征；两份说明不能补出每条YouTube声轨的授权链。**解读：**在本任务“所有音频必须明确允许商业用途”的条件下，该部分不能与已明确CC0的Freesound分包一起记为已确认商用。

DNS5中可单独定位的Freesound归档为：

- [freesound_000.tar.bz2](https://dnschallengepublic.blob.core.windows.net/dns5archive/V5_training_dataset/noise_fullband/datasets_fullband.noise_fullband.freesound_000.tar.bz2)：HEAD **3,470,032,239 B**。
- [freesound_001.tar.bz2](https://dnschallengepublic.blob.core.windows.net/dns5archive/V5_training_dataset/noise_fullband/datasets_fullband.noise_fullband.freesound_001.tar.bz2)：HEAD **992,314,629 B**。

#### 2.1 FSD50K的实际筛选字段与数量

本次读取了官方metadata.zip中的两份JSON。结构为 `音频ID -> {title, description, tags, license, uploader}`；`license`是完整URL。实际仅出现下列四种URL：

| 逐条许可URL | dev数量 | eval数量 | 本任务的一般商用筛选 |
| --- | --- | --- | --- |
| `http://creativecommons.org/publicdomain/zero/1.0/` | 14,959 | 4,914 | 保留。 |
| `http://creativecommons.org/licenses/by/3.0/` | 20,017 | 3,489 | 保留并署名，记录的是BY **3.0**。 |
| `http://creativecommons.org/licenses/by-nc/3.0/` | 4,616 | 1,425 | 排除，NC禁止商用。 |
| `http://creativecommons.org/licenses/sampling+/1.0/` | 1,374 | 403 | 不纳入CC0/BY白名单，不能当作一般BY许可。 |

CC0+BY合计：**dev 34,976条，eval 8,403条，总计43,379条**。这是许可筛选后的文件数，**不是小时数，也不是训练集文件数**。dev还包含官方train/val划分，位于ground_truth的`dev.csv`；eval是评测划分。

筛选方法：先按JSON的`license`匹配上述两个可用URL，再与所需划分的`fname`连接；保留ID、标题、上传者、原许可URL及 `https://freesound.org/s/{ID}/` 来源。原音频文件名为 `{ID}.wav`。[字段和分割说明](https://zenodo.org/records/4060432)

以下为针对已核实字段的筛选示例，仅作为本节说明：

```python
import json
from pathlib import Path

allowed = {
    "http://creativecommons.org/publicdomain/zero/1.0/",
    "http://creativecommons.org/licenses/by/3.0/",
}
metadata_dir = Path("FSD50K.metadata")
for split in ("dev", "eval"):
    clips = json.loads(
        (metadata_dir / f"{split}_clips_info_FSD50K.json").read_text("utf-8")
    )
    selected = {
        fid: {
            "title": row["title"],
            "uploader": row["uploader"],
            "license": row["license"],
            "source": f"https://freesound.org/s/{fid}/",
        }
        for fid, row in clips.items()
        if row["license"] in allowed
    }
    print(split, len(selected))  # dev 34976；eval 8403
```

FSD50K的整体CC BY 4.0归属仍需保留；其发布页“商业使用请联系作者”的说明也应记录，不能把筛出43,379条写成已获得发布者额外商业确认。

### 3. 房间脉冲响应与模拟工具

#### 3.1 数据来源、真实/模拟区分及许可

| 来源 | 原始许可及商用条件 | 实测或模拟、下载和大小 |
| --- | --- | --- |
| **OpenSLR SLR26** | [资源页](https://www.openslr.org/26/)原文：“License: Apache 2.0”。**可商用，分发时保留相关声明。** | **全部是模拟RIR，不是真实录音RIR**。[sim_rir_16k.zip](https://www.openslr.org/resources/26/sim_rir_16k.zip)：页面178M，HEAD **178,818,025 B**；8k版128M。 |
| **OpenSLR SLR28** | [资源页](https://www.openslr.org/28/)：“License: Apache 2.0”。资源发布声明允许商用；保留包内原始来源及相关声明。 | **真实RIR、模拟RIR及噪声的混合包**，16kHz/16bit；实测来源包括RWCP、REVERB2014、Aachen AIR，另有MUSAN点声源噪声。[rirs_noises.zip](https://www.openslr.org/resources/28/rirs_noises.zip)：页面1.3G，HEAD **1,311,166,223 B**。不能将整包都统计为真实RIR。 |
| **DNS附带RIR** | [微软上游许可说明](https://github.com/microsoft/DNS-Challenge#dataset-licenses)将SLR26/28列为 **Apache-2.0**，不是MIT。 | DNS3论文给出 **3,076条实测、约115,000条模拟**，并提供 `isReal`、T60、C50元数据。[原始论文 §3.3–3.4](https://arxiv.org/html/2101.01902v1#S3.SS3)；[DNS3归档](https://dns3public.blob.core.windows.net/dns3archive/datasets/datasets.impulse_responses.tar.bz2) HEAD **252,146,443 B**，解压约4.3G。[DNS5归档](https://dnschallengepublic.blob.core.windows.net/dns5archive/V5_training_dataset/datasets_fullband.impulse_responses_000.tar.bz2) HEAD **264,965,552 B**，README解压约5.9G。DNS3统计不能直接当DNS5实测条数。 |
| **BUT ReverbDB** | [发布机构官方页](https://speech.fit.vut.cz/software/but-speech-fit-reverb-database)原文：“The database has CC-BY 4.0 license”。**可商用、需署名**；页面要求论文引用。 | 9个真实房间，每房31个麦克风，多个扬声器位置，提供距离及坐标元数据。仅需RIR/环境噪声/元数据可下载 [BUT_ReverbDB_rel_19_06_RIR-Only.tgz](http://merlin.fit.vutbr.cz/ReverbDB/BUT_ReverbDB_rel_19_06_RIR-Only.tgz)，官方标 **8.7GB**；LibriSpeech重放包117GB，是另一包。NIST/HUB5重放材料另有LDC资格限制，不能混入这个公开RIR包的许可结论。 |
| **MIT IR Survey / Traer–McDermott** | [原始MIT页面](https://mcdermottlab.mit.edu/Reverb/IR_Survey.html)没有列出数据许可证。本次检查官方ZIP未见LICENSE/COPYING/NOTICE/README，关联[作者代码仓库](https://github.com/jtraer/IR_Analysis_Synthesis)也未找到许可证声明。**商用权限未确认，不能因“MIT”校名推断为MIT License。** | 真实环境IR；页面称271条，统一声源与麦克风相距1.5m；[Audio.zip](https://mcdermottlab.mit.edu/Reverb/IRMAudio/Audio.zip) HEAD **11,660,005 B**。本次读取该ZIP实际数得 **270个WAV**；抽查 `h001_Bedroom_65txts.wav` 为32kHz、24bit、单声道。保留“页面271/归档270”的差异。 |

#### 3.2 pyroomacoustics

[PyPI当前发布](https://pypi.org/project/pyroomacoustics/)及其JSON元数据核实为 **0.10.1，2026-05-01发布，Python >=3.9**；[上游仓库](https://github.com/LCAV/pyroomacoustics)采用MIT许可。以镜像声源法和射线追踪模拟传播，核心计算有C++实现，可设置房间、材料、声源和麦克风位置。

当前可固定版本安装：

```bash
python -m pip install pyroomacoustics==0.10.1
```

这是CPU模拟工具；不能因为能运行于带GPU的Colab就称为CUDA RIR生成器。无对应wheel、需要从源码构建时须具备C++编译环境；本次只核实版本和上游安装方式，没有执行安装或性能测试。[官方安装资料](https://pyroomacoustics.readthedocs.io/en/pypi-release/)

#### 3.3 gpuRIR

[当前pyproject.toml](https://github.com/DavidDiazGuerra/gpuRIR/blob/06da27dd2621d0598bc63f5b279b96e96c501eb8/pyproject.toml)原文：`version = "1.2.0"`；本次核实master提交 **`06da27dd2621d0598bc63f5b279b96e96c501eb8`（2026-08-25）**。版本号来自仓库项目元数据，不据此宣称PyPI已有同名版本。

[README](https://github.com/DavidDiazGuerra/gpuRIR/blob/06da27dd2621d0598bc63f5b279b96e96c501eb8/README.md)及[LICENSE](https://github.com/DavidDiazGuerra/gpuRIR/blob/06da27dd2621d0598bc63f5b279b96e96c501eb8/LICENSE)为 **AGPL-3.0**，不是MIT或BSD；该许可并非禁止商用，但附带相应源码及网络使用条款。它是模拟器源码许可，不能据此给别人的实测RIR重新授权。

上游列出的构建条件包括NVIDIA CUDA Toolkit（含cuRAND）、C++11编译器，以及 **CMake >=3.23**；README列有Linux和Windows10测试。按其从GitHub源码安装方式，可固定到本次核实提交：

```bash
python -m pip install "cmake>=3.23"
python -m pip install "https://github.com/DavidDiazGuerra/gpuRIR/archive/06da27dd2621d0598bc63f5b279b96e96c501eb8.zip"
```

主要接口 `simulateRIR` 接受房间尺寸、墙面反射系数、声源/接收点位置、时长和采样率，并行生成多个位置的RIR；麦克风和声源指向性可配置。[接口说明](https://github.com/DavidDiazGuerra/gpuRIR/blob/06da27dd2621d0598bc63f5b279b96e96c501eb8/README.md#simulaterir)

### 4. FastEnhancer训练与流式导出

核查对象为[官方仓库](https://github.com/aask1357/fastenhancer)，本次main提交 **`85d98a689a85b956dec384f258b075859ca50263`（2026-10-12）**；下列配置链接固定到该提交。[源码LICENSE](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/LICENSE)为MIT，不能由此改变训练数据各自的许可。

#### 4.1 五种16kHz因果模型

`C1`为`model_kwargs.channels`；`C2`为`rnnformer_kwargs.channels`；RF块数为`rnnformer_kwargs.num_blocks`。五种模型均使用 **16,000Hz、n_fft=512、win_size=512、Hann窗**；窗口长度换算为32ms。hop是输入帧步长，不能与CPU处理时间或完整端到端延迟混为一谈。

| 尺寸及配置原文 | C1 | C2 | RF块数 | RF频带数freq | hop_size | hop换算 |
| --- | --- | --- | --- | --- | --- | --- |
| [Tiny / t.yaml](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/configs/fastenhancer/t.yaml) | 24 | 20 | 2 | 16 | 256 | 16ms |
| [Base / b.yaml](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/configs/fastenhancer/b.yaml) | 48 | 36 | 3 | 24 | 256 | 16ms |
| [Small / s.yaml](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/configs/fastenhancer/s.yaml) | 64 | 48 | 3 | 36 | 256 | 16ms |
| [Medium / m.yaml](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/configs/fastenhancer/m.yaml) | 96 | 72 | 4 | 48 | 160 | 10ms |
| [Large / l.yaml](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/configs/fastenhancer/l.yaml) | 128 | 96 | 5 | 64 | 100 | 6.25ms |

Tiny配置的两处原文摘录如下，其他字段见完整文件：

```yaml
model_kwargs:
    channels: 24
    kernel_size: [8, 3, 3]
    stride: 4
    rnnformer_kwargs:
        num_blocks: 2
        channels: 20
        freq: 16
```

```yaml
    n_fft: 512
    hop_size: 256
    win_size: 512
    window: hann
```

Medium配置原文包含 `hop_size: 160`，Large为 `hop_size: 100`。不能把所有尺寸都按256点hop导出或推理。

#### 4.2 损失、优化器、batch及训练步数

| 项目 | VoiceBank-DEMAND配方 `configs/fastenhancer/` | DNS在线混合配方 `configs/fastenhancer_dns/` |
| --- | --- | --- |
| 训练片段 | 32,000 samples，即2s。 | 同为32,000 samples；每epoch数据集长度配置为16,384。 |
| 损失 | 幅度MSE 0.3 + 复数MSE 0.2 + consistency 0.3 + 波形L1 0.2 + 可微PESQ 0.001。 | 前四项相同，**PESQ训练损失被注释关闭**；评测PESQ的配置仍可存在。 |
| 压缩 | 模型输入幂压缩0.3；consistency的compression也是0.3。 | 相同。 |
| 优化器 | AdamP；初始lr **0.002**；weight_decay **0.01**；wd_ratio **1.0**；betas **[0.95,0.999]**。 | 相同；不能简写为AdamW。 |
| 参数组 | GRU的weight_g及输出scale不做weight decay/projection；其他组显式指定channelwise/layerwise projection。 | 同类分组。 |
| 调度 | CosineAnnealingWarmup；**500个iteration warm-up**；eta_min **1e-6**。 | 相同。 |
| YAML的训练batch | T/B/S/M/L均为 **64**。 | T/B/S/M为 **64**；**L为16**。 |
| 训练长度 | **max_epochs=500**；没有固定max_steps。 | 同为500 epochs；不是500 steps。 |
| 其他 | fp16=True；clip_grad=null；seed=1。 | 相同；数据加载worker数与VBD配方不同。 |

损失的[Small配置原文](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/configs/fastenhancer/s.yaml)：

```yaml
    losses:
        mag_mse:
            weight: 0.3
        complex_mse:
            weight: 0.2
        consistency:
            weight: 0.3
            compression: 0.3
        wav_l1:
            weight: 0.2
        pesq:
            weight: 1.0e-3
```

优化器及调度的[Base配置原文摘录](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/configs/fastenhancer/b.yaml)：

```yaml
    optimizer: "AdamP"
    optimizer_kwargs:
        lr: 2.0e-3
```

```yaml
    scheduler: CosineAnnealingWarmup
    scheduler_kwargs:
        warmup_iterations: 500
        eta_min: 1.0e-6
        warn: False
```

训练轮数的[Large配置原文摘录](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/configs/fastenhancer/l.yaml)：

```yaml
    batch_size: 64
    print_interval: 1
    max_epochs: 500
    save_interval: 20
    fp16: True
```

[数据加载实现](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/utils/data/__init__.py)将YAML的batch_size直接用于**每个进程/GPU的DataLoader**；不是无条件的全局batch。官方[四GPU示例](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/docs/docs/train/fastenhancer.md)显式覆盖为每GPU16、总batch64：

```bash
CUDA_VISIBLE_DEVICES=0,1,2,3 python train.py \
  -n vbd/16khz/fastenhancer_l \
  -c configs/fastenhancer/l.yaml \
  -p train.batch_size=16 valid.batch_size=16 pesq.batch_size=4 \
  -f
```

[DNS Tiny配置](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/configs/fastenhancer_dns/t.yaml)原文包含 `length: 16384` 和 `reverb_prob: 0.0`；[DNS Large配置](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/configs/fastenhancer_dns/l.yaml)的batch_size是16。

**解读（按配置换算）：**总优化步数应按 `500 × len(train_loader)` 计算。DNS的16,384条/epoch不变时，单GPU batch64为256步/epoch、合计128,000步；单GPU按Large默认batch16为1,024步/epoch、合计512,000步；四GPU每卡16又回到全局64、合计128,000步。更改GPU数、batch或epoch长度后必须重算，不能把128,000写成所有模型固定训练步数。

DNS目录另有[Huge noncausal](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/configs/fastenhancer_dns/huge_noncausal.yaml)：模型名为 `fastenhancer.noncausal`，C1/C2=128/128，RF块6、freq64、n_fft512、hop100、batch16、500epochs。它是**非因果配置**，不属于上表五种流式因果模型。

#### 4.3 数据集准备脚本及现有混合目标

- **下载**：仓库[DNS数据说明](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/docs/docs/dataset/dns-challenge.md)指向微软DNS下载脚本；16kHz配方使用DNS3宽带训练数据和DNS1合成测试集。VBD配方使用[原始VoiceBank-DEMAND数据页](https://datashare.ed.ac.uk/handle/10283/2791)的clean/noisy配对文件。没有一个把本节全部候选自动下载并筛完商用许可的统一脚本。
- **重采样**：[scripts/resample.py](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/scripts/resample.py)有 `--to-sr`、`--from-dir`、`--to-dir` 参数；数据目录须在YAML中设置。不能沿用示例作者机器的 `/home/shahn/...` 路径。
- **普通WAV数据加载**：[utils/data/noise_suppression.py](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/utils/data/noise_suppression.py)用于已配对clean/noisy；[utils/data/ns_on_the_fly.py](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/utils/data/ns_on_the_fly.py)与[wrappers/ns_on_the_fly.py](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/wrappers/ns_on_the_fly.py)在线混合clean和noise。
- **分片准备**：[scripts/data/shard_speech.py](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/scripts/data/shard_speech.py)、[shard_noise.py](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/scripts/data/shard_noise.py)、[shard_dns_rir.py](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/scripts/data/shard_dns_rir.py)使用Lhotse/SHAR接口；另有 `shard_vctk.py` 和 `segment_ears.py` 等来源专用脚本。**脚本支持某数据集不代表该数据集可商用**，EARS仍为NC。SHAR支线还需要Lhotse，不能把最小VBD依赖表当作全部支线的完整环境锁定文件。
- **RIR及干声目标**：DNS配方默认reverb_prob=0。官方数据说明要求增加RIR时还要修改wrapper的keys与混合调用，并明确指出此时目标会成为**卷积后的语音**，不是干声；其原文为：“If you want to do dereverberation along with noise suppression, you have to implement on your own.” [原文](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/docs/docs/dataset/dns-challenge.md)

**解读：**官方现成DNS配方不能直接视为“保留近处本人干声、压制远处他人”的完整训练实现。它的模型结构可用于流式增强，但默认训练目标没有本人身份条件；仅打开RIR概率也不会自动得到去混响目标。

#### 4.4 ONNX流式导出及状态

| 脚本 | 本次源码行为 |
| --- | --- |
| [scripts/export_onnx.py](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/scripts/export_onnx.py) | wav2wav，模型包含STFT/iSTFT；当前调用 `torch.onnx.export(..., dynamo=True)`。输入为 `wav_in` 与 `cache_in_*`，输出为 `wav_out` 与 `cache_out_*`。当前导出使用hop_size长度输入块，STFT重叠部分保存在缓存。 |
| [scripts/export_onnx_spec.py](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/scripts/export_onnx_spec.py) | spec2spec，仅导出增强网络，STFT/iSTFT在外部执行；当前源码为 **dynamo=False**，不能照旧文档概括成torch.export。输入 `spec_in` 及缓存，输出 `spec_out` 及更新缓存。 |
| [scripts/test_onnx.py](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/scripts/test_onnx.py) | wav2wav流式推理及RTF测量；兼容旧模型n_fft长重叠输入，以及新模型hop_size长输入；读取输入形状选择分帧，输出延迟补偿为n_fft-hop_size。 |
| [scripts/test_onnx_spec.py](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/scripts/test_onnx_spec.py) | spec2spec流式推理及RTF测量；外部完成STFT/iSTFT。 |

按当前参数接口组织的Tiny导出示例，以下命令**未在本次调研中执行**：

```bash
TRAIN_NAME=vbd/16khz/fastenhancer_t
ONNX_FILE=onnx/fastenhancer_t.onnx

python -m scripts.export_onnx -n "$TRAIN_NAME" --onnx-path "$ONNX_FILE" --test-streaming
python -m scripts.export_onnx_spec -n "$TRAIN_NAME" --onnx-path onnx/fastenhancer_t_spec.onnx --test-streaming
python -m scripts.test_onnx --onnx-path "$ONNX_FILE" --n-fft 512 --hop-size 256
```

流式调用时需将每次 `cache_out_*` 反馈到下一次对应 `cache_in_*`；不能每帧重新初始化隐藏状态。Medium应使用hop160，Large应使用hop100；旧Tiny waveform发布模型可能是512点输入、256点输出，不能把输入长度误填成hop。[官方ONNX说明](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/docs/docs/onnx.md)

#### 4.5 依赖版本与论文训练成本

[官方训练安装说明](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/docs/docs/installation/training.md)列出的**已测试组合**为：

- **Python3.13 + PyTorch2.7.1 + CUDA Toolkit11.8**。
- **Python3.13 + PyTorch2.7.1 + CUDA Toolkit12.8**。
- torchaudio按PyTorch对应版本安装；示例为 `torch==2.7.1+cu128`、`torchaudio==2.7.1+cu128`。
- 其他训练依赖列有jupyter、notebook、matplotlib、tensorboard、scipy、librosa、unidecode、einops、cython、tqdm、pyyaml、pesq、pystoi、torch-pesq、torchmetrics；这些包在该安装说明中**未逐一锁版本**。
- [导出安装说明](https://github.com/aask1357/fastenhancer/blob/85d98a689a85b956dec384f258b075859ca50263/docs/docs/installation/index.md)另列onnx、onnxsim、onnxscript；onnxruntime需另安装，GPU版按CUDA版本匹配，文档未给统一固定版本。

训练说明原文片段：“we failed to export ONNX wav2wav”。该问题对应 **PyTorch2.8.0**；作者说明训练、指标、spec2spec导出及ONNXRuntime可运行，但wav2wav导出失败，降回2.7.1后解决。不能把2.8.0写成作者验证过的完整wav2wav链路环境。

[论文arXiv:2509.21867v1 §4](https://arxiv.org/html/2509.21867v1#S4)报告了2s片段、batch64、AdamP及500步warm-up，并写：“We trained each model five times with five different random seeds”。**论文未报告训练墙钟时长、训练GPU型号、训练GPU数量或总GPU小时数。**论文中的Xeon Gold6248R和Apple M1是**推理RTF测试CPU**，不是训练硬件。仓库的四GPU训练示例也没有给出GPU型号或完成耗时，不能据此补写成“4×A100训练若干小时”。

### 5. 无需预先注册声音的相关研究

以下列的是公开论文、作者示例或公开项目所描述的方法；有论文或demo不等于已核实存在可商用的完整代码、权重和训练数据包。

| 论文或项目 | 一句话做法与不需注册声音的依据 |
| --- | --- |
| **Distance-Based Sound Separation，Interspeech2022** | 用模拟混响混合物训练单麦克风模型，以距离阈值分出近声与远声，而不使用预录声纹；作者原文片段：“based only on their distance from a single microphone”。[Google作者项目页](https://google-research.github.io/sound-separation/papers/distance-based-separation-interspeech2022/)、[原始论文](https://www.isca-archive.org/interspeech_2022/patterson22_interspeech.pdf) |
| **Focus on the Sound around You / NS-Extractor，Interspeech2023** | 先利用距离提取近声，再从当前输入自提取说话人信息（SESE），结合全带/子带建模；作者原文：“without requiring previous speaker enrolment”。[论文](https://arxiv.org/abs/2306.16241)、[作者demo](https://thuhcsi.github.io/interspeech2023-NS-Extractor/)；该demo以1.5m为近远分界，不是识别固定用户身份。 |
| **Distance Based Single-Channel Target Speech Extraction，ICASSP2025** | 将距离信息与时频单元融合，按距离选择单声道目标说话人；论文原文片段：“without using speaker physiological information”。[原始论文](https://arxiv.org/abs/2412.20144) |
| **Single-Channel Target Speech Extraction Utilizing Distance and Room Clues，EUSIPCO2025** | 在距离线索之外加入房间尺寸及混响时间的可学习表示，改善跨房间提取；不要求声音注册，但需要距离与房间条件，论文原文片段：“room dimensions and reverberation time”。[原始论文](https://arxiv.org/abs/2505.14433) |
| **DNS Challenge5，ICASSP2023，非个性化路线** | 耳机/扬声器两条赛道同时考虑背景噪声、混响与邻近干扰说话人，允许不注册声音的非个性化模型，并明确提到利用耳机麦克风靠近主说话人的声学特性。[微软官方任务说明](https://www.microsoft.com/en-us/research/academic-program/deep-noise-suppression-challenge-icassp-2023/)、[公开数据和合成项目](https://github.com/microsoft/DNS-Challenge) |

**解读：**这些距离选择方法解决的是“选近源”或“按给定条件选目标”，不能单凭距离保证该近源就是设备主人；两个人同样靠近麦克风时，距离与混响线索本身没有提供本人身份标签。通用降噪论文的语音质量分数也不能作为远场他人声被去除的验证结果。

### 6. Google Colab的计算单元、CPU与内存

#### 6.1 官方能确认的范围

[Google官方FAQ](https://research.google.com/colaboratory/faq.html#resource-limits)说明GPU类型、使用限制及可用资源会 **“vary over time”**；付费高内存配置仍受资源可用性和计算单元余额影响。官方没有公布一张对所有用户和时间均固定的“GPU型号 → CU/h、CPU、内存”保证表。因此以下是**带来源的他人实测记录**，不是Google固定报价或本次为该账号实际分配的结果。

CPU列使用 **vCPU，即逻辑CPU数量**；系统RAM与GPU显存分开。来源中GiB与厂商标称GB也分开保留。

#### 6.2 近期实测记录

[Local AI Picks的原始探测说明](https://localaipicks.com/colab-gpus)自述于 **2026-11-24/25** 使用Colab CLI实测，计费读取时仅保留一个活动实例；页面检查日期为11月26日。其表格记录如下：

| Colab选项 | CU/h（该来源实测） | vCPU | 系统RAM | GPU显存/型号 |
| --- | --- | --- | --- | --- |
| T4标准 | **1.15** | **2** | **12.7GiB** | 14.56GiB可见，厂商标称16GB。 |
| T4高内存 | **1.87** | **8** | **51.0GiB** | 14.56GiB可见。 |
| L4 | **1.94** | **12** | **53.0GiB** | 22.03GiB可见，标称24GB。 |
| A100标准 | **6.73** | **12** | **83.5GiB** | 39.49GiB可见，A100-SXM4-40GB。 |
| A100高内存 | **10.99** | **12** | **167.1GiB** | 79.25GiB可见，A100-SXM4-80GB。 |
| G4 | **11.20** | **48** | **176.9GiB** | 94.97GiB可见；实际卡为RTX PRO6000 Blackwell Server Edition，标称96GB；G4是Colab选项名。 |
| H100 | **未取得近期可信当前值** | **未核实** | **未核实** | 该来源有资格列表中的H100，但11月24/25日申请返回503，未成功探测实例。 |

存在另一组可复核的直接测量：[AgenticColab的原始探测数据与汇总](https://github.com/jouyang4/AgenticColab)、[机器规格JSON](https://github.com/jouyang4/AgenticColab/blob/main/spec/shapes.json)。它使用CLI0.7.5和单个付费账号，记录相同的T4/L4/A100/G4 vCPU及近似系统RAM，但CU/h分别为：T4 **1.07**、T4高内存 **1.27**、L4 **1.54**、A10040GB **5.30**、A10080GB **6.77**、G4 **8.90**。这些是该次账号实测，不能与上一组拼成一个固定费率；原始JSON没有为全表给出统一测量日期，本节不补造日期。

另一个作者的[直接探测记录](https://flaviocopes.com/google-colab/)给出T4 **1.15**、L4 **1.94**、G4 **10.05 CU/h**，也说明了为什么仅靠GPU名称无法确定该用户届时的CU消耗。

#### 6.3 H100缺口及历史线索

[社区原始使用/训练实测表](https://wikiwiki.jp/sd_toshiaki/Colab%E7%89%88%E5%B0%8E%E5%85%A5)的早期说明包含2026年3月时间背景，列H100 **18.05CU/h、80GB显存、230.0GB系统RAM**，但**未列CPU数量**，且这些字段不是2026-12-01的官方保证值。该记录可作为历史线索，不能把230GB改写成已确认GiB，也不能据此推算CPU核数。

因此本次调研没有得到H100一组同时具备近期实测日期、CU/h、vCPU和RAM的完整可靠记录；保留空缺，不用Google Cloud其他机器规格或A100的CPU数代填。

已有Colab会话可用下列方式读取实际硬件；CU/h以该会话资源面板为准。此处是核查方法，未替用户启动GPU：

```python
import os
import psutil
import subprocess

print("logical CPUs:", len(os.sched_getaffinity(0)))
print("system RAM GiB:", psutil.virtual_memory().total / 2**30)
subprocess.run([
    "nvidia-smi",
    "--query-gpu=name,memory.total",
    "--format=csv,noheader",
], check=True)
```

使用CLI的 `colab usage` 时还须区分**账号总活动消耗率**与单个实例消耗率；多个活动实例时不能将总数记到某一块GPU名下。[直接计费测量说明](https://github.com/jouyang4/AgenticColab/blob/main/docs/09-cost-and-quota.md)
