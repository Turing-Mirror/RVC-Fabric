<div align="center">

<!-- lang-nav -->
[简体中文](../../README.md)　　[繁體中文](./README_zh-TW.md)　　[English](./README_en.md)　　日本語　　[한국어](./README_ko.md)　　[Español](./README_es.md)　　[Français](./README_fr.md)　　[Русский](./README_ru.md)
<!-- lang-nav -->

<p><img src="images/hero.png" alt="RVC Fabric" width="860"></p>

RVC Fabric は、[RVC](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) をベースに開発された Windows 向けのリアルタイム音声変換ソフトウェアです。<br>QQ、Discord、ゲーム内のボイスチャットで声をリアルタイムに変換し、音楽や効果音をボイスチャットに直接流すことができます。

**[Windows 版をダウンロード](https://www.turingmirror.com/releases/rvc-fabric/setup.exe)**　　[公式サイト](https://www.turingmirror.com/products/rvc-fabric/)　　[リリース](https://github.com/Turing-Mirror/RVC-Fabric/releases)

</div>

## 主な機能

### リアルタイム音声変換

声質を選んで音声変換を有効にすると、マイク入力がその声質に変換され、ボイスチャットアプリに送られます。元の声が必要なときは、ワンクリックで切り替えられます。ノイズゲート、コンプレッサー、5バンドイコライザーを内蔵しており、調整した設定はプリセットとして保存できます。

### 音声ライブラリ

音声ライブラリで音楽、効果音、音声クリップを管理できます。項目をダブルクリックすると、その音声が変換後の声とともにボイスチャットへ出力されます。各項目は重ねて再生でき、ループ再生や個別の音量調整にも対応しています。グローバルホットキーを割り当てれば、ゲーム中でも直接再生を操作できます。

<div align="center"><img src="images/audio.png" alt="音声ライブラリ" width="860"></div>

### 音声モデルと学習

コミュニティでは音声モデルを直接ダウンロードでき、中断したダウンロードも再開できます。自分の素材を使って新しい声を学習させることもできます。学習ウィザードが音声の分割、特徴抽出、モデルの学習、インデックスのエクスポートを順に実行します。ボーカル分離とテキスト読み上げのツールも備えています。

### GPU 対応

NVIDIA のグラフィックカードでは CUDA、AMD と Intel のグラフィックカードでは DirectML による高速化を利用します。セットアップウィザードがハードウェアを検出し、対応する実行環境を設定します。

## クイックスタート

1. RVC Fabric をインストールし、案内に従ってコンポーネントを設定します。VB-Cable 仮想オーディオデバイスをインストールしたら、パソコンを再起動します。
2. 「デバイスとオーディオ」でマイクを選択し、出力を CABLE Input に設定します。QQ、Discord、またはゲームの音声設定で、マイクを CABLE Output に設定します。
3. ホーム画面で声質を選び、音声変換を有効にします。音楽を流す場合は「音声」を開いてファイルをインポートし、項目をダブルクリックするとボイスチャットに流れます。
4. ローカルモニター用のデバイスをヘッドホンに設定すると、変換後の自分の声と再生中の音楽を同時に聞くことができます。

## コミュニティ

| プラットフォーム | アカウント |
| --- | --- |
| ビリビリ | [图灵镜](https://space.bilibili.com/3546871148579062) |
| 抖音 | [图灵镜](https://v.douyin.com/6NxXcrKK9cc) |
| 小紅書 | [图灵镜](https://www.xiaohongshu.com/user/profile/65f56bf1000000000b00e094) |
| YouTube | [图灵镜](https://www.youtube.com/@TuringMirror) |
| QQ グループ | 图灵镜コミュニティ、グループ番号 1077458748 |

<details>
<summary>QQ グループの QR コード</summary>
<br>
<!-- qq-group -->
<img src="../../assets/brand/qq_group.jpg" alt="QQ グループの QR コード" width="200">
<!-- qq-group -->
</details>

## 開発

<details>
<summary>アーキテクチャ、開発、テスト</summary>

### アーキテクチャ

デスクトップシェルには Tauri、Rust、React を使用し、すべての計算処理はバックグラウンドの Python ワーカーが担当します。両者は JSON ファイルを用いたプロトコルで通信します。

```text
RVC Fabric.exe（Tauri + Rust + React）
    │  command.json / status.json / worker.pid
    ▼
Runtime\pythonw.exe tools/realtime_worker.py（Python 3.9、CUDA または DirectML）
    └─ gui_v1.py（音声入出力と rtrvc によるリアルタイム推論）
```

上流プロジェクトの学習および推論用 Web インターフェースも同梱されており、「その他」ページから開くことができます。

### 環境要件

開発には Windows 10 または 11、Node.js 20 以降、Rust Stable、および開発スクリプトの実行用に Python 3.13 が必要です。

### ローカル開発

```bash
cd app
npm install
npm run tauri:dev    # デスクトップアプリの開発モード。WebView2 と MSVC ツールチェーンが必要です
npm run dev          # ブラウザー内でのみ画面をプレビューします
```

### テスト

```bash
scripts\run_tests.bat    # バックエンドのユニットテスト
cd app && npm test       # フロントエンドのユニットテスト
```

パッケージ化とリリースの手順は、[リリースガイド](../release.md)を参照してください。

</details>

## ライセンスと音声利用の許諾

ソースコードには [MIT ライセンス](../../LICENSE)を適用しています。モデルの重み、音声パック、第三者のリソースには、それぞれのライセンスが適用されます。他人の声を学習や音声変換に使用する前に、本人の許諾を得てください。

## 謝辞

- [RVC WebUI](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) は、コアアルゴリズムと上流プロジェクトとしての基盤を提供しています。
- [ContentVec](https://github.com/auspicious3000/contentvec)、[VITS](https://github.com/jaywalnut310/vits)、[HiFi-GAN](https://github.com/jik876/hifi-gan)、[RMVPE](https://github.com/Dream-High/RMVPE) は、音響モデルとピッチ抽出機能を提供しています。
- [faiss](https://github.com/facebookresearch/faiss) と [TorchGate](https://github.com/timsainb/TorchGate) は、特徴検索とリアルタイムノイズ除去の機能を提供しています。
- [FastEnhancer](https://github.com/aask1357/fastenhancer) は、「自分の声のみ」で使用する近接話者モデルのネットワーク構造を提供しています。
- 近接話者モデルの学習データ：音声は [AISHELL-3](https://www.openslr.org/93/)、[VCTK](https://datashare.ed.ac.uk/handle/10283/3443)、[LibriTTS-R](https://www.openslr.org/141/)、ノイズは [MUSAN](https://www.openslr.org/17/) と [DNS Challenge](https://github.com/microsoft/DNS-Challenge) の Freesound 部分、室内インパルス応答は [OpenSLR SLR28](https://www.openslr.org/28/) を使用しています。
- 近接話者モデルの評価データ：[AISHELL-1](https://www.openslr.org/33/)、[THCHS-30](https://www.openslr.org/18/)、[FLEURS](https://huggingface.co/datasets/google/fleurs)、[JVNV](https://sites.google.com/site/shinnosuketakamichi/research-topics/jvnv_corpus)、[AMI Meeting Corpus](https://groups.inf.ed.ac.uk/ami/corpus/)、[BUT ReverbDB](https://speech.fit.vut.cz/software/but-speech-fit-reverb-database)。
- [FCPE](https://github.com/CNChTu/FCPE)、[Parselmouth](https://github.com/YannickJadoul/Parselmouth)、[torchcrepe](https://github.com/maxrmorrison/torchcrepe) は、選択可能なピッチアルゴリズムを提供しています。
- [PyMSS](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) と [Ultimate Vocal Remover](https://github.com/Anjok07/ultimatevocalremovergui) は、ボーカル分離エンジンと分離モデルを提供しています。
- [FFmpeg](https://github.com/FFmpeg/FFmpeg) は、音声処理を担っています。
- [VB-Audio Virtual Cable](https://vb-audio.com/Cable/) は、変換後の声をゲームやボイスチャットアプリに出力する仮想オーディオデバイスを提供しています。
