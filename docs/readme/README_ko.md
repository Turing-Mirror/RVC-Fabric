<div align="center">

<!-- lang-nav -->
[简体中文](../../README.md)　　[繁體中文](./README_zh-TW.md)　　[English](./README_en.md)　　[日本語](./README_ja.md)　　한국어　　[Español](./README_es.md)　　[Français](./README_fr.md)　　[Русский](./README_ru.md)
<!-- lang-nav -->

<p><img src="images/hero.png" alt="RVC Fabric" width="860"></p>

RVC Fabric은 [RVC](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI)를 기반으로 개발된 Windows용 실시간 음성 변환 소프트웨어입니다.<br>QQ, Discord와 게임 내 음성 채팅에서 목소리를 실시간으로 변환하고, 음악과 효과음을 음성 채팅으로 직접 재생할 수 있습니다.

**[Windows 버전 다운로드](https://www.turingmirror.com/releases/rvc-fabric/setup.exe)**　　[공식 웹사이트](https://www.turingmirror.com/products/rvc-fabric/)　　[릴리스](https://github.com/Turing-Mirror/RVC-Fabric/releases)

</div>

## 주요 기능

### 실시간 음성 변환

음색을 선택하고 음성 변환을 켜면 마이크 입력이 해당 음색으로 변환되어 음성 채팅 프로그램에 전달됩니다. 원래 목소리가 필요할 때는 한 번의 클릭으로 되돌릴 수 있습니다. 노이즈 게이트, 컴프레서, 5밴드 이퀄라이저가 내장되어 있으며, 조정한 설정을 프리셋으로 저장할 수 있습니다.

### 오디오 라이브러리

오디오 라이브러리에서 음악, 효과음, 오디오 클립을 관리할 수 있습니다. 항목을 두 번 클릭하면 해당 오디오가 변환된 목소리와 함께 음성 채팅으로 출력됩니다. 각 항목은 중첩 재생, 반복 재생과 개별 음량 조절을 지원합니다. 전역 단축키를 지정하면 게임 중에도 직접 재생을 제어할 수 있습니다.

<div align="center"><img src="images/audio.png" alt="오디오 라이브러리" width="860"></div>

### 음색 및 학습

커뮤니티에서는 음성 모델을 바로 다운로드할 수 있으며, 중단된 다운로드를 이어서 받을 수 있습니다. 자신의 자료로 새로운 음색을 학습시킬 수도 있습니다. 학습 마법사가 오디오 분할, 특징 추출, 모델 학습과 인덱스 내보내기를 순서대로 진행합니다. 보컬 분리와 텍스트 음성 변환 도구도 제공합니다.

### 그래픽 카드 지원

NVIDIA 그래픽 카드는 CUDA 가속을 사용하고, AMD와 Intel 그래픽 카드는 DirectML 가속을 사용합니다. 설치 마법사가 하드웨어를 감지하고 해당 하드웨어에 맞는 실행 환경을 구성합니다.

## 빠른 시작

1. RVC Fabric을 설치하고 안내에 따라 구성 요소 설정을 완료합니다. VB-Cable 가상 사운드 카드를 설치한 뒤 컴퓨터를 다시 시작합니다.
2. “장치 및 오디오”에서 마이크를 선택하고 출력을 CABLE Input으로 설정합니다. QQ, Discord 또는 게임의 음성 설정에서 마이크를 CABLE Output으로 설정합니다.
3. 홈 화면에서 음색을 선택하고 음성 변환을 켭니다. 음악을 재생하려면 “오디오”를 열어 파일을 가져온 뒤 항목을 두 번 클릭하면 음성 채팅으로 재생됩니다.
4. 로컬 모니터링 장치를 헤드폰으로 설정하면 변환된 자신의 목소리와 재생 중인 음악을 동시에 들을 수 있습니다.

## 커뮤니티

| 플랫폼 | 계정 |
| --- | --- |
| 빌리빌리 | [图灵镜](https://space.bilibili.com/3546871148579062) |
| 더우인 | [图灵镜](https://v.douyin.com/6NxXcrKK9cc) |
| 샤오홍슈 | [图灵镜](https://www.xiaohongshu.com/user/profile/65f56bf1000000000b00e094) |
| YouTube | [图灵镜](https://www.youtube.com/@TuringMirror) |
| QQ 그룹 | 图灵镜 커뮤니티, 그룹 번호 1077458748 |

<details>
<summary>QQ 그룹 QR 코드</summary>
<br>
<!-- qq-group -->
<img src="../../assets/brand/qq_group.jpg" alt="QQ 그룹 QR 코드" width="200">
<!-- qq-group -->
</details>

## 개발

<details>
<summary>아키텍처, 개발 및 테스트</summary>

### 아키텍처

데스크톱 셸은 Tauri, Rust와 React를 사용합니다. 모든 연산은 백그라운드 Python 워커가 처리하며, 두 구성 요소는 JSON 파일 프로토콜로 통신합니다.

```text
RVC Fabric.exe (Tauri + Rust + React)
    │  command.json / status.json / worker.pid
    ▼
Runtime\pythonw.exe tools/realtime_worker.py (Python 3.9, CUDA 또는 DirectML)
    └─ gui_v1.py (오디오 입출력 및 rtrvc 실시간 추론)
```

상위 프로젝트의 학습 및 추론용 웹 인터페이스도 패키지에 포함되어 있으며, “기타” 페이지에서 열 수 있습니다.

### 환경 요구 사항

개발에는 Windows 10 또는 11, Node.js 20 이상, Rust Stable과 개발 스크립트 실행을 위한 Python 3.13이 필요합니다.

### 로컬 개발

```bash
cd app
npm install
npm run tauri:dev    # 데스크톱 개발 모드이며 WebView2와 MSVC 도구 모음이 필요합니다
npm run dev          # 브라우저에서만 인터페이스를 미리 봅니다
```

### 테스트

```bash
scripts\run_tests.bat    # 백엔드 단위 테스트
cd app && npm test       # 프런트엔드 단위 테스트
```

패키징 및 릴리스 절차는 [릴리스 안내](../release.md)를 참조하십시오.

</details>

## 라이선스 및 음성 사용 허가

소스 코드에는 [MIT 라이선스](../../LICENSE)가 적용됩니다. 모델 가중치, 음성 팩과 제3자 리소스에는 각각의 라이선스가 적용됩니다. 다른 사람의 목소리를 학습이나 음성 변환에 사용하기 전에 해당 당사자의 허가를 받으십시오.

## 감사의 글

- [RVC WebUI](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI)는 핵심 알고리즘과 상위 프로젝트로서의 기반을 제공합니다.
- [ContentVec](https://github.com/auspicious3000/contentvec), [VITS](https://github.com/jaywalnut310/vits), [HiFi-GAN](https://github.com/jik876/hifi-gan), [RMVPE](https://github.com/Dream-High/RMVPE)는 음향 모델과 음높이 추출 기능을 제공합니다.
- [faiss](https://github.com/facebookresearch/faiss)와 [TorchGate](https://github.com/timsainb/TorchGate)는 특징 검색과 실시간 잡음 제거 기능을 제공합니다.
- [FastEnhancer](https://github.com/aask1357/fastenhancer)은 “내 목소리만”에 사용되는 근거리 모델의 네트워크 구조를 제공합니다.
- 근거리 모델 학습 데이터: 음성은 [AISHELL-3](https://www.openslr.org/93/), [VCTK](https://datashare.ed.ac.uk/handle/10283/3443), [LibriTTS-R](https://www.openslr.org/141/), 잡음은 [MUSAN](https://www.openslr.org/17/)과 [DNS Challenge](https://github.com/microsoft/DNS-Challenge)의 Freesound 부분, 실내 임펄스 응답은 [OpenSLR SLR28](https://www.openslr.org/28/)을 사용합니다.
- 근거리 모델 평가 데이터: [AISHELL-1](https://www.openslr.org/33/), [THCHS-30](https://www.openslr.org/18/), [FLEURS](https://huggingface.co/datasets/google/fleurs), [JVNV](https://sites.google.com/site/shinnosuketakamichi/research-topics/jvnv_corpus), [AMI Meeting Corpus](https://groups.inf.ed.ac.uk/ami/corpus/), [BUT ReverbDB](https://speech.fit.vut.cz/software/but-speech-fit-reverb-database).
- [FCPE](https://github.com/CNChTu/FCPE), [Parselmouth](https://github.com/YannickJadoul/Parselmouth), [torchcrepe](https://github.com/maxrmorrison/torchcrepe)는 선택 가능한 음높이 알고리즘을 제공합니다.
- [PyMSS](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI)와 [Ultimate Vocal Remover](https://github.com/Anjok07/ultimatevocalremovergui)는 보컬 분리 엔진과 분리 모델을 제공합니다.
- [FFmpeg](https://github.com/FFmpeg/FFmpeg)는 오디오 처리를 담당합니다.
- [VB-Audio Virtual Cable](https://vb-audio.com/Cable/)은 변환된 목소리를 게임과 음성 채팅 프로그램으로 출력하는 가상 사운드 카드를 제공합니다.
