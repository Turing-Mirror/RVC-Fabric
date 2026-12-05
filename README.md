<div align="center">

<!-- lang-nav -->
简体中文　　[繁體中文](./docs/readme/README_zh-TW.md)　　[English](./docs/readme/README_en.md)　　[日本語](./docs/readme/README_ja.md)　　[한국어](./docs/readme/README_ko.md)　　[Español](./docs/readme/README_es.md)　　[Français](./docs/readme/README_fr.md)　　[Русский](./docs/readme/README_ru.md)
<!-- lang-nav -->

<p><img src="docs/readme/images/hero.png" alt="RVC Fabric" width="860"></p>

RVC Fabric 是基于 [RVC](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) 开发的 Windows 实时变声软件。<br>它在 QQ、Discord 和游戏语音中实时转换声音，并将音乐和音效直接播放到语音中。

**[下载 Windows 版](https://www.turingmirror.com/releases/rvc-fabric/setup.exe)**　　[官网](https://www.turingmirror.com/products/rvc-fabric/)　　[版本发布](https://github.com/Turing-Mirror/RVC-Fabric/releases)

</div>

## 主要功能

### 实时变声

选择一个音色并开启变声，麦克风输入会以该音色进入语音软件，需要原声时一键即可切回。软件内置噪声门、压缩器和五段均衡器，调整后的参数可以保存为预设。

### 音频库

音频库管理音乐、音效和音频片段。双击条目，音频会与变声后的人声一起输出到语音。每个条目支持叠加、循环和独立音量，也可以绑定全局快捷键，在游戏中直接控制播放。

<div align="center"><img src="docs/readme/images/audio.png" alt="音频库" width="860"></div>

### 音色与训练

社区提供可直接下载的音色模型，下载中断后可以继续。也可以用自己的素材训练新音色，训练向导会依次完成音频切分、特征提取、模型训练和索引导出。软件同时提供人声分离和文本转语音工具。

### 显卡支持

NVIDIA 显卡使用 CUDA 加速，AMD 和 Intel 显卡使用 DirectML 加速。安装向导会识别硬件并配置对应的运行环境。

## 快速开始

1. 安装 RVC Fabric，按引导完成组件配置。安装 VB-Cable 虚拟声卡后重启电脑。
2. 在「设备与音频」中选择麦克风，将输出设为 CABLE Input。在 QQ、Discord 或游戏的语音设置中，将麦克风设为 CABLE Output。
3. 在首页选择音色并开启变声。需要播放音乐时，打开「音频」导入文件，双击条目即可播放到语音。
4. 将本地监听设备设为耳机，即可同时听到自己的变声效果和正在播放的音乐。

## 社区

| 平台 | 账号 |
| --- | --- |
| 哔哩哔哩 | [图灵镜](https://space.bilibili.com/3546871148579062) |
| 抖音 | [图灵镜](https://v.douyin.com/6NxXcrKK9cc) |
| 小红书 | [图灵镜](https://www.xiaohongshu.com/user/profile/65f56bf1000000000b00e094) |
| YouTube | [图灵镜](https://www.youtube.com/@TuringMirror) |
| QQ 群 | 图灵镜社区，群号 1077458748 |

<details>
<summary>QQ 群二维码</summary>
<br>
<!-- qq-group -->
<img src="assets/brand/qq_group.jpg" alt="QQ 群二维码" width="200">
<!-- qq-group -->
</details>

## 开发

<details>
<summary>架构、开发与测试</summary>

### 架构

桌面外壳使用 Tauri、Rust 和 React，计算全部由后台的 Python Worker 完成，两者通过 JSON 文件协议通信。

```text
RVC Fabric.exe（Tauri + Rust + React）
    │  command.json / status.json / worker.pid
    ▼
Runtime\pythonw.exe tools/realtime_worker.py（Python 3.9，CUDA 或 DirectML）
    └─ gui_v1.py（音频输入输出与 rtrvc 实时推理）
```

上游的训练与推理网页界面随包保留，可在「其他」页打开。

### 环境要求

开发需要 Windows 10 或 11、Node.js 20 及以上、Rust Stable，以及运行开发脚本用的 Python 3.13。

### 本地开发

```bash
cd app
npm install
npm run tauri:dev    # 桌面端开发模式，需要 WebView2 和 MSVC 工具链
npm run dev          # 只在浏览器中预览界面
```

### 测试

```bash
scripts\run_tests.bat    # 后端单元测试
cd app && npm test       # 前端单元测试
```

打包与发版流程见 [发版说明](docs/release.md)。

</details>

## 许可与声音授权

源码采用 [MIT 许可证](./LICENSE)。模型权重、音色包和第三方资源遵循各自的许可协议。使用他人的声音训练或变声前，请先取得本人授权。

## 致谢

- [RVC WebUI](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI)：核心算法与上游基础。
- [ContentVec](https://github.com/auspicious3000/contentvec)、[VITS](https://github.com/jaywalnut310/vits)、[HiFi-GAN](https://github.com/jik876/hifi-gan)、[RMVPE](https://github.com/Dream-High/RMVPE)：声学模型与音高提取。
- [faiss](https://github.com/facebookresearch/faiss)、[TorchGate](https://github.com/timsainb/TorchGate)：特征检索与实时降噪。
- [FastEnhancer](https://github.com/aask1357/fastenhancer)：「仅本人声音」近场模型的网络结构。
- 近场模型的训练数据：语音来自 [AISHELL-3](https://www.openslr.org/93/)、[VCTK](https://datashare.ed.ac.uk/handle/10283/3443)、[LibriTTS-R](https://www.openslr.org/141/)；噪声来自 [MUSAN](https://www.openslr.org/17/) 和 [DNS Challenge](https://github.com/microsoft/DNS-Challenge) 的 Freesound 部分；房间冲激响应来自 [OpenSLR SLR28](https://www.openslr.org/28/)。
- 近场模型的评测数据：[AISHELL-1](https://www.openslr.org/33/)、[THCHS-30](https://www.openslr.org/18/)、[FLEURS](https://huggingface.co/datasets/google/fleurs)、[JVNV](https://sites.google.com/site/shinnosuketakamichi/research-topics/jvnv_corpus)、[AMI Meeting Corpus](https://groups.inf.ed.ac.uk/ami/corpus/)、[BUT ReverbDB](https://speech.fit.vut.cz/software/but-speech-fit-reverb-database)。
- [FCPE](https://github.com/CNChTu/FCPE)、[Parselmouth](https://github.com/YannickJadoul/Parselmouth)、[torchcrepe](https://github.com/maxrmorrison/torchcrepe)：可选的音高算法。
- [PyMSS](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI)、[Ultimate Vocal Remover](https://github.com/Anjok07/ultimatevocalremovergui)：人声分离引擎与分离模型。
- [FFmpeg](https://github.com/FFmpeg/FFmpeg)：音频处理。
- [VB-Audio Virtual Cable](https://vb-audio.com/Cable/)：将变声结果输出到游戏和语音软件的虚拟声卡。
