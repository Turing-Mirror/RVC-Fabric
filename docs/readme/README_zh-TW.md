<div align="center">

<!-- lang-nav -->
[简体中文](../../README.md)　　繁體中文　　[English](./README_en.md)　　[日本語](./README_ja.md)　　[한국어](./README_ko.md)　　[Español](./README_es.md)　　[Français](./README_fr.md)　　[Русский](./README_ru.md)
<!-- lang-nav -->

<p><img src="images/hero.png" alt="RVC Fabric" width="860"></p>

RVC Fabric 是以 [RVC](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) 為基礎開發的 Windows 即時變聲軟體。<br>它能在 QQ、Discord 和遊戲語音中即時轉換聲音，並將音樂和音效直接播放到語音聊天中。

**[下載 Windows 版](https://www.turingmirror.com/releases/rvc-fabric/setup.exe)**　　[官方網站](https://www.turingmirror.com/products/rvc-fabric/)　　[版本發布](https://github.com/Turing-Mirror/RVC-Fabric/releases)

</div>

## 主要功能

### 即時變聲

選擇音色並開啟變聲後，麥克風輸入便會以該音色傳送至語音軟體，需要原聲時只需按一下即可切換回來。軟體內建噪音閘、壓縮器和五段等化器，調整後的參數可以儲存為預設。

### 音訊庫

音訊庫可管理音樂、音效和音訊片段。按兩下項目，音訊便會與變聲後的人聲一起輸出至語音聊天。每個項目都支援疊加播放、循環播放和獨立音量，也可以綁定全域快捷鍵，在遊戲中直接控制播放。

<div align="center"><img src="images/audio.png" alt="音訊庫" width="860"></div>

### 音色與訓練

社群提供可直接下載的音色模型，下載中斷後可以繼續。也可以使用自己的素材訓練新音色，訓練精靈會依序完成音訊切分、特徵擷取、模型訓練和索引匯出。軟體同時提供人聲分離和文字轉語音工具。

### 顯示卡支援

NVIDIA 顯示卡使用 CUDA 加速，AMD 和 Intel 顯示卡使用 DirectML 加速。安裝精靈會辨識硬體並設定對應的執行環境。

## 快速開始

1. 安裝 RVC Fabric，依照引導完成元件設定。安裝 VB-Cable 虛擬音效卡後，請重新啟動電腦。
2. 在「裝置與音訊」中選擇麥克風，將輸出設為 CABLE Input。在 QQ、Discord 或遊戲的語音設定中，將麥克風設為 CABLE Output。
3. 在首頁選擇音色並開啟變聲。需要播放音樂時，開啟「音訊」並匯入檔案，按兩下項目即可播放至語音聊天中。
4. 將本機監聽裝置設為耳機，即可同時聽到自己的變聲效果和正在播放的音樂。

## 社群

| 平台 | 帳號 |
| --- | --- |
| 嗶哩嗶哩 | [圖靈鏡](https://space.bilibili.com/3546871148579062) |
| 抖音 | [圖靈鏡](https://v.douyin.com/6NxXcrKK9cc) |
| 小紅書 | [圖靈鏡](https://www.xiaohongshu.com/user/profile/65f56bf1000000000b00e094) |
| YouTube | [圖靈鏡](https://www.youtube.com/@TuringMirror) |
| QQ 群組 | 圖靈鏡社群，群組號碼 1077458748 |

<details>
<summary>QQ 群組 QR Code</summary>
<br>
<!-- qq-group -->
<img src="../../assets/brand/qq_group.jpg" alt="QQ 群組 QR Code" width="200">
<!-- qq-group -->
</details>

## 開發

<details>
<summary>架構、開發與測試</summary>

### 架構

桌面外殼使用 Tauri、Rust 和 React，所有運算皆由背景的 Python Worker 處理，兩者透過 JSON 檔案協定通訊。

```text
RVC Fabric.exe（Tauri + Rust + React）
    │  command.json / status.json / worker.pid
    ▼
Runtime\pythonw.exe tools/realtime_worker.py（Python 3.9，CUDA 或 DirectML）
    └─ gui_v1.py（音訊輸入輸出與 rtrvc 即時推論）
```

套件保留了上游的訓練與推論網頁介面，可在「其他」頁面開啟。

### 環境需求

開發需要 Windows 10 或 11、Node.js 20 以上版本、Rust Stable，以及用於執行開發腳本的 Python 3.13。

### 本機開發

```bash
cd app
npm install
npm run tauri:dev    # 桌面端開發模式，需要 WebView2 和 MSVC 工具鏈
npm run dev          # 僅在瀏覽器中預覽介面
```

### 測試

```bash
scripts\run_tests.bat    # 後端單元測試
cd app && npm test       # 前端單元測試
```

封裝與版本發布流程請參閱[版本發布說明](../release.md)。

</details>

## 授權條款與聲音使用授權

原始碼採用 [MIT 授權條款](../../LICENSE)。模型權重、音色套件和第三方資源遵循各自的授權條款。使用他人的聲音進行訓練或變聲前，請先取得本人授權。

## 致謝

- [RVC WebUI](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) 提供核心演算法與上游基礎。
- [ContentVec](https://github.com/auspicious3000/contentvec)、[VITS](https://github.com/jaywalnut310/vits)、[HiFi-GAN](https://github.com/jik876/hifi-gan) 和 [RMVPE](https://github.com/Dream-High/RMVPE) 提供聲學模型與音高擷取功能。
- [faiss](https://github.com/facebookresearch/faiss) 和 [TorchGate](https://github.com/timsainb/TorchGate) 提供特徵檢索與即時降噪功能。
- [FastEnhancer](https://github.com/aask1357/fastenhancer)：「僅本人聲音」近場模型的網路結構。
- 近場模型的訓練資料：語音來自 [AISHELL-3](https://www.openslr.org/93/)、[VCTK](https://datashare.ed.ac.uk/handle/10283/3443)、[LibriTTS-R](https://www.openslr.org/141/)；噪音來自 [MUSAN](https://www.openslr.org/17/) 和 [DNS Challenge](https://github.com/microsoft/DNS-Challenge) 的 Freesound 部分；房間脈衝響應來自 [OpenSLR SLR28](https://www.openslr.org/28/)。
- 近場模型的評測資料：[AISHELL-1](https://www.openslr.org/33/)、[THCHS-30](https://www.openslr.org/18/)、[FLEURS](https://huggingface.co/datasets/google/fleurs)、[JVNV](https://sites.google.com/site/shinnosuketakamichi/research-topics/jvnv_corpus)、[AMI Meeting Corpus](https://groups.inf.ed.ac.uk/ami/corpus/)、[BUT ReverbDB](https://speech.fit.vut.cz/software/but-speech-fit-reverb-database)。
- [FCPE](https://github.com/CNChTu/FCPE)、[Parselmouth](https://github.com/YannickJadoul/Parselmouth) 和 [torchcrepe](https://github.com/maxrmorrison/torchcrepe) 提供可選用的音高演算法。
- [PyMSS](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) 和 [Ultimate Vocal Remover](https://github.com/Anjok07/ultimatevocalremovergui) 提供人聲分離引擎與分離模型。
- [FFmpeg](https://github.com/FFmpeg/FFmpeg) 提供音訊處理功能。
- [VB-Audio Virtual Cable](https://vb-audio.com/Cable/) 提供虛擬音效卡，將變聲結果輸出至遊戲和語音軟體。
