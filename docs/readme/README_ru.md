<div align="center">

<!-- lang-nav -->
[简体中文](../../README.md)　　[繁體中文](./README_zh-TW.md)　　[English](./README_en.md)　　[日本語](./README_ja.md)　　[한국어](./README_ko.md)　　[Español](./README_es.md)　　[Français](./README_fr.md)　　Русский
<!-- lang-nav -->

<p><img src="images/hero.png" alt="RVC Fabric" width="860"></p>

RVC Fabric представляет собой программу для Windows на основе [RVC](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI), которая изменяет голос в реальном времени.<br>Она работает в QQ, Discord и голосовых чатах игр, а также передаёт музыку и звуковые эффекты прямо в голосовой чат.

**[Скачать для Windows](https://www.turingmirror.com/releases/rvc-fabric/setup.exe)**　　[Официальный сайт](https://www.turingmirror.com/products/rvc-fabric/)　　[Выпуски](https://github.com/Turing-Mirror/RVC-Fabric/releases)

</div>

## Основные возможности

### Преобразование голоса в реальном времени

Выберите голос и включите преобразование. Звук с микрофона будет преобразован в выбранный голос и передан в программы голосового общения. Чтобы вернуться к исходному голосу, достаточно одного нажатия. В программу встроены шумовой гейт, компрессор и пятиполосный эквалайзер. Изменённые параметры можно сохранять в виде пресетов.

### Аудиобиблиотека

Аудиобиблиотека позволяет управлять музыкой, звуковыми эффектами и аудиофрагментами. При двойном щелчке по элементу его звук передаётся в голосовой чат вместе с преобразованным голосом. Каждый элемент поддерживает воспроизведение с наложением, зацикливание и независимую регулировку громкости. Можно также назначить глобальные горячие клавиши и управлять воспроизведением непосредственно во время игры.

<div align="center"><img src="images/audio.png" alt="Аудиобиблиотека" width="860"></div>

### Голоса и обучение

Сообщество предоставляет голосовые модели для прямого скачивания. Прерванные загрузки можно возобновить. Вы также можете обучить новую голосовую модель на собственных материалах. Мастер обучения последовательно выполняет нарезку аудио, извлечение признаков, обучение модели и экспорт индекса. В программе также есть инструменты для отделения вокала и синтеза речи из текста.

### Поддержка видеокарт

Видеокарты NVIDIA используют ускорение CUDA, а видеокарты AMD и Intel используют DirectML. Мастер установки определяет оборудование и настраивает соответствующую среду выполнения.

## Быстрый старт

1. Установите RVC Fabric и настройте компоненты, следуя инструкциям. После установки виртуальной звуковой карты VB-Cable перезагрузите компьютер.
2. В разделе «Устройства и звук» выберите микрофон и задайте CABLE Input в качестве устройства вывода. В голосовых настройках QQ, Discord или игры выберите CABLE Output в качестве микрофона.
3. На главной странице выберите голос и включите преобразование. Чтобы воспроизвести музыку, откройте «Аудио», импортируйте файл и дважды щёлкните по элементу, чтобы передать его звук в голосовой чат.
4. Выберите наушники в качестве устройства локального мониторинга, чтобы одновременно слышать свой преобразованный голос и воспроизводимую музыку.

## Сообщество

| Платформа | Аккаунт |
| --- | --- |
| Билибили | [图灵镜](https://space.bilibili.com/3546871148579062) |
| Доуинь | [图灵镜](https://v.douyin.com/6NxXcrKK9cc) |
| Сяохуншу | [图灵镜](https://www.xiaohongshu.com/user/profile/65f56bf1000000000b00e094) |
| YouTube | [图灵镜](https://www.youtube.com/@TuringMirror) |
| Группа QQ | Сообщество 图灵镜, номер группы 1077458748 |

<details>
<summary>QR-код группы QQ</summary>
<br>
<!-- qq-group -->
<img src="../../assets/brand/qq_group.jpg" alt="QR-код группы QQ" width="200">
<!-- qq-group -->
</details>

## Разработка

<details>
<summary>Архитектура, разработка и тестирование</summary>

### Архитектура

Оболочка настольного приложения использует Tauri, Rust и React. Все вычисления выполняет фоновый рабочий процесс Python. Оба компонента обмениваются данными по протоколу на основе файлов JSON.

```text
RVC Fabric.exe (Tauri + Rust + React)
    │  command.json / status.json / worker.pid
    ▼
Runtime\pythonw.exe tools/realtime_worker.py (Python 3.9, CUDA или DirectML)
    └─ gui_v1.py (ввод и вывод аудио и инференс rtrvc в реальном времени)
```

Веб-интерфейс для обучения и инференса из исходного проекта включён в пакет и доступен на странице «Другое».

### Требования к среде

Для разработки необходимы Windows 10 или 11, Node.js 20 или новее, Rust Stable, а также Python 3.13 для запуска скриптов разработки.

### Локальная разработка

```bash
cd app
npm install
npm run tauri:dev    # Режим разработки настольного приложения; необходимы WebView2 и набор инструментов MSVC
npm run dev          # Предварительный просмотр интерфейса только в браузере
```

### Тестирование

```bash
scripts\run_tests.bat    # Модульные тесты бэкенда
cd app && npm test       # Модульные тесты фронтенда
```

Процесс упаковки и выпуска версий описан в [руководстве по выпуску](../release.md).

</details>

## Лицензия и разрешение на использование голоса

Исходный код распространяется по [лицензии MIT](../../LICENSE). Веса моделей, голосовые пакеты и сторонние ресурсы распространяются по собственным лицензиям. Перед использованием чужого голоса для обучения или преобразования получите разрешение этого человека.

## Благодарности

- [RVC WebUI](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) предоставляет основные алгоритмы и служит основой проекта.
- [ContentVec](https://github.com/auspicious3000/contentvec), [VITS](https://github.com/jaywalnut310/vits), [HiFi-GAN](https://github.com/jik876/hifi-gan) и [RMVPE](https://github.com/Dream-High/RMVPE) предоставляют акустические модели и средства извлечения высоты тона.
- [faiss](https://github.com/facebookresearch/faiss) и [TorchGate](https://github.com/timsainb/TorchGate) обеспечивают поиск по признакам и подавление шума в реальном времени.
- [FastEnhancer](https://github.com/aask1357/fastenhancer) предоставляет архитектуру сети модели ближнего поля для функции «Только мой голос».
- Данные обучения модели ближнего поля: речь из [AISHELL-3](https://www.openslr.org/93/), [VCTK](https://datashare.ed.ac.uk/handle/10283/3443), [LibriTTS-R](https://www.openslr.org/141/); шум из [MUSAN](https://www.openslr.org/17/) и части Freesound из [DNS Challenge](https://github.com/microsoft/DNS-Challenge); импульсные характеристики помещений из [OpenSLR SLR28](https://www.openslr.org/28/).
- Данные оценки модели ближнего поля: [AISHELL-1](https://www.openslr.org/33/), [THCHS-30](https://www.openslr.org/18/), [FLEURS](https://huggingface.co/datasets/google/fleurs), [JVNV](https://sites.google.com/site/shinnosuketakamichi/research-topics/jvnv_corpus), [AMI Meeting Corpus](https://groups.inf.ed.ac.uk/ami/corpus/), [BUT ReverbDB](https://speech.fit.vut.cz/software/but-speech-fit-reverb-database).
- [FCPE](https://github.com/CNChTu/FCPE), [Parselmouth](https://github.com/YannickJadoul/Parselmouth) и [torchcrepe](https://github.com/maxrmorrison/torchcrepe) предоставляют дополнительные алгоритмы определения высоты тона.
- [PyMSS](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) и [Ultimate Vocal Remover](https://github.com/Anjok07/ultimatevocalremovergui) предоставляют движок отделения вокала и модели разделения.
- [FFmpeg](https://github.com/FFmpeg/FFmpeg) выполняет обработку аудио.
- [VB-Audio Virtual Cable](https://vb-audio.com/Cable/) предоставляет виртуальную звуковую карту для передачи преобразованного голоса в игры и программы голосового общения.
