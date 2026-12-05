/** 设置页「致谢」：与 README 的致谢一致，按用途分组。名称是专有名词，不翻译。 */
export type CreditGroup = { titleKey: string; items: { name: string; url: string }[] };

export const CREDITS: CreditGroup[] = [
  {
    titleKey: "credits.core",
    items: [
      { name: "RVC WebUI", url: "https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI" },
    ],
  },
  {
    titleKey: "credits.acoustic",
    items: [
      { name: "ContentVec", url: "https://github.com/auspicious3000/contentvec" },
      { name: "VITS", url: "https://github.com/jaywalnut310/vits" },
      { name: "HiFi-GAN", url: "https://github.com/jik876/hifi-gan" },
      { name: "RMVPE", url: "https://github.com/Dream-High/RMVPE" },
      { name: "FCPE", url: "https://github.com/CNChTu/FCPE" },
      { name: "Parselmouth", url: "https://github.com/YannickJadoul/Parselmouth" },
      { name: "torchcrepe", url: "https://github.com/maxrmorrison/torchcrepe" },
    ],
  },
  {
    titleKey: "credits.retrieval",
    items: [
      { name: "faiss", url: "https://github.com/facebookresearch/faiss" },
      { name: "TorchGate", url: "https://github.com/timsainb/TorchGate" },
    ],
  },
  {
    titleKey: "credits.separation",
    items: [
      { name: "PyMSS", url: "https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI" },
      { name: "Ultimate Vocal Remover", url: "https://github.com/Anjok07/ultimatevocalremovergui" },
    ],
  },
  {
    titleKey: "credits.nearfieldModel",
    items: [
      { name: "FastEnhancer", url: "https://github.com/aask1357/fastenhancer" },
    ],
  },
  {
    titleKey: "credits.nearfieldTrain",
    items: [
      { name: "AISHELL-3", url: "https://www.openslr.org/93/" },
      { name: "VCTK", url: "https://datashare.ed.ac.uk/handle/10283/3443" },
      { name: "LibriTTS-R", url: "https://www.openslr.org/141/" },
      { name: "MUSAN", url: "https://www.openslr.org/17/" },
      { name: "DNS Challenge", url: "https://github.com/microsoft/DNS-Challenge" },
      { name: "OpenSLR SLR28", url: "https://www.openslr.org/28/" },
    ],
  },
  {
    titleKey: "credits.nearfieldEval",
    items: [
      { name: "AISHELL-1", url: "https://www.openslr.org/33/" },
      { name: "THCHS-30", url: "https://www.openslr.org/18/" },
      { name: "FLEURS", url: "https://huggingface.co/datasets/google/fleurs" },
      { name: "JVNV", url: "https://sites.google.com/site/shinnosuketakamichi/research-topics/jvnv_corpus" },
      { name: "AMI Meeting Corpus", url: "https://groups.inf.ed.ac.uk/ami/corpus/" },
      { name: "BUT ReverbDB", url: "https://speech.fit.vut.cz/software/but-speech-fit-reverb-database" },
    ],
  },
  {
    titleKey: "credits.tools",
    items: [
      { name: "FFmpeg", url: "https://github.com/FFmpeg/FFmpeg" },
      { name: "VB-Audio Virtual Cable", url: "https://vb-audio.com/Cable/" },
    ],
  },
];
