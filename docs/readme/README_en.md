<div align="center">

<!-- lang-nav -->
[简体中文](../../README.md)　　[繁體中文](./README_zh-TW.md)　　English　　[日本語](./README_ja.md)　　[한국어](./README_ko.md)　　[Español](./README_es.md)　　[Français](./README_fr.md)　　[Русский](./README_ru.md)
<!-- lang-nav -->

<p><img src="images/hero.png" alt="RVC Fabric" width="860"></p>

RVC Fabric is real-time voice-changing software for Windows built on [RVC](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI).<br>It changes your voice in real time in QQ, Discord and in-game voice chat, and plays music and sound effects directly into voice chat.

**[Download for Windows](https://www.turingmirror.com/releases/rvc-fabric/setup.exe)**　　[Official website](https://www.turingmirror.com/products/rvc-fabric/)　　[Releases](https://github.com/Turing-Mirror/RVC-Fabric/releases)

</div>

## Main features

### Real-time voice conversion

Select a voice and enable voice conversion to send your microphone input to voice chat applications in that voice. You can switch back to your original voice with one click. The software includes a noise gate, compressor and five-band equalizer, and lets you save your adjusted settings as presets.

### Audio library

The audio library manages music, sound effects and audio clips. Double-click an entry to send its audio to voice chat alongside your converted voice. Each entry supports overlapping playback, looping and independent volume control. You can also assign global hotkeys to control playback directly while gaming.

<div align="center"><img src="images/audio.png" alt="Audio library" width="860"></div>

### Voices and training

The community provides voice models for direct download, with support for resuming interrupted downloads. You can also train new voices using your own audio. The training wizard handles audio splitting, feature extraction, model training and index export in sequence. The software also includes vocal separation and text-to-speech tools.

### GPU support

NVIDIA graphics cards use CUDA acceleration, while AMD and Intel graphics cards use DirectML acceleration. The setup wizard detects your hardware and configures the appropriate runtime.

## Quick start

1. Install RVC Fabric and follow the setup instructions to configure its components. Restart your computer after installing the VB-Cable virtual audio device.
2. Select your microphone in “Device & Audio” and set the output to CABLE Input. In the voice settings of QQ, Discord or your game, set the microphone to CABLE Output.
3. Select a voice on the home page and enable voice conversion. To play music, open “Audio”, import a file and double-click its entry to play it into voice chat.
4. Set the local monitoring device to your headphones to hear both your converted voice and the music being played.

## Community

| Platform | Account |
| --- | --- |
| Bilibili | [Turing Mirror](https://space.bilibili.com/3546871148579062) |
| Douyin | [Turing Mirror](https://v.douyin.com/6NxXcrKK9cc) |
| RedNote | [Turing Mirror](https://www.xiaohongshu.com/user/profile/65f56bf1000000000b00e094) |
| YouTube | [Turing Mirror](https://www.youtube.com/@TuringMirror) |
| QQ group | Turing Mirror community, group number 1077458748 |

<details>
<summary>QQ group QR code</summary>
<br>
<!-- qq-group -->
<img src="../../assets/brand/qq_group.jpg" alt="QQ group QR code" width="200">
<!-- qq-group -->
</details>

## Development

<details>
<summary>Architecture, development and testing</summary>

### Architecture

The desktop shell uses Tauri, Rust and React. A background Python worker handles all computation, and the two communicate through a JSON file protocol.

```text
RVC Fabric.exe (Tauri + Rust + React)
    │  command.json / status.json / worker.pid
    ▼
Runtime\pythonw.exe tools/realtime_worker.py (Python 3.9, CUDA or DirectML)
    └─ gui_v1.py (audio input/output and rtrvc real-time inference)
```

The upstream web interface for training and inference is included in the package and can be opened from the “More” page.

### Requirements

Development requires Windows 10 or 11, Node.js 20 or later, Rust Stable and Python 3.13 to run the development scripts.

### Local development

```bash
cd app
npm install
npm run tauri:dev    # Desktop development mode; requires WebView2 and the MSVC toolchain
npm run dev          # Preview the interface in a browser only
```

### Testing

```bash
scripts\run_tests.bat    # Backend unit tests
cd app && npm test       # Frontend unit tests
```

See the [release guide](../release.md) for the packaging and release process.

</details>

## Licensing and permission to use voices

The source code is licensed under the [MIT License](../../LICENSE). Model weights, voice packs and third-party resources are subject to their respective licenses. Obtain permission from the person concerned before using their voice for training or voice conversion.

## Acknowledgments

- [RVC WebUI](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) provides the core algorithms and upstream foundation.
- [ContentVec](https://github.com/auspicious3000/contentvec), [VITS](https://github.com/jaywalnut310/vits), [HiFi-GAN](https://github.com/jik876/hifi-gan) and [RMVPE](https://github.com/Dream-High/RMVPE) provide acoustic models and pitch extraction.
- [faiss](https://github.com/facebookresearch/faiss) and [TorchGate](https://github.com/timsainb/TorchGate) provide feature retrieval and real-time noise reduction.
- [FastEnhancer](https://github.com/aask1357/fastenhancer) provides the network architecture of the near-field model used by “My voice only”.
- Near-field model training data: speech from [AISHELL-3](https://www.openslr.org/93/), [VCTK](https://datashare.ed.ac.uk/handle/10283/3443), [LibriTTS-R](https://www.openslr.org/141/); noise from [MUSAN](https://www.openslr.org/17/) and the Freesound part of [DNS Challenge](https://github.com/microsoft/DNS-Challenge); room impulse responses from [OpenSLR SLR28](https://www.openslr.org/28/).
- Near-field model evaluation data: [AISHELL-1](https://www.openslr.org/33/), [THCHS-30](https://www.openslr.org/18/), [FLEURS](https://huggingface.co/datasets/google/fleurs), [JVNV](https://sites.google.com/site/shinnosuketakamichi/research-topics/jvnv_corpus), [AMI Meeting Corpus](https://groups.inf.ed.ac.uk/ami/corpus/), [BUT ReverbDB](https://speech.fit.vut.cz/software/but-speech-fit-reverb-database).
- [FCPE](https://github.com/CNChTu/FCPE), [Parselmouth](https://github.com/YannickJadoul/Parselmouth) and [torchcrepe](https://github.com/maxrmorrison/torchcrepe) provide optional pitch algorithms.
- [PyMSS](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) and [Ultimate Vocal Remover](https://github.com/Anjok07/ultimatevocalremovergui) provide the vocal separation engine and separation models.
- [FFmpeg](https://github.com/FFmpeg/FFmpeg) handles audio processing.
- [VB-Audio Virtual Cable](https://vb-audio.com/Cable/) provides the virtual audio device that sends the converted voice to games and voice chat applications.
