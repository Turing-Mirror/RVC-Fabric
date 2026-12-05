<div align="center">

<!-- lang-nav -->
[简体中文](../../README.md)　　[繁體中文](./README_zh-TW.md)　　[English](./README_en.md)　　[日本語](./README_ja.md)　　[한국어](./README_ko.md)　　[Español](./README_es.md)　　Français　　[Русский](./README_ru.md)
<!-- lang-nav -->

<p><img src="images/hero.png" alt="RVC Fabric" width="860"></p>

RVC Fabric est un logiciel de conversion de voix en temps réel pour Windows, développé à partir de [RVC](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI).<br>Il transforme la voix en temps réel dans QQ, Discord et les discussions vocales des jeux, et y diffuse directement de la musique et des effets sonores.

**[Télécharger pour Windows](https://www.turingmirror.com/releases/rvc-fabric/setup.exe)**　　[Site officiel](https://www.turingmirror.com/products/rvc-fabric/)　　[Versions publiées](https://github.com/Turing-Mirror/RVC-Fabric/releases)

</div>

## Principales fonctionnalités

### Conversion de voix en temps réel

Lorsque vous choisissez une voix et activez la conversion, le signal du microphone est transmis aux applications de discussion vocale avec la voix choisie. Vous pouvez revenir à votre voix d’origine en un clic. Le logiciel intègre un noise gate, un compresseur et un égaliseur à cinq bandes, et permet d’enregistrer les paramètres ajustés sous forme de préréglages.

### Bibliothèque audio

La bibliothèque audio permet de gérer la musique, les effets sonores et les extraits audio. Un double-clic sur un élément envoie son audio dans la discussion vocale avec votre voix transformée. Chaque élément permet la lecture superposée, la lecture en boucle et un réglage indépendant du volume. Vous pouvez aussi lui attribuer des raccourcis clavier globaux pour contrôler directement la lecture pendant une partie.

<div align="center"><img src="images/audio.png" alt="Bibliothèque audio" width="860"></div>

### Voix et entraînement

La communauté propose des modèles de voix à télécharger directement, avec reprise des téléchargements interrompus. Vous pouvez également entraîner de nouvelles voix à partir de vos propres données audio. L’assistant d’entraînement effectue successivement le découpage audio, l’extraction des caractéristiques, l’entraînement du modèle et l’exportation de l’index. Le logiciel propose aussi des outils de séparation vocale et de synthèse vocale à partir de texte.

### Prise en charge des cartes graphiques

Les cartes graphiques NVIDIA utilisent l’accélération CUDA, tandis que les cartes AMD et Intel utilisent DirectML. L’assistant d’installation détecte le matériel et configure l’environnement d’exécution correspondant.

## Démarrage rapide

1. Installez RVC Fabric et suivez les instructions pour configurer ses composants. Redémarrez l’ordinateur après avoir installé la carte son virtuelle VB-Cable.
2. Sélectionnez le microphone dans « Appareil et audio » et réglez la sortie sur CABLE Input. Dans les paramètres vocaux de QQ, Discord ou du jeu, réglez le microphone sur CABLE Output.
3. Choisissez une voix sur la page d’accueil et activez la conversion de voix. Pour diffuser de la musique, ouvrez « Audio », importez un fichier et double-cliquez sur l’élément pour le lire dans la discussion vocale.
4. Sélectionnez votre casque comme périphérique d’écoute locale pour entendre à la fois votre voix transformée et la musique en cours de lecture.

## Communauté

| Plateforme | Compte |
| --- | --- |
| Bilibili | [Turing Mirror](https://space.bilibili.com/3546871148579062) |
| Douyin | [Turing Mirror](https://v.douyin.com/6NxXcrKK9cc) |
| RedNote | [Turing Mirror](https://www.xiaohongshu.com/user/profile/65f56bf1000000000b00e094) |
| YouTube | [Turing Mirror](https://www.youtube.com/@TuringMirror) |
| Groupe QQ | Communauté Turing Mirror, numéro de groupe 1077458748 |

<details>
<summary>Code QR du groupe QQ</summary>
<br>
<!-- qq-group -->
<img src="../../assets/brand/qq_group.jpg" alt="Code QR du groupe QQ" width="200">
<!-- qq-group -->
</details>

## Développement

<details>
<summary>Architecture, développement et tests</summary>

### Architecture

L’interface de bureau utilise Tauri, Rust et React. Un processus de travail Python en arrière-plan effectue tous les calculs, et les deux composants communiquent au moyen d’un protocole fondé sur des fichiers JSON.

```text
RVC Fabric.exe (Tauri + Rust + React)
    │  command.json / status.json / worker.pid
    ▼
Runtime\pythonw.exe tools/realtime_worker.py (Python 3.9, CUDA ou DirectML)
    └─ gui_v1.py (entrée et sortie audio et inférence en temps réel avec rtrvc)
```

L’interface web d’entraînement et d’inférence du projet d’origine est incluse dans le paquet et peut être ouverte depuis la page « Plus ».

### Prérequis

Le développement nécessite Windows 10 ou 11, Node.js 20 ou une version ultérieure, Rust Stable et Python 3.13 pour exécuter les scripts de développement.

### Développement local

```bash
cd app
npm install
npm run tauri:dev    # Mode de développement de l’application de bureau ; nécessite WebView2 et la chaîne d’outils MSVC
npm run dev          # Aperçu de l’interface dans le navigateur uniquement
```

### Tests

```bash
scripts\run_tests.bat    # Tests unitaires du backend
cd app && npm test       # Tests unitaires du frontend
```

Consultez le [guide de publication](../release.md) pour les procédures de création des paquets et de publication des versions.

</details>

## Licence et autorisation d’utilisation des voix

Le code source est distribué sous [licence MIT](../../LICENSE). Les poids des modèles, les packs de voix et les ressources tierces sont soumis à leurs licences respectives. Obtenez l’autorisation de la personne concernée avant d’utiliser sa voix pour l’entraînement ou la conversion de voix.

## Remerciements

- [RVC WebUI](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) fournit les algorithmes principaux et constitue la base du projet.
- [ContentVec](https://github.com/auspicious3000/contentvec), [VITS](https://github.com/jaywalnut310/vits), [HiFi-GAN](https://github.com/jik876/hifi-gan) et [RMVPE](https://github.com/Dream-High/RMVPE) fournissent les modèles acoustiques et l’extraction de la hauteur tonale.
- [faiss](https://github.com/facebookresearch/faiss) et [TorchGate](https://github.com/timsainb/TorchGate) assurent la recherche de caractéristiques et la réduction du bruit en temps réel.
- [FastEnhancer](https://github.com/aask1357/fastenhancer) fournit l’architecture du modèle de champ proche utilisé par « Ma voix uniquement ».
- Données d’entraînement du modèle de champ proche : voix issues de [AISHELL-3](https://www.openslr.org/93/), [VCTK](https://datashare.ed.ac.uk/handle/10283/3443), [LibriTTS-R](https://www.openslr.org/141/) ; bruit issu de [MUSAN](https://www.openslr.org/17/) et de la partie Freesound de [DNS Challenge](https://github.com/microsoft/DNS-Challenge) ; réponses impulsionnelles de salle issues de [OpenSLR SLR28](https://www.openslr.org/28/).
- Données d’évaluation du modèle de champ proche : [AISHELL-1](https://www.openslr.org/33/), [THCHS-30](https://www.openslr.org/18/), [FLEURS](https://huggingface.co/datasets/google/fleurs), [JVNV](https://sites.google.com/site/shinnosuketakamichi/research-topics/jvnv_corpus), [AMI Meeting Corpus](https://groups.inf.ed.ac.uk/ami/corpus/), [BUT ReverbDB](https://speech.fit.vut.cz/software/but-speech-fit-reverb-database).
- [FCPE](https://github.com/CNChTu/FCPE), [Parselmouth](https://github.com/YannickJadoul/Parselmouth) et [torchcrepe](https://github.com/maxrmorrison/torchcrepe) fournissent des algorithmes optionnels d’estimation de la hauteur tonale.
- [PyMSS](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) et [Ultimate Vocal Remover](https://github.com/Anjok07/ultimatevocalremovergui) fournissent le moteur de séparation vocale et les modèles de séparation.
- [FFmpeg](https://github.com/FFmpeg/FFmpeg) assure le traitement audio.
- [VB-Audio Virtual Cable](https://vb-audio.com/Cable/) fournit la carte son virtuelle qui transmet la voix transformée aux jeux et aux applications de discussion vocale.
