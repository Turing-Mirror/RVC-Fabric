# RVC-Fabric 分离模型兼容性 v1 报告

分支：`Neptune`。本次在 Colab `sep-compat` 重新完成验证；产品加载 74/74，完整模型初始化 74/74，公共 core 入口 74/74。15 个真实分离案例的所有输出均与预 v1 加载器逐样本相同，最大绝对差为 0。

## 执行环境与比较口径

- 模型下载、pickle 内容探测、模型初始化和真实分离全部在独立 Colab T4 高内存会话执行，未操作 `nf-v5a`。推理固定使用 CPU、2 个 Torch 线程。
- Colab 精确安装 Python **3.9.13**、PyTorch **2.0.0+cu118**；NumPy 1.23.5、SciPy 1.9.3、librosa 0.9.1、OmegaConf 2.0.6 与本机 Runtime 相同。Linux 音频依赖 PyAV 为 12.3.0，本机为 10.0.0；没有修改发行 Runtime。
- 本地只运行单进程、单线程的 51 项轻量单元测试，没有在本轮恢复后运行本地下载、模型探测或分离。
- 前端与未修改的后端文件采用上传时 `70796cef` 的快照；后续其他人的前端工作区改动没有纳入这组检查。本次最终修改的 12 个源码/测试/开发文档文件，已与 Colab 实测版本逐字节核对 SHA-256。
- P：预安全改动 `dd37d99f0f4c2191a00ca313497579ecbd478dcd`（`ea46855c^`）中的加载器；B：本次修复前 `a21fb2096c73617eb2732c2b2ae2263ee58b638f` 的安全策略；A：本次修复。B 与恢复时 HEAD 的五个加载入口没有差异。
- 基线通过 `git show` 导出原文，在 Colab 内存中编译执行，未切换或回退工作区。B 比较适配器只移除新增内部参数 `checkpoint_kind`，不改变旧加载器行为。旧轮本地记录包含该参数不匹配造成的 VR 失败，本报告不使用这些记录。
- 比较目标是加载器。P、A 使用同一份推理代码和本次 Runtime 算子兼容修复，故不把本次新修的算子缺失归算为加载器差异。使用默认结构、原始权重、原始 YAML，不转换模型。
- 本次短片段为既有 WAV 的 2 秒、44,100 Hz、双声道 FLOAT WAV；随机种子 0，Demucs shifts=0，保存各模型全部输出 stem。
- 输入 SHA-256：`ebcac5866c2a1ae30577161371f9cd67355d3e9749180b993d6f583648612785`。

## 目录、下载路径与取样

实际读取 `tools/pymss/resources/model_catalog.json` 的 `models` 数组，共 **319** 项；旧元数据 `model_count` 为 352，统计没有采用该字段。目录权重合计 **182,515,034,157 字节**（182.52 GB），超过 40 GB 门槛。选取 **74** 个模型、**135** 个去重文件，共 **18,756,483,890 字节**。所有 135 个文件都通过产品下载器的字节数与 SHA-256 校验。

`tools/pymss/model_download.py` 的 `remote_url`、`_download_file`、`_already_valid` 直接用于下载；使用产品 Hugging Face / ModelScope / hf-mirror 源，没有改下载协议。`configs/online_catalog.json` 的 29 个 `assets/pymss` 下载文件全部纳入，其大小和 SHA-256 与 PyMSS 同名文件逐项相同，故覆盖了应用下载页的另一组镜像 URL。当前没有单独的 UVR5 下载路径，也没有 MDX23C 目录项；没有据此推测或增加未观测的 globals。

取样包括全部 26 个 `.th`，每个目录架构／model_type／格式组至少 2 个（仅 1 个时全选），全部 29 个应用 VR 下载、全部 5 个 Apollo，以及目录未独立标注但实际使用不同实现的两个 HyperACE 模型。其余 **245** 个权重按任务卡预算规则跳过，逐项列在附录。

| 目录架构 | model_type | 格式 | 目录数 | 本次模型数 | 入口 |
| --- | --- | --- | --- | --- | --- |
| apollo | apollo | .ckpt | 5 | 5 | S |
| bandit | bandit | .ckpt | 1 | 1 | S |
| bandit_v2 | bandit_v2 | .ckpt | 6 | 2 | S |
| bs_roformer | bs_roformer | .ckpt | 93 | 4 | S |
| demucs | legacy_demucs | .th | 18 | 18 | L |
| htdemucs | htdemucs | .ckpt | 2 | 2 | S |
| htdemucs | htdemucs | .th | 6 | 6 | S |
| mel_band_roformer | mel_band_roformer | .ckpt | 143 | 2 | S |
| scnet | scnet | .ckpt | 13 | 2 | S |
| tasnet | legacy_tasnet | .th | 2 | 2 | L |
| unknown | mel_band_roformer | .ckpt | 1 | 1 | S |
| vr | vr | .pth | 29 | 29 | V |


入口代号：L=`tools/pymss_core/modules/legacy_demucs.py::_load_raw_checkpoint`；V=`tools/pymss/modules/vocal_remover/vr_separator.py::load_model`；S=`tools/pymss/separator.py::_load_state_dict`；C=`tools/pymss_core/checkpoint.py::load_state_dict`。这些入口最终均由 `infer/lib/safe_load.py` 约束。

## 修改文件与设计

| 文件 | 修改 |
| --- | --- |
| `infer/lib/checkpoint_data.py` | 集中固定的 26 项 exact module/name 表；Demucs/OmegaConf/typing 使用惰性名称或数据标记，版本字符串、Fraction、NumPy 数值元数据使用受限适配器。 |
| `infer/lib/safe_load.py` | 普通路径保留 weights_only；只有明确分离入口在 UnpicklingError 后使用带固定表的受限 pickle_module，禁止任意 globals、无约束回退、旧 API 降级。共享受限 Unpickler 保留 HuBERT 的原有哈希约束。 |
| 四个分离加载文件 | separator.py、checkpoint.py、legacy_demucs.py、vr_separator.py 传内部 checkpoint_kind="separation"；没有新增用户开关。 |
| `tools/pymss_core/modules/look2hear/apollo.py` | 旧 Torch 缺少 F.rms_norm 时走该层已有数学实现。 |
| `tools/pymss_core/modules/bs_roformer/transformer.py` | 旧 Torch 的低精度推理以 FP32 累积计算同一 RMSNorm，再恢复输入精度；保留原 epsilon。 |
| `tools/pymss/modules/vocal_remover/vr_separator.py` | AMP 关闭时不指定 float16，保留显式 disabled 上下文；避免 Torch 2.0 仍校验 CPU float16 而中止真实分离，同时禁止外层 AMP 泄入。 |
| `tests/test_separation_checkpoint_data.py` | 12 项真实微型 checkpoint 回归：原始类构造/状态方法不执行、精确模块限制、恶意 pickle、Fraction、NumPy、旧 TAR 等。 |
| `tests/test_separation_runtime_compat.py` | 3 项实际算子/VR 批处理回归：旧 RMSNorm API、半精度数值与零输入、CPU 不指定 half 且关闭外层 AMP。 |
| `scripts/dev/separation_compat.py`、`scripts/dev/README.md` | 可配置的目录取样、产品下载器、原始 pickle 名称扫描、三阶段实际加载/完整构造、公共 core 入口、Apollo 无 sidecar 路径、真实分离与所有 stem 比较；注明只在 Colab 运行模型操作。 |
| 本报告 | 完整目录、文件身份与大小、入口、前后结果、真实输出及未完成事项。 |


受限 Unpickler 在实例上绑定精确名称查找，防止 Torch 2.0 的 Storage 包装器按类名绕过模块限制。未知名称仍拒绝；保留 TorchScript、旧 TAR 和调用方 weights_only=False 的拒绝路径。没有导入原 Demucs/OmegaConf 可执行类，没有使用从文件自动生成的生产白名单。

依据：Python 官方说明允许通过 [限制 find_class 的 globals](https://docs.python.org/3.9/library/pickle.html#restricting-globals) 定制解析；本次同时核对了 [PyTorch 2.0.0 实际序列化实现](https://github.com/pytorch/pytorch/blob/v2.0.0/torch/serialization.py)，并用真实 PyTorch 与恶意样本验证，而非依赖新版 add_safe_globals。

## 加载与完整模型构造

| 验证 | P 通过/总数 | B 通过/总数 | A 通过/总数 |
| --- | --- | --- | --- |
| 产品实际入口 | 74/74 | 49/74 | 74/74 |
| 完整结构与权重初始化 | 74/74 | 不重复构造：失败原因见文件表 | 74/74 |
| 公共 core 原始文件入口 | 70/74 | 48/74 | 74/74 |
| Apollo 原始文件（无 sidecar） | 5/5 | 0/5 | 5/5 |


B 中的失败均保留在逐文件结果中。公共 core 的 P 结果按原实现记录，包括原有 Demucs model/tasnet 桩缺失；没有把其他入口的成功代填到 core。Apollo_LQ 的正常路径有相邻 state_dict 辅助权重；另外把同一原始 ckpt 原样硬链接到没有 sidecar 的目录，确认迁入原文件也能加载和真实分离。

## 真实分离

P 与 A 均运行产品 `create_separator`/`MSSeparator` 和 `process_folder`，没有模型或推理 mock。逐项验证输出 stem 集合、采样率、长度、声道、有限值以及 FLOAT WAV 解码样本。下表 15 个案例均成功，所有 stem 的最大样本差为 0；这证明短片段上的输出一致性，不是长音频吞吐、听感质量或 Windows 设备集成测试。

| 模型 | 实际模型类 | 输出 stem 数 | 采样率/帧数/声道 | P | A | 最大绝对差 |
| --- | --- | --- | --- | --- | --- | --- |
| Apollo_LQ_MP3_restoration.ckpt | Apollo | 2 | 44100/88200/2 | 通过 | 通过 | 0.0 |
| apollo_model.ckpt | Apollo | 2 | 44100/88200/2 | 通过 | 通过 | 0.0 |
| checkpoint-cmn_state_dict.ckpt | Bandit | 3 | 48000/96000/2 | 通过 | 通过 | 0.0 |
| 0d19c1c6-0f06f20e.th | LegacyV3Demucs | 4 | 44100/88200/2 | 通过 | 通过 | 0.0 |
| 75fc33f5-1941ce65.th | LegacyHDemucs | 4 | 44100/88200/2 | 通过 | 通过 | 0.0 |
| demucs48_hq-28a1282c.th | LegacyDemucs | 4 | 44100/88200/2 | 通过 | 通过 | 0.0 |
| tasnet.th | LegacyConvTasNet | 4 | 44100/88200/2 | 通过 | 通过 | 0.0 |
| UVR-DeNoise-Lite.pth | VRSeparator | 2 | 44100/88064/2 | 通过 | 通过 | 0.0 |
| 4_HP-Vocal-UVR.pth | VRSeparator | 2 | 44100/88064/2 | 通过 | 通过 | 0.0 |
| model_bandit_plus_dnr_sdr_11.47.ckpt | MultiMaskMultiSourceBandSplitRNNSimple | 3 | 44100/88200/2 | 通过 | 通过 | 0.0 |
| model_mel_band_roformer_experimental_ep_53_sdr_5.1235.ckpt | MelBandRoformer | 4 | 44100/88200/2 | 通过 | 通过 | 0.0 |
| bs_mega_53stem_hh_mvsep.ckpt | BSRoformer | 2 | 44100/88200/2 | 通过 | 通过 | 0.0 |
| model_htdemucs_ep_21_sdr_13.6970.ckpt | HTDemucs | 2 | 44100/88200/2 | 通过 | 通过 | 0.0 |
| model_scnet_ep_30_sdr_15.1291.ckpt | SCNet | 2 | 44100/88200/2 | 通过 | 通过 | 0.0 |
| bs_roformer_voc_hyperacev2.ckpt | BSRoformerHyperACE | 2 | 44100/88200/2 | 通过 | 通过 | 0.0 |


Apollo_LQ 行使用原始 ckpt、没有辅助权重。两个 VR 案例覆盖不同网络实现；另有 LegacyDemucs、LegacyV3Demucs、LegacyHDemucs、LegacyConvTasNet、HTDemucs、Bandit v1/v2、SCNet、MelBandRoformer、BSRoformer 和 HyperACE。

## 检查、配置、发布与未完成事项

- 本地发行 Runtime 轻量回归：51/51；Colab 同版本轻量回归：51/51。微型 tensor/伪造 pickle 在单一进程运行，不加载目录模型。
- 全量 Python、前端单元测试、语言包检查和前端构建结果见下表及错误说明。

| Colab 检查 | 退出码 | 日志 |
| --- | --- | --- |
| pre-v1-core | 1 | `pre-v1-core.log` |
| safe-before-core | 1 | `safe-before-core.log` |
| safe-after-core | 0 | `safe-after-core.log` |
| pre-v1-raw-all-apollo | 0 | `pre-v1-raw-all-apollo.log` |
| safe-before-raw-all-apollo | 1 | `safe-before-raw-all-apollo.log` |
| safe-after-raw-all-apollo | 0 | `safe-after-raw-all-apollo.log` |
| comparison-final | 0 | `comparison-final.log` |
| python-full | 1 | `python-full.log` |
| npm-ci | 0 | `npm-ci.log` |
| frontend-test | 1 | `frontend-test.log` |
| frontend-i18n | 0 | `frontend-i18n.log` |
| frontend-build | 0 | `frontend-build.log` |
| environment | 0 | `environment.log` |
| unit-final | 0 | `unit-final.log` |
| vr-pre-v1-final | 0 | `vr-pre-v1-final.log` |
| vr-safe-after-final | 0 | `vr-safe-after-final.log` |
| engine-payload | 0 | `engine-payload.log` |


全量 Python：749 项，723 通过、19 跳过、2 失败、5 错误。失败/错误分别是：模拟 CNB 发布缺少临时 `catalog/updater.json`；旧测试读取已不存在的 `nativeDialog.ts`；开发发布脚本使用 Python 3.9 没有的 `hashlib.file_digest`；两项 realtime_math 因 Colab 分离环境未安装 fairseq 而未进入断言；DSP 全链预算测得 3.43 ms/21.33 ms（16.1%，测试要求低于 15%）；训练面板静态测试仍寻找源码中没有的 `phase === "skip"`。本次不修改这些测试、相关业务代码或性能门槛。

前端：62 个文件中 61 个通过，367 项中 366 项通过；`AudioHotkeyEditor` 的旧测试未找到文字为“添加快捷键”的按钮。ESLint、TypeScript、设计检查、Vite 构建通过。语言包本身 8×2711 项检查通过；诊断共享库的 locale 同步子检查因 Colab 没有兄弟目录 `fabric-diagnostics/locales` 而跳过，不能计为已验证。引擎负载准备步骤通过，且新增 `infer/lib/checkpoint_data.py` 已实际进入负载。

生产配置默认值、新语言键、数据库迁移：均无。已有 `model.safeLoadRejected` 键继续用于实际拒绝，不增加正常模型的提示或操作步骤。开发脚本参数如下：

| 参数 | 默认值 |
| --- | --- |
| --all-budget-gb | 40（十进制 GB） |
| --samples-per-group | 2 |
| --workers | 3 |
| --timeout | 60 秒 |
| --sources | modelscope huggingface hf-mirror（本次运行优先 huggingface） |
| --threads | 2 |
| --pickle-limit-bytes | 67108864 |
| --poll-seconds | 5 |
| --seconds / --seed | 2 / 0 |
| --label / --loader | safe-after / product |
| --pre-v1-ref / --safe-before-ref | ea46855c^ / a21fb209 |
| --baseline-dir | 空：从本仓库 git show；Colab 使用精确导出的文本目录 |
| --build / --watch / --retry-failures / --raw-apollo | 均关闭 |
| --models | 空；真实分离时明确指定 |
| --cache / --input | cache 必填；已有 clip.wav 时无需 input |


- 按预算未下载或测试的 245 个目录权重不能声称全部已验证；逐项 S 标注见下。目录未提供 MDX23C，未做额外模型取样。
- LegacyBagOfModels 是多个已覆盖 Demucs 网络的组合包装；组合文件已逐个完整初始化，真实分离选择各底层网络架构的训练模型，没有逐一运行每个组合模型。
- 没有运行本机真实模型、GUI、Windows 音频设备、长音频或干净机安装验收；没有 Rust 改动，本轮按新本地执行规则不运行 Windows Rust 编译，Colab 也不替代 MSVC/WebView2 验收。
- 发布需要包含全部 Python 引擎文件（特别是新增 infer/lib/checkpoint_data.py），重建含引擎的安装包；仅发布网页 GUI patch 不会交付此修复。本轮不推送、不发布、不部署。
- GSV 未修改。两产品现有 PyMSS/PyMSS_core 副本宜后续共用一个固定版本的源；本轮不重构。GSV 可复用本清单、哈希与同名模型文件，按卡单独使用其 Runtime 验证，不必重复全部矩阵。
- 原始结果、环境包版本、完整日志及两组输出保存在 `D:/Dev/Turing-Mirror/sep-compat-v1/colab/`；模型未纳入 Git。Colab 会话在取回这些证据后停止，状态另记于本报告末尾。

### 检查日志摘要

`python-full`：

```text
ERROR: test_publish_retains_cnb_metadata_push (test_cnb_release.ReleaseCatalogTests)
ERROR: test_hint_is_cleared_in_a_finally (test_dsp_voice.NativeDialogHintTests)
ERROR: test_download_hash_detects_same_size_corruption (test_prepare_setup_release.CandidateValidationTests)
ERROR: test_get_f0_post_branchless_matches_reference (test_realtime_math.RealtimeMathTests)
ERROR: test_index_blend_gpu_matches_cpu_reference (test_realtime_math.RealtimeMathTests)
FAIL: test_all_effects_on_under_15_percent (test_dsp_voice.ChainBudgetTests)
FAIL: test_panel_keeps_skip_text_on_msg (test_train_worker.TrainPartialWarningUiTests)
Ran 749 tests in 22.832s
FAILED (failures=2, errors=5, skipped=19)
```

`frontend-test`：

```text
       |               ^
     46|   act(() => add!.click());
     47|   await tick();

⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯[1/1]⎯


 Test Files  1 failed | 61 passed (62)
      Tests  1 failed | 366 passed (367)
   Start at  07:08:58
   Duration  39.25s (transform 2.28s, setup 0ms, import 8.15s, tests 9.54s, environment 12.45s)

```

`frontend-i18n`：

```text

> rvc-fabric@1.9.0 check:i18n
> node scripts/check_i18n.mjs && python ../scripts/sync_diag_locales.py --check

i18n 校验通过：8 个语言包 × 2711 条，结构与占位符一致；引用的 1985 个 key 全部有着落，包里也没有无人引用的死文案
Diagnostic locales not checked: /content/sep-compat/fabric-diagnostics/locales not found.
```

`frontend-build`：

```text
frontend/assets/es-ES-D0DZLYoj.js                                   196.37 kB │ gzip:  64.31 kB
frontend/assets/fr-FR-DlbzPXZ3.js                                   207.94 kB │ gzip:  66.55 kB
frontend/assets/ko-KR-C2OhfYPD.js                                   210.19 kB │ gzip:  66.58 kB
frontend/assets/ja-JP-DXKGZhYM.js                                   233.64 kB │ gzip:  68.87 kB
frontend/assets/ru-RU-BS-0iTDM.js                                   293.71 kB │ gzip:  76.31 kB
frontend/assets/index-DcNJIcgl.js                                   673.29 kB │ gzip: 227.75 kB

(!) Some chunks are larger than 500 kB after minification. Consider:
- Using dynamic import() to code-split the application
- Use build.rollupOptions.output.manualChunks to improve chunking: https://rollupjs.org/configuration-options/#output-manualchunks
- Adjust chunk size limit for this warning via build.chunkSizeWarningLimit.
✓ built in 3.52s
```

## 附录一：全部 319 个目录权重

大小为源索引中的实际字节数。S 表示“目录总量超过 40 GB，已覆盖全部 .th 及每架构／入口／格式样本，按预算规则跳过”，不是加载失败。P/B/A 为产品入口；C-A 为修复后公共 core；构造为修复后真实结构和权重初始化。

| 相对文件路径 | 架构 / model_type | 格式 | 字节数 | 入口 | P | B | A | C-A | 构造 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `cleanup/audio_restoration/Apollo_LQ_MP3_restoration.ckpt` | apollo / apollo | .ckpt | 66541845 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `cleanup/audio_restoration/apollo_model.ckpt` | apollo / apollo | .ckpt | 66532080 | S | 通过 | 拒绝 `torch.torch_version.TorchVersion` | 通过 | 通过 | 通过 |
| `cleanup/audio_restoration/apollo_model_v2.ckpt` | apollo / apollo | .ckpt | 38159792 | S | 通过 | 拒绝 `torch.torch_version.TorchVersion` | 通过 | 通过 | 通过 |
| `cleanup/audio_restoration/model_apollo_vocals_ep_54.ckpt` | apollo / apollo | .ckpt | 194278526 | S | 通过 | 拒绝 `torch.torch_version.TorchVersion` | 通过 | 通过 | 通过 |
| `cleanup/crowd_removal/mel_band_roformer_crowd_aufr33_viperx_sdr_8.7144.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913096801 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `cleanup/noise_bleed_control/denoise_mel_band_roformer_aufr33_aggr_sdr_27.9768.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913097300 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `cleanup/noise_bleed_control/denoise_mel_band_roformer_aufr33_sdr_27.9959.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913097300 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `cleanup/noise_bleed_control/kimmel_unwa_ft2_bleedless.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913101368 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `cleanup/noise_bleed_control/mel_band_roformer_bleed_suppressor_v1.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913102724 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `cleanup/noise_bleed_control/mel_band_roformer_denoise_debleed_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `cleanup/noise_bleed_control/mel_band_roformer_instrumental_bleedless_v1_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `cleanup/noise_bleed_control/mel_band_roformer_instrumental_bleedless_v2_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `cleanup/noise_bleed_control/mel_band_roformer_instrumental_bleedless_v3_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/apollo_model_uni.ckpt` | apollo / apollo | .ckpt | 146867952 | S | 通过 | 拒绝 `torch.torch_version.TorchVersion` | 通过 | 通过 | 通过 |
| `experimental_general/BS-Roformer_LargeV1.ckpt` | bs_roformer / bs_roformer | .ckpt | 740263433 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/bs_roformer_anvuew_sdr_12.45.ckpt` | bs_roformer / bs_roformer | .ckpt | 204485563 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/BS_Roformer_FNF_V1.ckpt` | bs_roformer / bs_roformer | .ckpt | 613995746 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/bs_roformer_ft1_anvuew_sdr_12.55.ckpt` | bs_roformer / bs_roformer | .ckpt | 204493312 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/bs_roformer_mag_anvuew.ckpt` | bs_roformer / bs_roformer | .ckpt | 204502577 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/bs_roformer_revive.ckpt` | bs_roformer / bs_roformer | .ckpt | 639326600 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/bs_roformer_revive2.ckpt` | bs_roformer / bs_roformer | .ckpt | 639326600 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/bs_roformer_revive3e.ckpt` | bs_roformer / bs_roformer | .ckpt | 639326600 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/checkpoint-cmn_state_dict.ckpt` | bandit_v2 / bandit_v2 | .ckpt | 149097604 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `experimental_general/checkpoint-deu_state_dict.ckpt` | bandit_v2 / bandit_v2 | .ckpt | 149097604 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `experimental_general/checkpoint-eng_state_dict.ckpt` | bandit_v2 / bandit_v2 | .ckpt | 149097604 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/checkpoint-fao_state_dict.ckpt` | bandit_v2 / bandit_v2 | .ckpt | 149097604 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/checkpoint-fra_state_dict.ckpt` | bandit_v2 / bandit_v2 | .ckpt | 149097604 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/checkpoint-spa_state_dict.ckpt` | bandit_v2 / bandit_v2 | .ckpt | 149097604 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/Fullness.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913091027 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/INSTV8.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/INSTV9.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/mel_band_roformer_small.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 202573672 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/melband_roformer_small_v1.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 202583890 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/MelBandRoformerBigSYHFTV1.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 1479738496 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/MelBandRoformerSYHFT.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913096702 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/MelBandRoformerSYHFTB1.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913106158 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/MelBandRoformerSYHFTV2.5.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913090472 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/MelBandRoformerSYHFTV2.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913095346 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/MelBandRoformerSYHFTV3Epsilon.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913090472 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/merge_syhft.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913036186 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/model2.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913106158 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/model3.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913106158 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/model_bs_roformer_ep_937_sdr_10.5309.ckpt` | bs_roformer / bs_roformer | .ckpt | 393068365 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/model_jazz_scnet.ckpt` | scnet / scnet | .ckpt | 42458509 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `experimental_general/model_mel_band_roformer_ep_3_sdr_14.8359.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 2739398173 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/bs_roformer_inst_hyperacev2.ckpt` | bs_roformer / bs_roformer | .ckpt | 288725646 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `instrumental/essid_mel_inst.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913106900 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/essid_mel_inst_old.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913107578 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/Inst_ExperimentalV1.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/Inst_Fv8.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913027055 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/Inst_Fv9.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913090472 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/inst_gaboxFlowersV10.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 489571079 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/Inst_GaboxFv9.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913091027 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/Inst_GaboxV7.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/last_mel_band_roformer.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 2739327117 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_2_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_3_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_becruily.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913106900 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_fullness_noise_v4_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_fullness_v1_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_fullness_v2_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_fullness_v3_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_fullness_v4_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913091027 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_fv7z_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913031195 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_fv8_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_fv8b_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913027055 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_fvx_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_instv5_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_instv5n_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_instv6_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_instv6n_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_instv7_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_instv7n_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_instv8_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/mel_band_roformer_instrumental_instv8n_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/model_mel_band_roformer_ep_0_sdr_11.4805.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 2739362141 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/model_mel_band_roformer_ep_0_sdr_16.8230.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913097300 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `instrumental/Neo_InstVFX.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913090472 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `karaoke/bs_karaoke_gabox_IS.ckpt` | bs_roformer / bs_roformer | .ckpt | 204483448 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `karaoke/bs_roformer_karaoke_anvuew.ckpt` | bs_roformer / bs_roformer | .ckpt | 204486925 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `karaoke/bs_roformer_karaoke_frazer_becruily.ckpt` | bs_roformer / bs_roformer | .ckpt | 204436907 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `karaoke/mel_band_karaoke_fusion_aggressive.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913091027 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `karaoke/mel_band_karaoke_fusion_standard.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913091027 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `karaoke/mel_band_roformer_bve_gonza.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913090472 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `karaoke/mel_band_roformer_karaoke_becruily.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 1719139254 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `karaoke/mel_band_roformer_karaoke_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `karaoke/mel_band_roformer_karaoke_gabox_v2.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913090472 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `karaoke/model_mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913096801 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `karaoke/small_karaoke_gaboxaufr.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 202574227 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `legacy_models/0d19c1c6-0f06f20e.th` | demucs / legacy_demucs | .th | 178048329 | L | 通过 | 拒绝 `demucs.demucs.Demucs` | 通过 | 通过 | 通过 |
| `legacy_models/1ef250f1-592467ce.th` | demucs / legacy_demucs | .th | 267602121 | L | 通过 | 拒绝 `demucs.demucs.Demucs` | 通过 | 通过 | 通过 |
| `legacy_models/75fc33f5-1941ce65.th` | demucs / legacy_demucs | .th | 167407275 | L | 通过 | 拒绝 `demucs.hdemucs.HDemucs` | 通过 | 通过 | 通过 |
| `legacy_models/7d865c68-3d5dd56b.th` | demucs / legacy_demucs | .th | 167918783 | L | 通过 | 拒绝 `demucs.hdemucs.HDemucs` | 通过 | 通过 | 通过 |
| `legacy_models/7ecf8ec1-70f50cc9.th` | demucs / legacy_demucs | .th | 178048329 | L | 通过 | 拒绝 `demucs.demucs.Demucs` | 通过 | 通过 | 通过 |
| `legacy_models/902315c2-b39ce9c9.th` | demucs / legacy_demucs | .th | 167405611 | L | 通过 | 拒绝 `demucs.hdemucs.HDemucs` | 通过 | 通过 | 通过 |
| `legacy_models/9a6b4851-03af0aa6.th` | demucs / legacy_demucs | .th | 267602121 | L | 通过 | 拒绝 `demucs.demucs.Demucs` | 通过 | 通过 | 通过 |
| `legacy_models/cfa93e08-61801ae1.th` | demucs / legacy_demucs | .th | 167399275 | L | 通过 | 拒绝 `demucs.hdemucs.HDemucs` | 通过 | 通过 | 通过 |
| `legacy_models/demucs-e07c671f.th` | demucs / legacy_demucs | .th | 1062738817 | L | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_models/demucs.th` | demucs / legacy_demucs | .th | 2594202563 | L | 通过 | 拒绝 `demucs.model.Demucs` | 通过 | 通过 | 通过 |
| `legacy_models/demucs48_hq-28a1282c.th` | demucs / legacy_demucs | .th | 597870849 | L | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_models/demucs_extra-3646af93.th` | demucs / legacy_demucs | .th | 1062738817 | L | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_models/demucs_extra.th` | demucs / legacy_demucs | .th | 2594202563 | L | 通过 | 拒绝 `demucs.model.Demucs` | 通过 | 通过 | 通过 |
| `legacy_models/demucs_unittest-09ebc15f.th` | demucs / legacy_demucs | .th | 4194049 | L | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_models/e51eebcc-c1b80bdd.th` | demucs / legacy_demucs | .th | 167399275 | L | 通过 | 拒绝 `demucs.hdemucs.HDemucs` | 通过 | 通过 | 通过 |
| `legacy_models/ebf34a2db.th` | demucs / legacy_demucs | .th | 167390507 | L | 通过 | 拒绝 `demucs.hdemucs.HDemucs` | 通过 | 通过 | 通过 |
| `legacy_models/fa0cb7f9-100d8bf4.th` | demucs / legacy_demucs | .th | 167405675 | L | 通过 | 拒绝 `demucs.hdemucs.HDemucs` | 通过 | 通过 | 通过 |
| `legacy_models/HTDemucs4_FT_other.th` | htdemucs / htdemucs | .th | 84141271 | S | 通过 | 拒绝 `demucs.htdemucs.HTDemucs` | 通过 | 通过 | 通过 |
| `legacy_models/light.th` | demucs / legacy_demucs | .th | 1062727712 | L | 通过 | 拒绝 `demucs.model.Demucs` | 通过 | 通过 | 通过 |
| `legacy_models/tasnet-beb46fac.th` | tasnet / legacy_tasnet | .th | 44035981 | L | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_models/tasnet.th` | tasnet / legacy_tasnet | .th | 43973949 | L | 通过 | 拒绝 `demucs.tasnet.ConvTasNet` | 通过 | 通过 | 通过 |
| `legacy_vr/vr_backing_vocal/UVR-BVE-4B_SN-44100-1.pth` | vr / vr | .pth | 223650277 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_deecho/UVR-De-Echo-Aggressive.pth` | vr / vr | .pth | 127139365 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_deecho/UVR-De-Echo-Normal.pth` | vr / vr | .pth | 127139365 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_deecho_dereverb/UVR-DeEcho-DeReverb.pth` | vr / vr | .pth | 223650277 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_denoise/UVR-DeNoise-Lite.pth` | vr / vr | .pth | 17922277 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_denoise/UVR-DeNoise.pth` | vr / vr | .pth | 127139365 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_dereverb/UVR-DeReverb-aufr33-jarredou_4band_v4_ms_fullband.pth` | vr / vr | .pth | 58928133 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_harmonic_noise/Harmonic_Noise_Separation_yxlllc.pth` | vr / vr | .pth | 59320122 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_hp2/7_HP2-UVR.pth` | vr / vr | .pth | 550120123 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_hp2/8_HP2-UVR.pth` | vr / vr | .pth | 550131079 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_hp2/9_HP2-UVR.pth` | vr / vr | .pth | 550131079 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_instrumental_extraction/1_HP-UVR.pth` | vr / vr | .pth | 126792647 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_instrumental_extraction/2_HP-UVR.pth` | vr / vr | .pth | 126782699 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_karaoke/5_HP-Karaoke-UVR.pth` | vr / vr | .pth | 126782699 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_karaoke/6_HP-Karaoke-UVR.pth` | vr / vr | .pth | 126782699 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_mgm/MGM_HIGHEND_v4.pth` | vr / vr | .pth | 31861529 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_mgm/MGM_LOWEND_A_v4.pth` | vr / vr | .pth | 31938951 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_mgm/MGM_LOWEND_B_v4.pth` | vr / vr | .pth | 31938951 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_mgm/MGM_MAIN_v4.pth` | vr / vr | .pth | 31938951 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_sp/10_SP-UVR-2B-32000-1.pth` | vr / vr | .pth | 31938951 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_sp/11_SP-UVR-2B-32000-2.pth` | vr / vr | .pth | 31938951 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_sp/12_SP-UVR-3B-44100.pth` | vr / vr | .pth | 31938951 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_sp/13_SP-UVR-4B-44100-1.pth` | vr / vr | .pth | 31938951 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_sp/14_SP-UVR-4B-44100-2.pth` | vr / vr | .pth | 31938951 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_sp/15_SP-UVR-MID-44100-1.pth` | vr / vr | .pth | 31938951 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_sp/16_SP-UVR-MID-44100-2.pth` | vr / vr | .pth | 31938951 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_vocal_extraction/3_HP-Vocal-UVR.pth` | vr / vr | .pth | 126792647 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_vocal_extraction/4_HP-Vocal-UVR.pth` | vr / vr | .pth | 126792647 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `legacy_vr/vr_wind_instrumental/17_HP-Wind_Inst-UVR.pth` | vr / vr | .pth | 223661285 | V | 通过 | 通过 | 通过 | 通过 | 通过 |
| `music_stems/dnr_stems/model_bandit_plus_dnr_sdr_11.47.ckpt` | bandit / bandit | .ckpt | 148891175 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `music_stems/drum_stems/gilliaan_drumsV1.ckpt` | bs_roformer / bs_roformer | .ckpt | 303490678 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/bs_roformer_4stems_ft.ckpt` | bs_roformer / bs_roformer | .ckpt | 527245586 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/HTDemucs4.th` | htdemucs / htdemucs | .th | 84141911 | S | 通过 | 拒绝 `demucs.htdemucs.HTDemucs` | 通过 | 通过 | 通过 |
| `music_stems/four_stem/mel_band_roformer_4stems_large_ver1.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 3764030874 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/mel_band_roformer_4stems_xl_ver1.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 6411087858 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/MelBandRoformer4StemFTLarge.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 3764030874 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/model_bs_roformer_ep_17_sdr_9.6568.ckpt` | bs_roformer / bs_roformer | .ckpt | 527385512 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/model_mel_band_roformer_ep_168_sdr_7.8127.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 250899372 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/model_mel_band_roformer_ep_1_sdr_8.2175.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 234032732 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/model_mel_band_roformer_ep_38_sdr_6.4698.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 81867982 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/model_mel_band_roformer_ep_7_sdr_6.8652.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 81866140 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/model_mel_band_roformer_experimental_ep_15_sdr_6.4908.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 81890712 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/model_mel_band_roformer_experimental_ep_166_sdr_6.7022.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 118636682 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/model_mel_band_roformer_experimental_ep_48_sdr_7.0412.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 118634392 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/model_mel_band_roformer_experimental_ep_53_sdr_5.1235.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 29889628 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `music_stems/four_stem/model_mel_band_roformer_experimental_ep_9_sdr_6.5254.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 177475814 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/model_scnet_ep_36_sdr_10.0891.ckpt` | scnet / scnet | .ckpt | 214063778 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/model_scnet_ep_54_sdr_9.8051.ckpt` | scnet / scnet | .ckpt | 216189106 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/model_scnet_sdr_9.3244.ckpt` | scnet / scnet | .ckpt | 168868194 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/SCNet-large_starrytong_fixed.ckpt` | scnet / scnet | .ckpt | 168852258 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/scnet_checkpoint_musdb18.ckpt` | scnet / scnet | .ckpt | 42434986 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/four_stem/ver2.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 3764030874 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_accordion_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77619808 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_acoustic-guitar_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77624038 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_back-vocal_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77620513 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_banjo_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_bass_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616219 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `music_stems/mega_53_stems/bs_mega_53stem_bassoon_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77618398 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_bells_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_bowed_strings_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77622628 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_brass_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_cello_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_clarinet_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77619103 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_congas_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77617693 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_digital-piano_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77622628 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_dobro_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_double-bass_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77621218 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_drums_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_electric-guitar_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77624038 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_flute_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_french-horn_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77621218 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_glockenspiel_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77621923 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_guitar_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77617693 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_harmonica_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77619808 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_harp_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616219 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_harpsichord_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77621218 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_hh_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77614809 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `music_stems/mega_53_stems/bs_mega_53stem_keys_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616219 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_kick_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616219 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_lead-vocal_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77620513 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_mandolin_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77619103 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_marimba_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77618398 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_oboe_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616219 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_organ_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_percussion_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77620513 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_piano_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_saxophone_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77619808 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_sitar_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_snare_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_strings_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77618398 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_synth_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_tambourine_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77620513 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_timpani_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77618398 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_toms_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616219 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_triangle_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77619103 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_trombone_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77619103 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_trumpet_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77618398 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_tuba_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616219 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_ukulele_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77618398 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_viola_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_violin_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77617693 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_vocal_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_wind-chimes_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77621218 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_wind_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77616219 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/bs_mega_53stem_woodwind_mvsep.ckpt` | bs_roformer / bs_roformer | .ckpt | 77619103 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/mega_53_stems/mvsep_mega_model_bs_roformer_53_stems_v1.ckpt` | bs_roformer / bs_roformer | .ckpt | 1368919887 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/six_stem/BS-Roformer-SW.ckpt` | bs_roformer / bs_roformer | .ckpt | 699412152 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `music_stems/six_stem/HTDemucs4_6stems.th` | htdemucs / htdemucs | .th | 54996327 | S | 通过 | 拒绝 `demucs.htdemucs.HTDemucs` | 通过 | 通过 | 通过 |
| `music_stems/six_stem/logic_bs_roformer.ckpt` | bs_roformer / bs_roformer | .ckpt | 699446752 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb/de_big_reverb_mbr_ep_362.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 455864012 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb/dereverb_bs_roformer_anvuew_sdr_22.5050.ckpt` | bs_roformer / bs_roformer | .ckpt | 204496717 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb/dereverb_mel_band_roformer_anvuew_sdr_19.1729.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913107578 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb/dereverb_mel_band_roformer_less_aggressive_anvuew_sdr_18.8050.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913107578 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb/dereverb_mel_band_roformer_mono_anvuew.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913097978 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb/dereverb_room_anvuew_sdr_13.7432.ckpt` | bs_roformer / bs_roformer | .ckpt | 118128452 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb/dereverb_super_big_mbr_ep_346.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 455864012 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb/deverb_bs_roformer_8_256dim_8depth.ckpt` | bs_roformer / bs_roformer | .ckpt | 170770820 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb/deverb_bs_roformer_8_384dim_10depth.ckpt` | bs_roformer / bs_roformer | .ckpt | 361499604 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb/deverb_mel_band_roformer_8_256dim_6depth.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 438988833 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb/deverb_mel_band_roformer_8_512dim_12depth.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 1708522165 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb/deverb_mel_band_roformer_ep_27_sdr_10.4567.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 489578757 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb/Lead_VocalDereverb.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913031195 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb_deecho/dereverb-echo_mel_band_roformer_sdr_10.0169.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 835997896 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb_deecho/dereverb-echo_mel_band_roformer_sdr_13.4843_v2.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 455862568 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `reverb_echo_control/dereverb_deecho/dereverb_echo_mbr_fused_0.5_v2_0.25_big_0.25_super.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 455776577 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `single_instrument/bass/HTDemucs4_FT_bass.th` | htdemucs / htdemucs | .th | 84141271 | S | 通过 | 拒绝 `demucs.htdemucs.HTDemucs` | 通过 | 通过 | 通过 |
| `single_instrument/bass/model_jazz_scnet_bass_drums.ckpt` | scnet / scnet | .ckpt | 42458509 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `single_instrument/drums_percussion/HTDemucs4_FT_drums.th` | htdemucs / htdemucs | .th | 84141271 | S | 通过 | 拒绝 `demucs.htdemucs.HTDemucs` | 通过 | 通过 | 通过 |
| `single_instrument/drums_percussion/model_jazz_scnet_piano_drums.ckpt` | scnet / scnet | .ckpt | 42458509 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `single_instrument/guitar/becruily_guitar.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 45142183 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `single_instrument/guitar/model_mel_band_roformer_ep_314_sdr_7.9825.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 276726667 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `single_instrument/strings/gilliaan_bowedstrings_bs_v1.ckpt` | bs_roformer / bs_roformer | .ckpt | 303490678 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `spatial/mono_stereo_duality/gilliaan_MonoStereo_Dual_Beta1.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 869726129 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `spatial/mono_stereo_duality/gilliaan_MonoStereo_Dual_Beta2.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 869726129 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `spatial/phantom_center_wide/gilliaan_CenterExtractor_Single_StemV1.ckpt` | bs_roformer / bs_roformer | .ckpt | 204495806 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `spatial/phantom_center_wide/gilliaan_CenterExtractor_Single_StemV2.ckpt` | bs_roformer / bs_roformer | .ckpt | 204435682 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `spatial/phantom_center_wide/gilliaan_scnet_centerwide_dual.ckpt` | scnet / scnet | .ckpt | 214021674 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `special/model_htdemucs_ep_21_sdr_13.6970.ckpt` | htdemucs / htdemucs | .ckpt | 168122809 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `special/model_scnet_ep_102_sdr_12.8941.ckpt` | scnet / scnet | .ckpt | 42422546 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `special/model_scnet_ep_30_sdr_15.1291.ckpt` | scnet / scnet | .ckpt | 42422170 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `vocal/aspiration_breath/aspiration_mel_band_roformer_less_aggr_sdr_18.1201.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 835982664 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/aspiration_breath/aspiration_mel_band_roformer_sdr_18.9845.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 835983746 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/choir_vocal/model_scnet_ep_36_sdr_5.4596.ckpt` | scnet / scnet | .ckpt | 42457314 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/choir_vocal/model_scnet_ep_42_sdr_5.2559.ckpt` | scnet / scnet | .ckpt | 42457314 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/duet_vocal/model_mel_band_roformer_ep_0_sdr_7.9319_fixed.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 630204333 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/speech_vocal/speech_bs_roformer_AliceN_sdr_20.4440.ckpt` | bs_roformer / bs_roformer | .ckpt | 102387933 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/speech_vocal/speech_mel_roformer_AliceN_sdr_16.5716.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 435091173 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/big_beta5e.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 1479749810 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/big_beta6.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 1557078584 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/big_beta6x.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 1708527586 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/big_beta7.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 944675923 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/BS-Roformer-Resurrection.ckpt` | bs_roformer / bs_roformer | .ckpt | 204510749 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/bs_roformer_voc_hyperacev2.ckpt` | bs_roformer / bs_roformer | .ckpt | 288724430 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `vocal/vocal_extraction/bs_roformer_vocals_gabox.ckpt` | bs_roformer / bs_roformer | .ckpt | 639254584 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/HTDemucs4_FT_vocals_official.th` | htdemucs / htdemucs | .th | 84141271 | S | 通过 | 拒绝 `demucs.htdemucs.HTDemucs` | 通过 | 通过 | 通过 |
| `vocal/vocal_extraction/inst_fv7b.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913030778 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/instv7beta2.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/instv7beta3.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/instv7plus.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913031195 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/Kim_MelBandRoformer.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913106900 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/kimmel_unwa_ft.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913100690 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/kimmel_unwa_ft2.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913100690 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/kimmel_unwa_ft3_prev.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913090472 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/last_bs_roformer.ckpt` | bs_roformer / bs_roformer | .ckpt | 204483448 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/mel_band_roformer_vocal_fullness_aname.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913090472 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/mel_band_roformer_vocals_becruily.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913107578 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/mel_band_roformer_vocals_fv1_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/mel_band_roformer_vocals_fv2_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/mel_band_roformer_vocals_fv3_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/mel_band_roformer_vocals_fv4_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/mel_band_roformer_vocals_fv5_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/mel_band_roformer_vocals_fv6_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913031195 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/mel_band_roformer_vocals_fv7b_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913091027 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/mel_band_roformer_vocals_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/mel_band_roformer_vocals_v2_gabox.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913031195 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/melband_roformer_big_beta1.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 1479745022 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/melband_roformer_big_beta2.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 1479745022 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/melband_roformer_big_beta3.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 1479738496 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/melband_roformer_big_beta4.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 1574477088 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/model_bs_roformer_ep_317_sdr_12.9755.ckpt` | bs_roformer / bs_roformer | .ckpt | 639331213 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/model_bs_roformer_ep_368_sdr_12.9628.ckpt` | bs_roformer / bs_roformer | .ckpt | 639317465 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/model_bsrofomer_essid_vocals.ckpt` | bs_roformer / bs_roformer | .ckpt | 639330302 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/model_mel_band_roformer_ep_3005_sdr_11.4360.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 1007816988 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/model_vocals.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 725806842 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/model_vocals_mel_band_roformer_sdr_8.42.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 134917909 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/voc_fv7.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 489571079 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/vocfv7beta2.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913030778 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_extraction/vocfv7beta3.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913030778 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_gender_chorus/bs_roformer_male_female_by_aufr33_sdr_7.2889.ckpt` | bs_roformer / bs_roformer | .ckpt | 527119779 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_gender_chorus/model_chorus_bs_roformer_ep_146_sdr_23.8613.ckpt` | bs_roformer / bs_roformer | .ckpt | 527121477 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_gender_chorus/model_chorus_bs_roformer_ep_267_sdr_24.1275.ckpt` | bs_roformer / bs_roformer | .ckpt | 527121477 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/becruily_deux.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 435006815 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/BS-Roformer-Resurrection-Inst.ckpt` | bs_roformer / bs_roformer | .ckpt | 204483033 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/bs_roformer_instrumental_resurrection_gabox.ckpt` | bs_roformer / bs_roformer | .ckpt | 204483033 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/duality_v1.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913043907 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/essid_mel_vocal_v1.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913106900 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/essid_mel_vocal_v2.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913106900 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/inst_v1_plus_test.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913090472 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/inst_v1e.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913102724 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/inst_v1e_plus.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913090472 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/INSTV10.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913026650 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/melband_roformer_inst_v1.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 913100690 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/melband_roformer_inst_v2.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 1574477088 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/melband_roformer_instvoc_duality_v1.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 1719116358 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/melband_roformer_instvox_duality_v2.ckpt` | mel_band_roformer / mel_band_roformer | .ckpt | 1719116358 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |
| `vocal/vocal_instrumental_dual/metal_roformer_inst_mesk_preview.ckpt` | unknown / mel_band_roformer | .ckpt | 944683368 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `vocal/vocal_instrumental_dual/model_vocals_htdemucs_sdr_8.78.ckpt` | htdemucs / htdemucs | .ckpt | 168124336 | S | 通过 | 通过 | 通过 | 通过 | 通过 |
| `vocal/vocal_instrumental_dual/neo_inst_beta.ckpt` | bs_roformer / bs_roformer | .ckpt | 204483448 | S | 未测（S） | 未测（S） | 未测（S） | 未测（S） | 未测（S） |


### 公共 core 的完整逐文件结果

| 文件 | P | B | A |
| --- | --- | --- | --- |
| cleanup/audio_restoration/Apollo_LQ_MP3_restoration.ckpt | 通过 | 拒绝 `omegaconf.dictconfig.DictConfig` | 通过 |
| cleanup/audio_restoration/apollo_model.ckpt | 通过 | 拒绝 `torch.torch_version.TorchVersion` | 通过 |
| cleanup/audio_restoration/apollo_model_v2.ckpt | 通过 | 拒绝 `torch.torch_version.TorchVersion` | 通过 |
| cleanup/audio_restoration/model_apollo_vocals_ep_54.ckpt | 通过 | 拒绝 `torch.torch_version.TorchVersion` | 通过 |
| experimental_general/apollo_model_uni.ckpt | 通过 | 拒绝 `torch.torch_version.TorchVersion` | 通过 |
| experimental_general/checkpoint-cmn_state_dict.ckpt | 通过 | 通过 | 通过 |
| experimental_general/checkpoint-deu_state_dict.ckpt | 通过 | 通过 | 通过 |
| instrumental/bs_roformer_inst_hyperacev2.ckpt | 通过 | 通过 | 通过 |
| legacy_models/0d19c1c6-0f06f20e.th | 通过 | 拒绝 `demucs.demucs.Demucs` | 通过 |
| legacy_models/1ef250f1-592467ce.th | 通过 | 拒绝 `demucs.demucs.Demucs` | 通过 |
| legacy_models/75fc33f5-1941ce65.th | 通过 | 拒绝 `demucs.hdemucs.HDemucs` | 通过 |
| legacy_models/7d865c68-3d5dd56b.th | 通过 | 拒绝 `demucs.hdemucs.HDemucs` | 通过 |
| legacy_models/7ecf8ec1-70f50cc9.th | 通过 | 拒绝 `demucs.demucs.Demucs` | 通过 |
| legacy_models/902315c2-b39ce9c9.th | 通过 | 拒绝 `demucs.hdemucs.HDemucs` | 通过 |
| legacy_models/9a6b4851-03af0aa6.th | 通过 | 拒绝 `demucs.demucs.Demucs` | 通过 |
| legacy_models/cfa93e08-61801ae1.th | 通过 | 拒绝 `demucs.hdemucs.HDemucs` | 通过 |
| legacy_models/demucs-e07c671f.th | 通过 | 通过 | 通过 |
| legacy_models/demucs.th | 失败：ModuleNotFoundError: No module named 'demucs.model' | 拒绝 `demucs.model.Demucs` | 通过 |
| legacy_models/demucs48_hq-28a1282c.th | 通过 | 通过 | 通过 |
| legacy_models/demucs_extra-3646af93.th | 通过 | 通过 | 通过 |
| legacy_models/demucs_extra.th | 失败：ModuleNotFoundError: No module named 'demucs.model' | 拒绝 `demucs.model.Demucs` | 通过 |
| legacy_models/demucs_unittest-09ebc15f.th | 通过 | 通过 | 通过 |
| legacy_models/e51eebcc-c1b80bdd.th | 通过 | 拒绝 `demucs.hdemucs.HDemucs` | 通过 |
| legacy_models/ebf34a2db.th | 通过 | 拒绝 `demucs.hdemucs.HDemucs` | 通过 |
| legacy_models/fa0cb7f9-100d8bf4.th | 通过 | 拒绝 `demucs.hdemucs.HDemucs` | 通过 |
| legacy_models/HTDemucs4_FT_other.th | 通过 | 拒绝 `demucs.htdemucs.HTDemucs` | 通过 |
| legacy_models/light.th | 失败：ModuleNotFoundError: No module named 'demucs.model' | 拒绝 `demucs.model.Demucs` | 通过 |
| legacy_models/tasnet-beb46fac.th | 通过 | 通过 | 通过 |
| legacy_models/tasnet.th | 失败：ModuleNotFoundError: No module named 'demucs.tasnet' | 拒绝 `demucs.tasnet.ConvTasNet` | 通过 |
| legacy_vr/vr_backing_vocal/UVR-BVE-4B_SN-44100-1.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_deecho/UVR-De-Echo-Aggressive.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_deecho/UVR-De-Echo-Normal.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_deecho_dereverb/UVR-DeEcho-DeReverb.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_denoise/UVR-DeNoise-Lite.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_denoise/UVR-DeNoise.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_dereverb/UVR-DeReverb-aufr33-jarredou_4band_v4_ms_fullband.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_harmonic_noise/Harmonic_Noise_Separation_yxlllc.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_hp2/7_HP2-UVR.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_hp2/8_HP2-UVR.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_hp2/9_HP2-UVR.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_instrumental_extraction/1_HP-UVR.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_instrumental_extraction/2_HP-UVR.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_karaoke/5_HP-Karaoke-UVR.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_karaoke/6_HP-Karaoke-UVR.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_mgm/MGM_HIGHEND_v4.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_mgm/MGM_LOWEND_A_v4.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_mgm/MGM_LOWEND_B_v4.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_mgm/MGM_MAIN_v4.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_sp/10_SP-UVR-2B-32000-1.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_sp/11_SP-UVR-2B-32000-2.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_sp/12_SP-UVR-3B-44100.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_sp/13_SP-UVR-4B-44100-1.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_sp/14_SP-UVR-4B-44100-2.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_sp/15_SP-UVR-MID-44100-1.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_sp/16_SP-UVR-MID-44100-2.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_vocal_extraction/3_HP-Vocal-UVR.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_vocal_extraction/4_HP-Vocal-UVR.pth | 通过 | 通过 | 通过 |
| legacy_vr/vr_wind_instrumental/17_HP-Wind_Inst-UVR.pth | 通过 | 通过 | 通过 |
| music_stems/dnr_stems/model_bandit_plus_dnr_sdr_11.47.ckpt | 通过 | 通过 | 通过 |
| music_stems/four_stem/HTDemucs4.th | 通过 | 拒绝 `demucs.htdemucs.HTDemucs` | 通过 |
| music_stems/four_stem/model_mel_band_roformer_experimental_ep_53_sdr_5.1235.ckpt | 通过 | 通过 | 通过 |
| music_stems/mega_53_stems/bs_mega_53stem_bass_mvsep.ckpt | 通过 | 通过 | 通过 |
| music_stems/mega_53_stems/bs_mega_53stem_hh_mvsep.ckpt | 通过 | 通过 | 通过 |
| music_stems/six_stem/HTDemucs4_6stems.th | 通过 | 拒绝 `demucs.htdemucs.HTDemucs` | 通过 |
| single_instrument/bass/HTDemucs4_FT_bass.th | 通过 | 拒绝 `demucs.htdemucs.HTDemucs` | 通过 |
| single_instrument/drums_percussion/HTDemucs4_FT_drums.th | 通过 | 拒绝 `demucs.htdemucs.HTDemucs` | 通过 |
| single_instrument/guitar/becruily_guitar.ckpt | 通过 | 通过 | 通过 |
| special/model_htdemucs_ep_21_sdr_13.6970.ckpt | 通过 | 通过 | 通过 |
| special/model_scnet_ep_102_sdr_12.8941.ckpt | 通过 | 通过 | 通过 |
| special/model_scnet_ep_30_sdr_15.1291.ckpt | 通过 | 通过 | 通过 |
| vocal/vocal_extraction/bs_roformer_voc_hyperacev2.ckpt | 通过 | 通过 | 通过 |
| vocal/vocal_extraction/HTDemucs4_FT_vocals_official.th | 通过 | 拒绝 `demucs.htdemucs.HTDemucs` | 通过 |
| vocal/vocal_instrumental_dual/metal_roformer_inst_mesk_preview.ckpt | 通过 | 通过 | 通过 |
| vocal/vocal_instrumental_dual/model_vocals_htdemucs_sdr_8.78.ckpt | 通过 | 通过 | 通过 |


## 附录二：全部 135 个已下载文件（含配置与辅助权重）

权重的独立入口结果见附录一；辅助权重随引用模型的实际加载覆盖；配置随该模型的完整构造覆盖。这里的“通过”包含原始下载文件的大小及 SHA-256 校验，不表示 YAML 本身执行 torch.load。

| 文件 | 格式 | 字节数 | SHA-256 | 入口 / 验证 |
| --- | --- | --- | --- | --- |
| `cleanup/audio_restoration/Apollo_LQ_MP3_restoration.ckpt` | .ckpt / PyTorch ZIP | 66541845 | `99d9af7f1ff20e63c393035513a655392818d66b4d7fc23d658175c1f15e8d76` | S：P/B/A 见附录一 |
| `cleanup/audio_restoration/Apollo_LQ_MP3_restoration.yaml` | .yaml / YAML | 493 | `80bf789f8aea563845c5b775c5b0783b1136f039be5f0d8642f6dd910737d3f3` | 配置：P/A 构造通过；Apollo_LQ_MP3_restoration.ckpt |
| `cleanup/audio_restoration/Apollo_LQ_MP3_restoration.pymss_state_dict.pt` | .pt / PyTorch ZIP | 66528927 | `a6f3c0eaa983e319f9285668802115d67b7a1cbae6f8b522a82d322e006d537f` | 辅助权重：P/B/A 随模型加载通过；Apollo_LQ_MP3_restoration.ckpt |
| `cleanup/audio_restoration/Apollo_LQ_MP3_restoration.pymss_state_dict.json` | .json / JSON | 765 | `41f93abcc6cfa94b6a5523f08b38855af621e87589311c350b053fdecd749c16` | 配置：P/A 构造通过；Apollo_LQ_MP3_restoration.ckpt |
| `cleanup/audio_restoration/apollo_model.ckpt` | .ckpt / PyTorch ZIP | 66532080 | `61b93332da9cde13925b2726b0b31167b05bc20030271b19a583ccf76d69354b` | S：P/B/A 见附录一 |
| `cleanup/audio_restoration/apollo_model.yaml` | .yaml / YAML | 794 | `864cc59f18b21e436bda0a4c20ef58a8db63a4163c6e6d1d5b02de681a5b930c` | 配置：P/A 构造通过；apollo_model.ckpt |
| `cleanup/audio_restoration/apollo_model_v2.ckpt` | .ckpt / PyTorch ZIP | 38159792 | `d9255c2f43b467840260dc4c0f99f26bcdb0a7c3523d7b5165d13322ca955b41` | S：P/B/A 见附录一 |
| `cleanup/audio_restoration/apollo_model_v2.yaml` | .yaml / YAML | 794 | `9203ef6628d2aae63a1347bf4a4fbf37562032d099733ed9bf6f1a8658dd333e` | 配置：P/A 构造通过；apollo_model_v2.ckpt |
| `cleanup/audio_restoration/model_apollo_vocals_ep_54.ckpt` | .ckpt / PyTorch ZIP | 194278526 | `59e1311f93e1f0fde6d5d11fa69d97e41cdee39be38f0cf4ccb80cfce34b2a2b` | S：P/B/A 见附录一 |
| `cleanup/audio_restoration/model_apollo_vocals_ep_54.yaml` | .yaml / YAML | 494 | `caa5981df1fd476fbdfb6175207789bb1e2e68dcf628814feee4c74c9a722969` | 配置：P/A 构造通过；model_apollo_vocals_ep_54.ckpt |
| `experimental_general/apollo_model_uni.ckpt` | .ckpt / PyTorch ZIP | 146867952 | `11433256eca90143d32f1108d156ac756fd0201fbc69e5f736def4062fb52186` | S：P/B/A 见附录一 |
| `experimental_general/apollo_model_uni.yaml` | .yaml / YAML | 494 | `b8907db2acddef203f3e3c17fd71c2025a32732c7693988e74a7781515a699dd` | 配置：P/A 构造通过；apollo_model_uni.ckpt |
| `experimental_general/checkpoint-cmn_state_dict.ckpt` | .ckpt / PyTorch ZIP | 149097604 | `f4099d1e87130ec930e99fd56089062a6192a4141a5a2305d2e92ededd0688c1` | S：P/B/A 见附录一 |
| `experimental_general/checkpoint-cmn_state_dict.yaml` | .yaml / YAML | 1955 | `635a58ac72823078091ae6e2c0a00b2e6a01896b40a722b260aff57edb88b29e` | 配置：P/A 构造通过；checkpoint-cmn_state_dict.ckpt |
| `experimental_general/checkpoint-deu_state_dict.ckpt` | .ckpt / PyTorch ZIP | 149097604 | `67cb1e2c8d8b34c0072237ce5f326d5f64ca3eb8fb2d5f8d90680b39903d8b8d` | S：P/B/A 见附录一 |
| `experimental_general/checkpoint-deu_state_dict.yaml` | .yaml / YAML | 1955 | `635a58ac72823078091ae6e2c0a00b2e6a01896b40a722b260aff57edb88b29e` | 配置：P/A 构造通过；checkpoint-deu_state_dict.ckpt |
| `instrumental/bs_roformer_inst_hyperacev2.ckpt` | .ckpt / PyTorch ZIP | 288725646 | `4d61178ef966d2b4e9ad456ffbbc6fd5b2828df07a7af32931142c1a5ff1fe6f` | S：P/B/A 见附录一 |
| `instrumental/bs_roformer_inst_hyperacev2.yaml` | .yaml / YAML | 1632 | `75979fedf4c0eaecd16b80f89746e7587851af00f91989c96c0b6b04cdb2eedd` | 配置：P/A 构造通过；bs_roformer_inst_hyperacev2.ckpt |
| `legacy_models/0d19c1c6-0f06f20e.th` | .th / PyTorch ZIP | 178048329 | `0f06f20ed6ddc8058fa72ccc4845f3a88916eff7d007b623924193de217bbcf4` | L：P/B/A 见附录一 |
| `legacy_models/1ef250f1-592467ce.th` | .th / PyTorch ZIP | 267602121 | `592467cef0b0d878bc66fe38c8456353ff435334331baab08e1dc82beeefd596` | L：P/B/A 见附录一 |
| `legacy_models/75fc33f5-1941ce65.th` | .th / PyTorch ZIP | 167407275 | `1941ce654b11df4132b9f4eae408556b4c83fad6fe26b4bc0dbcb36b975befb3` | L：P/B/A 见附录一 |
| `legacy_models/7d865c68-3d5dd56b.th` | .th / PyTorch ZIP | 167918783 | `3d5dd56b5bc986f136dff98655ded22b2b033f465ccec7a28640a6b15fd71ed6` | L：P/B/A 见附录一 |
| `legacy_models/7ecf8ec1-70f50cc9.th` | .th / PyTorch ZIP | 178048329 | `70f50cc947d08f32e6dd8e2b687d398fa5ef9e51d1bd7600e32205d1f44be6b9` | L：P/B/A 见附录一 |
| `legacy_models/902315c2-b39ce9c9.th` | .th / PyTorch ZIP | 167405611 | `b39ce9c97b5603fbaee99ec59fe1d2db570c77a37356c9c85542d881517c3302` | L：P/B/A 见附录一 |
| `legacy_models/9a6b4851-03af0aa6.th` | .th / PyTorch ZIP | 267602121 | `03af0aa64af2c4f0795659c265fdead238fab31c064a8a4b5b051c1b22c8ad48` | L：P/B/A 见附录一 |
| `legacy_models/cfa93e08-61801ae1.th` | .th / PyTorch ZIP | 167399275 | `61801ae1567d606c97a9c3469e943ae306d0a873eeb60d623ae7cfc7042b3f68` | L：P/B/A 见附录一 |
| `legacy_models/demucs-e07c671f.th` | .th / PyTorch ZIP | 1062738817 | `e07c671f8da9f16450730df0e4815e97c07555f3dc0a06d236201c268b372e33` | L：P/B/A 见附录一 |
| `legacy_models/demucs-e07c671f.yaml` | .yaml / YAML | 33 | `40dd1254be3d410a0ab18522c40f535b0a9fcb5691a7224449fae35b83f5b382` | 配置：P/A 构造通过；demucs-e07c671f.th |
| `legacy_models/demucs.th` | .th / PyTorch pickle-stream / protocol 2 | 2594202563 | `f6c4148ba0dc92242d82d7b3f2af55c77bd7cb4ff1a0a3028a523986f36a3cfd` | L：P/B/A 见附录一 |
| `legacy_models/demucs.yaml` | .yaml / YAML | 33 | `40dd1254be3d410a0ab18522c40f535b0a9fcb5691a7224449fae35b83f5b382` | 配置：P/A 构造通过；demucs.th |
| `legacy_models/demucs48_hq-28a1282c.th` | .th / PyTorch ZIP | 597870849 | `28a1282c89ced9b343d284f61ed32cc3d03ce3e9d356076539924189d94c4eb5` | L：P/B/A 见附录一 |
| `legacy_models/demucs_extra-3646af93.th` | .th / PyTorch ZIP | 1062738817 | `3646af93cb495138aefd44801dc792cbfdd6e31ebced741c5707ce4461fbc4c6` | L：P/B/A 见附录一 |
| `legacy_models/demucs_extra-3646af93.yaml` | .yaml / YAML | 33 | `40dd1254be3d410a0ab18522c40f535b0a9fcb5691a7224449fae35b83f5b382` | 配置：P/A 构造通过；demucs_extra-3646af93.th |
| `legacy_models/demucs_extra.th` | .th / PyTorch pickle-stream / protocol 2 | 2594202563 | `3331bcc5d09ba1d791c3cf851970242b0bb229ce81dbada557b6d39e8c6a6a87` | L：P/B/A 见附录一 |
| `legacy_models/demucs_extra.yaml` | .yaml / YAML | 33 | `40dd1254be3d410a0ab18522c40f535b0a9fcb5691a7224449fae35b83f5b382` | 配置：P/A 构造通过；demucs_extra.th |
| `legacy_models/demucs_unittest-09ebc15f.th` | .th / PyTorch ZIP | 4194049 | `09ebc15ff947a7a8ed10ed6d8a1210f8c33189ea3bb3d0202310cb8d12968157` | L：P/B/A 见附录一 |
| `legacy_models/demucs_unittest-09ebc15f.yaml` | .yaml / YAML | 33 | `40dd1254be3d410a0ab18522c40f535b0a9fcb5691a7224449fae35b83f5b382` | 配置：P/A 构造通过；demucs_unittest-09ebc15f.th |
| `legacy_models/e51eebcc-c1b80bdd.th` | .th / PyTorch ZIP | 167399275 | `c1b80bdd6de58274abf359e66822a76f49ce2b9f086fc5dc917ac14598e6bebf` | L：P/B/A 见附录一 |
| `legacy_models/ebf34a2db.th` | .th / PyTorch ZIP | 167390507 | `dbdd521017d706829716055df8a86e7ee5d05a590508488c82ffb551c6edb918` | L：P/B/A 见附录一 |
| `legacy_models/fa0cb7f9-100d8bf4.th` | .th / PyTorch ZIP | 167405675 | `100d8bf4dc5e228edfd9bb7a2ec44ad9f44d8f0a845964d38ee8c11ea8ca1399` | L：P/B/A 见附录一 |
| `legacy_models/HTDemucs4_FT_other.th` | .th / PyTorch ZIP | 84141271 | `ef3bcb9c8b40d14ae5d51b6db2587339cc12c6b77c0be151ce6d69002e087bf2` | S：P/B/A 见附录一 |
| `legacy_models/HTDemucs4_FT_other.yaml` | .yaml / YAML | 1826 | `340cd3f1f00f75f521a38235f7689d95a9e820738439561ca79818e54bc8863a` | 配置：P/A 构造通过；HTDemucs4_FT_other.th |
| `legacy_models/light.th` | .th / PyTorch pickle-stream / protocol 2 | 1062727712 | `79d1ee3c1541c729c552327756954340a1a46a11ce0009dea77dc583e4b6269c` | L：P/B/A 见附录一 |
| `legacy_models/tasnet-beb46fac.th` | .th / PyTorch ZIP | 44035981 | `beb46fac044130652e64e0316447478762d76e03596cabf1cf483f4ac7cfbb0a` | L：P/B/A 见附录一 |
| `legacy_models/tasnet.th` | .th / PyTorch pickle-stream / protocol 2 | 43973949 | `be56693f6a5c4854b124f95bb9dd043f3167614898493738ab52e25648bec8a2` | L：P/B/A 见附录一 |
| `legacy_vr/vr_backing_vocal/UVR-BVE-4B_SN-44100-1.pth` | .pth / PyTorch ZIP | 223650277 | `56165bdfa0dd5df7930ff76652200dc287e1bfef622bba5c812c736dc22067fe` | V：P/B/A 见附录一 |
| `legacy_vr/vr_backing_vocal/UVR-BVE-4B_SN-44100-1.yaml` | .yaml / YAML | 1229 | `f244a586fcd8ecebbea41de46129cc03a8ec4d081baafbf27c7334bcf025b379` | 配置：P/A 构造通过；UVR-BVE-4B_SN-44100-1.pth |
| `legacy_vr/vr_deecho/UVR-De-Echo-Aggressive.pth` | .pth / PyTorch ZIP | 127139365 | `1bd1d79d9c5d1b17d20f96f8a9f8aff1b55a83014f70712446bf420c0188e0a0` | V：P/B/A 见附录一 |
| `legacy_vr/vr_deecho/UVR-De-Echo-Aggressive.yaml` | .yaml / YAML | 1178 | `07e57251e2430c368555683e051cf99d6d0983ffbdced743d36eb2b6ba856d61` | 配置：P/A 构造通过；UVR-De-Echo-Aggressive.pth |
| `legacy_vr/vr_deecho/UVR-De-Echo-Normal.pth` | .pth / PyTorch ZIP | 127139365 | `b849dd575643b075c257fb7a96c2ef5a79d7a5e7df74a2b319ad47118f1ee769` | V：P/B/A 见附录一 |
| `legacy_vr/vr_deecho/UVR-De-Echo-Normal.yaml` | .yaml / YAML | 1178 | `07e57251e2430c368555683e051cf99d6d0983ffbdced743d36eb2b6ba856d61` | 配置：P/A 构造通过；UVR-De-Echo-Normal.pth |
| `legacy_vr/vr_deecho_dereverb/UVR-DeEcho-DeReverb.pth` | .pth / PyTorch ZIP | 223650277 | `e644028ec82865dc0fe082bc6fea85a43f7c71cfe375caee2da2d154aa661ee7` | V：P/B/A 见附录一 |
| `legacy_vr/vr_deecho_dereverb/UVR-DeEcho-DeReverb.yaml` | .yaml / YAML | 1185 | `cee1aed65596dd00eecbad9577e2ee69f07eb670f295b4566d9894d44ce11949` | 配置：P/A 构造通过；UVR-DeEcho-DeReverb.pth |
| `legacy_vr/vr_denoise/UVR-DeNoise-Lite.pth` | .pth / PyTorch ZIP | 17922277 | `0023492fe98c406817b5253965de19ede65d1c147db015a3a428f07602e99571` | V：P/B/A 见附录一 |
| `legacy_vr/vr_denoise/UVR-DeNoise-Lite.yaml` | .yaml / YAML | 693 | `554c5ee8d72c8a05836d452c8495fc51836282feb8a480d5cb11d328562cc071` | 配置：P/A 构造通过；UVR-DeNoise-Lite.pth |
| `legacy_vr/vr_denoise/UVR-DeNoise.pth` | .pth / PyTorch ZIP | 127139365 | `5addf43ece5bddd18da9f575a02d7ffdb32342414e6ad7ac8d1dd7a04138a628` | V：P/B/A 见附录一 |
| `legacy_vr/vr_denoise/UVR-DeNoise.yaml` | .yaml / YAML | 1180 | `55d88e731497eecca37ecb3852058b51cf1a0ba0d5eeae8e09471e5da42c2e92` | 配置：P/A 构造通过；UVR-DeNoise.pth |
| `legacy_vr/vr_dereverb/UVR-DeReverb-aufr33-jarredou_4band_v4_ms_fullband.pth` | .pth / PyTorch ZIP | 58928133 | `fff726b0adf09f2eadc2151645557db81e1a01fe15d91f9bbbfa9b50a007f1fd` | V：P/B/A 见附录一 |
| `legacy_vr/vr_dereverb/UVR-DeReverb-aufr33-jarredou_4band_v4_ms_fullband.yaml` | .yaml / YAML | 1536 | `c702f8f7230bbd62b9b431c1ef8344eb3f6e63962b049b976d016abba856ef8a` | 配置：P/A 构造通过；UVR-DeReverb-aufr33-jarredou_4band_v4_ms_fullband.pth |
| `legacy_vr/vr_harmonic_noise/Harmonic_Noise_Separation_yxlllc.pth` | .pth / PyTorch ZIP | 59320122 | `d4dd9f8259692f9ceb5b05d86fd53553ef582a1c65184f4cfff2e00cdfe33dd2` | V：P/B/A 见附录一 |
| `legacy_vr/vr_harmonic_noise/Harmonic_Noise_Separation_yxlllc.yaml` | .yaml / YAML | 759 | `2294424b89599d2a31d7314cfc450999448005e3089bf600e95f018e424bd0cd` | 配置：P/A 构造通过；Harmonic_Noise_Separation_yxlllc.pth |
| `legacy_vr/vr_hp2/7_HP2-UVR.pth` | .pth / PyTorch ZIP | 550120123 | `545ee733b704a263bf6f75328c5ed14f0fb439dcda7a6e8f53c8cecb92877afe` | V：P/B/A 见附录一 |
| `legacy_vr/vr_hp2/7_HP2-UVR.yaml` | .yaml / YAML | 1024 | `c8958ab538cee5158945e79b9d7c890eaa27641b9a13e9678a23ddd77f9172e2` | 配置：P/A 构造通过；7_HP2-UVR.pth |
| `legacy_vr/vr_hp2/8_HP2-UVR.pth` | .pth / PyTorch ZIP | 550131079 | `e072299a87cf3fcdd36da6adc6d2837bed0c07a208775a7678c3d5deeea58f79` | V：P/B/A 见附录一 |
| `legacy_vr/vr_hp2/8_HP2-UVR.yaml` | .yaml / YAML | 1198 | `d563b6982bfdf43706e7b7f95d96306fb4efda71fe99fee579179d5fa2a1b005` | 配置：P/A 构造通过；8_HP2-UVR.pth |
| `legacy_vr/vr_hp2/9_HP2-UVR.pth` | .pth / PyTorch ZIP | 550131079 | `a99d032ed8c9d59077a8a41f0ceccb279d59ec10c87102167a283151d25ad9a2` | V：P/B/A 见附录一 |
| `legacy_vr/vr_hp2/9_HP2-UVR.yaml` | .yaml / YAML | 1198 | `d563b6982bfdf43706e7b7f95d96306fb4efda71fe99fee579179d5fa2a1b005` | 配置：P/A 构造通过；9_HP2-UVR.pth |
| `legacy_vr/vr_instrumental_extraction/1_HP-UVR.pth` | .pth / PyTorch ZIP | 126792647 | `d9c654305888fe09668078ade76962b32d3782848f158192da7403a650e935a6` | V：P/B/A 见附录一 |
| `legacy_vr/vr_instrumental_extraction/1_HP-UVR.yaml` | .yaml / YAML | 1198 | `d563b6982bfdf43706e7b7f95d96306fb4efda71fe99fee579179d5fa2a1b005` | 配置：P/A 构造通过；1_HP-UVR.pth |
| `legacy_vr/vr_instrumental_extraction/2_HP-UVR.pth` | .pth / PyTorch ZIP | 126782699 | `26d6400d2d2e90811ba2381828c8c3519196097375af524c3d0edd969acf5356` | V：P/B/A 见附录一 |
| `legacy_vr/vr_instrumental_extraction/2_HP-UVR.yaml` | .yaml / YAML | 1188 | `742476644e8f98c4f4831004f6411d040cc2f224900624f2bdf8c118acd0cfc2` | 配置：P/A 构造通过；2_HP-UVR.pth |
| `legacy_vr/vr_karaoke/5_HP-Karaoke-UVR.pth` | .pth / PyTorch ZIP | 126782699 | `fe00891defbb61f4261500af22f7624f1a3df8dc75fa3998d1aece02e6be4537` | V：P/B/A 见附录一 |
| `legacy_vr/vr_karaoke/5_HP-Karaoke-UVR.yaml` | .yaml / YAML | 1220 | `2875da6dac23956774be3ad433c35391637e5227b9c85060a4f2a791b35cb05e` | 配置：P/A 构造通过；5_HP-Karaoke-UVR.pth |
| `legacy_vr/vr_karaoke/6_HP-Karaoke-UVR.pth` | .pth / PyTorch ZIP | 126782699 | `4ce7eaaa9e56f09366b788aebf6d3a72aec8145692c56f1e090e4e7e2d7ce65f` | V：P/B/A 见附录一 |
| `legacy_vr/vr_karaoke/6_HP-Karaoke-UVR.yaml` | .yaml / YAML | 1024 | `c8958ab538cee5158945e79b9d7c890eaa27641b9a13e9678a23ddd77f9172e2` | 配置：P/A 构造通过；6_HP-Karaoke-UVR.pth |
| `legacy_vr/vr_mgm/MGM_HIGHEND_v4.pth` | .pth / PyTorch pickle-stream / protocol 2 | 31861529 | `67bf5241072ae938ae0e6bec44d2d8307d9db81a5299382a5cfe12188131f9ce` | V：P/B/A 见附录一 |
| `legacy_vr/vr_mgm/MGM_HIGHEND_v4.yaml` | .yaml / YAML | 701 | `0604d85c14332572bdef399d0460f6f88357cc566cd298af6a514a44ae975ee9` | 配置：P/A 构造通过；MGM_HIGHEND_v4.pth |
| `legacy_vr/vr_mgm/MGM_LOWEND_A_v4.pth` | .pth / PyTorch ZIP | 31938951 | `c5def7a35afecde33a77db214b3e9eeff0e47e8329ff5522d33332bc02b4b0e3` | V：P/B/A 见附录一 |
| `legacy_vr/vr_mgm/MGM_LOWEND_A_v4.yaml` | .yaml / YAML | 702 | `1cfa760e872e7bf3bcdec53edecd22d5f8a777e79a7a103ff9c64fe77b5a3d02` | 配置：P/A 构造通过；MGM_LOWEND_A_v4.pth |
| `legacy_vr/vr_mgm/MGM_LOWEND_B_v4.pth` | .pth / PyTorch ZIP | 31938951 | `93d6a08abf6357e5f37d4eb6892267520f5bb9e90f45486b08a0857d5fcb2ec8` | V：P/B/A 见附录一 |
| `legacy_vr/vr_mgm/MGM_LOWEND_B_v4.yaml` | .yaml / YAML | 700 | `321600d6f7ec3de88b505085de37ee0ca4acfd5c1d8ce9ced1c9b5dc49bf928a` | 配置：P/A 构造通过；MGM_LOWEND_B_v4.pth |
| `legacy_vr/vr_mgm/MGM_MAIN_v4.pth` | .pth / PyTorch ZIP | 31938951 | `0e6f0c0592333a3b215f61ac1e01f6c24c059f903f0789cf634e92daffae1dce` | V：P/B/A 见附录一 |
| `legacy_vr/vr_mgm/MGM_MAIN_v4.yaml` | .yaml / YAML | 700 | `797c6f008e58ab62e81bff6b2d36be73bf33878379a3ffbb9d206880351a5474` | 配置：P/A 构造通过；MGM_MAIN_v4.pth |
| `legacy_vr/vr_sp/10_SP-UVR-2B-32000-1.pth` | .pth / PyTorch ZIP | 31938951 | `a178d8a8bc2c992bc5e5a045ef5ab8706d55c375d1bfe34700c1946d6c2d28b6` | V：P/B/A 见附录一 |
| `legacy_vr/vr_sp/10_SP-UVR-2B-32000-1.yaml` | .yaml / YAML | 855 | `b55ed0e46430f7904c5bed1a711bac4dcd0181abd4edbea3ffe7d8a156968a92` | 配置：P/A 构造通过；10_SP-UVR-2B-32000-1.pth |
| `legacy_vr/vr_sp/11_SP-UVR-2B-32000-2.pth` | .pth / PyTorch ZIP | 31938951 | `9e80e69ecd2244496710fa77e7d2c785bad93e2a87a7def65c38272cc9fd1613` | V：P/B/A 见附录一 |
| `legacy_vr/vr_sp/11_SP-UVR-2B-32000-2.yaml` | .yaml / YAML | 855 | `b55ed0e46430f7904c5bed1a711bac4dcd0181abd4edbea3ffe7d8a156968a92` | 配置：P/A 构造通过；11_SP-UVR-2B-32000-2.pth |
| `legacy_vr/vr_sp/12_SP-UVR-3B-44100.pth` | .pth / PyTorch ZIP | 31938951 | `5b826e6a44dbe007bde36c720bb2afeed008348cef1b61e35898fee5282d3918` | V：P/B/A 见附录一 |
| `legacy_vr/vr_sp/12_SP-UVR-3B-44100.yaml` | .yaml / YAML | 1028 | `9bbb18a008b2126d5601f8959cf9b53d9c5ce1bea9ab78a3382566a240934e77` | 配置：P/A 构造通过；12_SP-UVR-3B-44100.pth |
| `legacy_vr/vr_sp/13_SP-UVR-4B-44100-1.pth` | .pth / PyTorch ZIP | 31938951 | `afb84b3d1da4a7e24033e5a0e85dbde2ac5f5e4b1e839788748735ac3bcc5046` | V：P/B/A 见附录一 |
| `legacy_vr/vr_sp/13_SP-UVR-4B-44100-1.yaml` | .yaml / YAML | 1198 | `d563b6982bfdf43706e7b7f95d96306fb4efda71fe99fee579179d5fa2a1b005` | 配置：P/A 构造通过；13_SP-UVR-4B-44100-1.pth |
| `legacy_vr/vr_sp/14_SP-UVR-4B-44100-2.pth` | .pth / PyTorch ZIP | 31938951 | `78404d85d6e4e11a3d2362f6577fc398f77406b7881fbac402e0c6191d6efca1` | V：P/B/A 见附录一 |
| `legacy_vr/vr_sp/14_SP-UVR-4B-44100-2.yaml` | .yaml / YAML | 1198 | `d563b6982bfdf43706e7b7f95d96306fb4efda71fe99fee579179d5fa2a1b005` | 配置：P/A 构造通过；14_SP-UVR-4B-44100-2.pth |
| `legacy_vr/vr_sp/15_SP-UVR-MID-44100-1.pth` | .pth / PyTorch ZIP | 31938951 | `bd03d4061ce34569e8df9e0a13a235af7ff0d3c0c3def491db4439f9ff344dd0` | V：P/B/A 见附录一 |
| `legacy_vr/vr_sp/15_SP-UVR-MID-44100-1.yaml` | .yaml / YAML | 1027 | `33e81effcb97411d77251c66857d0dc24425af7cac3cfccb70ede051bcf90cd1` | 配置：P/A 构造通过；15_SP-UVR-MID-44100-1.pth |
| `legacy_vr/vr_sp/16_SP-UVR-MID-44100-2.pth` | .pth / PyTorch ZIP | 31938951 | `f0e5025987670f963a339db861b078d8526bf912f0ce2e00f732a7f0a3e846cc` | V：P/B/A 见附录一 |
| `legacy_vr/vr_sp/16_SP-UVR-MID-44100-2.yaml` | .yaml / YAML | 1027 | `33e81effcb97411d77251c66857d0dc24425af7cac3cfccb70ede051bcf90cd1` | 配置：P/A 构造通过；16_SP-UVR-MID-44100-2.pth |
| `legacy_vr/vr_vocal_extraction/3_HP-Vocal-UVR.pth` | .pth / PyTorch ZIP | 126792647 | `7d3f9be265b2f2c3d684f23a9905674627c2552e0f6b5f36325cef8dc1f0ff6b` | V：P/B/A 见附录一 |
| `legacy_vr/vr_vocal_extraction/3_HP-Vocal-UVR.yaml` | .yaml / YAML | 1198 | `5e660882e5b2dd82414a605d360716a54415d2836116cdd902432c4eaae1d134` | 配置：P/A 构造通过；3_HP-Vocal-UVR.pth |
| `legacy_vr/vr_vocal_extraction/4_HP-Vocal-UVR.pth` | .pth / PyTorch ZIP | 126792647 | `295d1e1e3a52c17a040a4a6fe390214ad8ca0797f091b7c6d8db97d247a27271` | V：P/B/A 见附录一 |
| `legacy_vr/vr_vocal_extraction/4_HP-Vocal-UVR.yaml` | .yaml / YAML | 1198 | `5e660882e5b2dd82414a605d360716a54415d2836116cdd902432c4eaae1d134` | 配置：P/A 构造通过；4_HP-Vocal-UVR.pth |
| `legacy_vr/vr_wind_instrumental/17_HP-Wind_Inst-UVR.pth` | .pth / PyTorch ZIP | 223661285 | `acc6d472b4b478da9c9ab5af45b167749e05a7f65b30c7d5988b3700a513aeee` | V：P/B/A 见附录一 |
| `legacy_vr/vr_wind_instrumental/17_HP-Wind_Inst-UVR.yaml` | .yaml / YAML | 1191 | `14673ec54031486a930d19342f087d786d2d8f0c16010155cd24cab10a86a920` | 配置：P/A 构造通过；17_HP-Wind_Inst-UVR.pth |
| `music_stems/dnr_stems/model_bandit_plus_dnr_sdr_11.47.ckpt` | .ckpt / PyTorch ZIP | 148891175 | `c48284779f7d1258a6527d3aaa18a532d45c1f506e2dcc25d5ab179a8c5e2573` | S：P/B/A 见附录一 |
| `music_stems/dnr_stems/model_bandit_plus_dnr_sdr_11.47.yaml` | .yaml / YAML | 2031 | `6ee5880f7da8187c8fb27d49563755b408cf14b2f4aaef1c808e16b731fe8c80` | 配置：P/A 构造通过；model_bandit_plus_dnr_sdr_11.47.ckpt |
| `music_stems/four_stem/HTDemucs4.th` | .th / PyTorch ZIP | 84141911 | `8726e21a993978c7ba086d3872e7608d7d5bfca646ca4aca459ffda844faa8b4` | S：P/B/A 见附录一 |
| `music_stems/four_stem/HTDemucs4.yaml` | .yaml / YAML | 1826 | `340cd3f1f00f75f521a38235f7689d95a9e820738439561ca79818e54bc8863a` | 配置：P/A 构造通过；HTDemucs4.th |
| `music_stems/four_stem/model_mel_band_roformer_experimental_ep_53_sdr_5.1235.ckpt` | .ckpt / PyTorch ZIP | 29889628 | `b6b2d654d257cb84d4546846253a098dc3cf17ce87568c00e35e41f48c9b52e7` | S：P/B/A 见附录一 |
| `music_stems/four_stem/model_mel_band_roformer_experimental_ep_53_sdr_5.1235.yaml` | .yaml / YAML | 4084 | `9676add31a104593458900508b62221fce60b4e2483ba5a739b17aa1c3947f96` | 配置：P/A 构造通过；model_mel_band_roformer_experimental_ep_53_sdr_5.1235.ckpt |
| `music_stems/mega_53_stems/bs_mega_53stem_bass_mvsep.ckpt` | .ckpt / PyTorch ZIP | 77616219 | `b17600dd1c2027a72ab34180ff6191d3bdeb786db9fbb13c58337c33fc10163c` | S：P/B/A 见附录一 |
| `music_stems/mega_53_stems/bs_mega_53stem_bass_mvsep.yaml` | .yaml / YAML | 1567 | `6dbc16d12aadb3aa02e267f628cd628fb6eacfd0b0d0a2236161c026f30fe369` | 配置：P/A 构造通过；bs_mega_53stem_bass_mvsep.ckpt |
| `music_stems/mega_53_stems/bs_mega_53stem_hh_mvsep.ckpt` | .ckpt / PyTorch ZIP | 77614809 | `94901a05d358f16b2de4064eec45f0947bb28bf239040a3fe79e2ae7fadd2984` | S：P/B/A 见附录一 |
| `music_stems/mega_53_stems/bs_mega_53stem_hh_mvsep.yaml` | .yaml / YAML | 1563 | `255cdb1e966870cc01bf84be979da3a1e3d705b97f49f68e51c6368de6afcf10` | 配置：P/A 构造通过；bs_mega_53stem_hh_mvsep.ckpt |
| `music_stems/six_stem/HTDemucs4_6stems.th` | .th / PyTorch ZIP | 54996327 | `34c22ccb381c6f9fdbf324f04e1e2fe21aaaf293f5ded163a162697ff9a02ddd` | S：P/B/A 见附录一 |
| `music_stems/six_stem/HTDemucs4_6stems.yaml` | .yaml / YAML | 2024 | `077134694bd069ee3343106e45427288669e8f27e727819b3e38e9e9bc7b7bc9` | 配置：P/A 构造通过；HTDemucs4_6stems.th |
| `single_instrument/bass/HTDemucs4_FT_bass.th` | .th / PyTorch ZIP | 84141271 | `e57c48e6b0e38af4f7118d7bd08c49f0a0c0edf7d09143bdd902ea0d237303e6` | S：P/B/A 见附录一 |
| `single_instrument/bass/HTDemucs4_FT_bass.yaml` | .yaml / YAML | 1826 | `340cd3f1f00f75f521a38235f7689d95a9e820738439561ca79818e54bc8863a` | 配置：P/A 构造通过；HTDemucs4_FT_bass.th |
| `single_instrument/drums_percussion/HTDemucs4_FT_drums.th` | .th / PyTorch ZIP | 84141271 | `ba3fe64ae8ef66ac9a4857222ce48efbdc5eb3ad375cb79dd13debee5aaa4066` | S：P/B/A 见附录一 |
| `single_instrument/drums_percussion/HTDemucs4_FT_drums.yaml` | .yaml / YAML | 1826 | `340cd3f1f00f75f521a38235f7689d95a9e820738439561ca79818e54bc8863a` | 配置：P/A 构造通过；HTDemucs4_FT_drums.th |
| `single_instrument/guitar/becruily_guitar.ckpt` | .ckpt / PyTorch ZIP | 45142183 | `83472bbf125774af5282d2e0b86df89eaf2dd45e8a4ec8d68e820ebf3e42a83c` | S：P/B/A 见附录一 |
| `single_instrument/guitar/becruily_guitar.yaml` | .yaml / YAML | 1351 | `ecb1ab7127ca0ca09a6cb8b50685d08f62e1a2c9576e26b3cbcf553412dbe402` | 配置：P/A 构造通过；becruily_guitar.ckpt |
| `special/model_htdemucs_ep_21_sdr_13.6970.ckpt` | .ckpt / PyTorch ZIP | 168122809 | `b9970dca36a15c0d0cf3338d24592aa35469697dc3be4b07e9056f5d54b82185` | S：P/B/A 见附录一 |
| `special/model_htdemucs_ep_21_sdr_13.6970.yaml` | .yaml / YAML | 3151 | `cdc9f166e42ef30823b4f1b6ff07c2819be6a7472138768ff016219bdb8c501c` | 配置：P/A 构造通过；model_htdemucs_ep_21_sdr_13.6970.ckpt |
| `special/model_scnet_ep_102_sdr_12.8941.ckpt` | .ckpt / PyTorch ZIP | 42422546 | `3f372358803933b27f5c0d4273d333bee46c57741a043ca30f062f204afe5b24` | S：P/B/A 见附录一 |
| `special/model_scnet_ep_102_sdr_12.8941.yaml` | .yaml / YAML | 1946 | `ea63fe6cc4ac57576beaf32a59e93b24b4a1e285f3284bd0a0d51df1429cb208` | 配置：P/A 构造通过；model_scnet_ep_102_sdr_12.8941.ckpt |
| `special/model_scnet_ep_30_sdr_15.1291.ckpt` | .ckpt / PyTorch ZIP | 42422170 | `1f9a8671b338ef136afe0deb812737537264b1f42d8e5bc3fcc656e2c778a4e4` | S：P/B/A 见附录一 |
| `special/model_scnet_ep_30_sdr_15.1291.yaml` | .yaml / YAML | 1946 | `ea63fe6cc4ac57576beaf32a59e93b24b4a1e285f3284bd0a0d51df1429cb208` | 配置：P/A 构造通过；model_scnet_ep_30_sdr_15.1291.ckpt |
| `vocal/vocal_extraction/bs_roformer_voc_hyperacev2.ckpt` | .ckpt / PyTorch ZIP | 288724430 | `54cf516f621f2f460bf660ed137e244b8931bf7a2ce85ddceecff816dbc4d668` | S：P/B/A 见附录一 |
| `vocal/vocal_extraction/bs_roformer_voc_hyperacev2.yaml` | .yaml / YAML | 1974 | `18c9edecb4168e92b3aaba6b3b9c22448b3a4ebc445becc4b4ae808e57d29f7f` | 配置：P/A 构造通过；bs_roformer_voc_hyperacev2.ckpt |
| `vocal/vocal_extraction/HTDemucs4_FT_vocals_official.th` | .th / PyTorch ZIP | 84141271 | `f3cf25b222c4eed7cd49dd8b2c9597d50c18bd154090f7b919cfa5f93cf22c49` | S：P/B/A 见附录一 |
| `vocal/vocal_extraction/HTDemucs4_FT_vocals_official.yaml` | .yaml / YAML | 1826 | `340cd3f1f00f75f521a38235f7689d95a9e820738439561ca79818e54bc8863a` | 配置：P/A 构造通过；HTDemucs4_FT_vocals_official.th |
| `vocal/vocal_instrumental_dual/metal_roformer_inst_mesk_preview.ckpt` | .ckpt / PyTorch ZIP | 944683368 | `46f3f92abdd76ebe192f7c9e6167bf4d75fcffd21628f7844e7e48da42bcd7eb` | S：P/B/A 见附录一 |
| `vocal/vocal_instrumental_dual/metal_roformer_inst_mesk_preview.yaml` | .yaml / YAML | 882 | `8579ccc9457d79bb8ae85c0d0e35349ab00910cd57f3109023153d94dc0c6ab4` | 配置：P/A 构造通过；metal_roformer_inst_mesk_preview.ckpt |
| `vocal/vocal_instrumental_dual/model_vocals_htdemucs_sdr_8.78.ckpt` | .ckpt / PyTorch ZIP | 168124336 | `0ea6e9495685045e6b4e66174131be5d19808bb0d6d1a1ba717d238f9380e8d0` | S：P/B/A 见附录一 |
| `vocal/vocal_instrumental_dual/model_vocals_htdemucs_sdr_8.78.yaml` | .yaml / YAML | 2738 | `5fcb93ace3b097f4ee3956a689a39c7716f227fc7c7540474f9075fd72ba633b` | 配置：P/A 构造通过；model_vocals_htdemucs_sdr_8.78.ckpt |


## 附录三：实际观测的固定名称表

以下 26 个 GLOBAL 来自本次已下载文件的 pickle 元数据扫描；表内其余数值适配器只接受数据参数，不导入文件请求的模块。

- `__builtin__.dict`
- `__builtin__.list`
- `__builtin__.long`
- `_codecs.encode`
- `collections.OrderedDict`
- `collections.defaultdict`
- `demucs.demucs.Demucs`
- `demucs.hdemucs.HDemucs`
- `demucs.htdemucs.HTDemucs`
- `demucs.model.Demucs`
- `demucs.tasnet.ConvTasNet`
- `fractions.Fraction`
- `numpy.core.multiarray.scalar`
- `numpy.dtype`
- `omegaconf.base.ContainerMetadata`
- `omegaconf.base.Metadata`
- `omegaconf.dictconfig.DictConfig`
- `omegaconf.listconfig.ListConfig`
- `omegaconf.nodes.AnyNode`
- `torch.DoubleStorage`
- `torch.FloatStorage`
- `torch.HalfStorage`
- `torch.LongStorage`
- `torch._utils._rebuild_tensor_v2`
- `torch.torch_version.TorchVersion`
- `typing.Any`

## 会话停止确认

已执行 `colab stop -s sep-compat`，CLI 返回 `Session terminated.`，退出码 0。
随后执行 `colab status -s sep-compat`：
[colab] Session 'sep-compat' not found.
核对时间：2026-12-04T07:26:21Z
本轮未对 nf-v5a 执行命令。
