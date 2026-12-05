<div align="center">

<!-- lang-nav -->
[简体中文](../../README.md)　　[繁體中文](./README_zh-TW.md)　　[English](./README_en.md)　　[日本語](./README_ja.md)　　[한국어](./README_ko.md)　　Español　　[Français](./README_fr.md)　　[Русский](./README_ru.md)
<!-- lang-nav -->

<p><img src="images/hero.png" alt="RVC Fabric" width="860"></p>

RVC Fabric es un programa de conversión de voz en tiempo real para Windows desarrollado a partir de [RVC](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI).<br>Convierte la voz en tiempo real en QQ, Discord y los chats de voz de los juegos, y reproduce música y efectos de sonido directamente en el chat de voz.

**[Descargar para Windows](https://www.turingmirror.com/releases/rvc-fabric/setup.exe)**　　[Sitio web oficial](https://www.turingmirror.com/products/rvc-fabric/)　　[Versiones publicadas](https://github.com/Turing-Mirror/RVC-Fabric/releases)

</div>

## Funciones principales

### Conversión de voz en tiempo real

Al seleccionar una voz y activar la conversión, la entrada del micrófono se envía a las aplicaciones de chat de voz con la voz elegida. Puede volver a su voz original con un solo clic. El programa incluye una puerta de ruido, un compresor y un ecualizador de cinco bandas, y permite guardar los parámetros ajustados como preajustes.

### Biblioteca de audio

La biblioteca de audio permite gestionar música, efectos de sonido y fragmentos de audio. Al hacer doble clic en un elemento, su audio se envía al chat de voz junto con la voz convertida. Cada elemento admite reproducción superpuesta, repetición y control de volumen independiente. También se pueden asignar atajos de teclado globales para controlar la reproducción directamente durante una partida.

<div align="center"><img src="images/audio.png" alt="Biblioteca de audio" width="860"></div>

### Voces y entrenamiento

La comunidad ofrece modelos de voz para su descarga directa. Las descargas interrumpidas se pueden reanudar. También puede entrenar nuevas voces con su propio material. El asistente de entrenamiento realiza, en orden, la división del audio, la extracción de características, el entrenamiento del modelo y la exportación del índice. El programa también incluye herramientas de separación de voces y conversión de texto a voz.

### Compatibilidad con tarjetas gráficas

Las tarjetas gráficas NVIDIA utilizan aceleración CUDA, mientras que las de AMD e Intel utilizan DirectML. El asistente de instalación detecta el hardware y configura el entorno de ejecución correspondiente.

## Inicio rápido

1. Instale RVC Fabric y siga las instrucciones para configurar sus componentes. Reinicie el equipo después de instalar la tarjeta de sonido virtual VB-Cable.
2. Seleccione el micrófono en «Dispositivos y audio» y establezca la salida en CABLE Input. En los ajustes de voz de QQ, Discord o el juego, establezca el micrófono en CABLE Output.
3. Seleccione una voz en la página de inicio y active la conversión de voz. Para reproducir música, abra «Audio», importe un archivo y haga doble clic en el elemento para reproducirlo en el chat de voz.
4. Seleccione los auriculares como dispositivo de monitorización local para escuchar tanto su voz convertida como la música que se está reproduciendo.

## Comunidad

| Plataforma | Cuenta |
| --- | --- |
| Bilibili | [Turing Mirror](https://space.bilibili.com/3546871148579062) |
| Douyin | [Turing Mirror](https://v.douyin.com/6NxXcrKK9cc) |
| RedNote | [Turing Mirror](https://www.xiaohongshu.com/user/profile/65f56bf1000000000b00e094) |
| YouTube | [Turing Mirror](https://www.youtube.com/@TuringMirror) |
| Grupo de QQ | Comunidad de Turing Mirror, número de grupo 1077458748 |

<details>
<summary>Código QR del grupo de QQ</summary>
<br>
<!-- qq-group -->
<img src="../../assets/brand/qq_group.jpg" alt="Código QR del grupo de QQ" width="200">
<!-- qq-group -->
</details>

## Desarrollo

<details>
<summary>Arquitectura, desarrollo y pruebas</summary>

### Arquitectura

La interfaz de escritorio utiliza Tauri, Rust y React. Un proceso de trabajo de Python en segundo plano realiza todos los cálculos, y ambos componentes se comunican mediante un protocolo basado en archivos JSON.

```text
RVC Fabric.exe (Tauri + Rust + React)
    │  command.json / status.json / worker.pid
    ▼
Runtime\pythonw.exe tools/realtime_worker.py (Python 3.9, CUDA o DirectML)
    └─ gui_v1.py (entrada y salida de audio e inferencia en tiempo real con rtrvc)
```

La interfaz web de entrenamiento e inferencia del proyecto original se incluye en el paquete y se puede abrir desde la página «Más».

### Requisitos del entorno

El desarrollo requiere Windows 10 u 11, Node.js 20 o posterior, Rust Stable y Python 3.13 para ejecutar los scripts de desarrollo.

### Desarrollo local

```bash
cd app
npm install
npm run tauri:dev    # Modo de desarrollo de escritorio; requiere WebView2 y la cadena de herramientas MSVC
npm run dev          # Vista previa de la interfaz solo en el navegador
```

### Pruebas

```bash
scripts\run_tests.bat    # Pruebas unitarias del backend
cd app && npm test       # Pruebas unitarias del frontend
```

Consulte la [guía de publicación](../release.md) para conocer el proceso de empaquetado y publicación de versiones.

</details>

## Licencia y autorización de uso de voces

El código fuente se distribuye bajo la [licencia MIT](../../LICENSE). Los pesos de los modelos, los paquetes de voces y los recursos de terceros están sujetos a sus respectivas licencias. Antes de utilizar la voz de otra persona para entrenamiento o conversión de voz, obtenga su autorización.

## Agradecimientos

- [RVC WebUI](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) aporta los algoritmos principales y sirve de base al proyecto.
- [ContentVec](https://github.com/auspicious3000/contentvec), [VITS](https://github.com/jaywalnut310/vits), [HiFi-GAN](https://github.com/jik876/hifi-gan) y [RMVPE](https://github.com/Dream-High/RMVPE) proporcionan los modelos acústicos y la extracción de tono.
- [faiss](https://github.com/facebookresearch/faiss) y [TorchGate](https://github.com/timsainb/TorchGate) proporcionan la recuperación de características y la reducción de ruido en tiempo real.
- [FastEnhancer](https://github.com/aask1357/fastenhancer) proporciona la arquitectura de red del modelo de campo cercano que utiliza «Solo mi voz».
- Datos de entrenamiento del modelo de campo cercano: voz de [AISHELL-3](https://www.openslr.org/93/), [VCTK](https://datashare.ed.ac.uk/handle/10283/3443), [LibriTTS-R](https://www.openslr.org/141/); ruido de [MUSAN](https://www.openslr.org/17/) y de la parte Freesound de [DNS Challenge](https://github.com/microsoft/DNS-Challenge); respuestas al impulso de sala de [OpenSLR SLR28](https://www.openslr.org/28/).
- Datos de evaluación del modelo de campo cercano: [AISHELL-1](https://www.openslr.org/33/), [THCHS-30](https://www.openslr.org/18/), [FLEURS](https://huggingface.co/datasets/google/fleurs), [JVNV](https://sites.google.com/site/shinnosuketakamichi/research-topics/jvnv_corpus), [AMI Meeting Corpus](https://groups.inf.ed.ac.uk/ami/corpus/), [BUT ReverbDB](https://speech.fit.vut.cz/software/but-speech-fit-reverb-database).
- [FCPE](https://github.com/CNChTu/FCPE), [Parselmouth](https://github.com/YannickJadoul/Parselmouth) y [torchcrepe](https://github.com/maxrmorrison/torchcrepe) proporcionan algoritmos de tono opcionales.
- [PyMSS](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) y [Ultimate Vocal Remover](https://github.com/Anjok07/ultimatevocalremovergui) proporcionan el motor de separación de voces y los modelos de separación.
- [FFmpeg](https://github.com/FFmpeg/FFmpeg) se encarga del procesamiento de audio.
- [VB-Audio Virtual Cable](https://vb-audio.com/Cable/) proporciona la tarjeta de sonido virtual que envía la voz convertida a los juegos y las aplicaciones de chat de voz.
