# RVC-Fabric 安全修复 v1 报告

任务卡：`F:/Dev/Turing-Mirror/docs/codex/security-fixes-v1.md`。已完整阅读，并先阅读审查报告中的 F01、F02、F08。仅修改 RVC-Fabric，保留当前 `Neptune` 分支。未改动、暂存、移动或删除 `tools/nearfield/`、`temp/` 中他人的未提交文件。

## 修复与设计

### F01：模型加载失败关闭

- `safe_torch_load` 只以 `weights_only=True` 调用 PyTorch，拒绝 `weights_only=False`、不支持该参数的旧 API、TorchScript 和旧 TAR。没有不受限的可信例外。
- RVC 的推理、训练、模型工具、RMVPE，以及 PyMSS 的通用、VR、Apollo、Demucs 加载器均使用该入口。不再因模型类型自动退回可执行 pickle。
- HuBERT 通过受限加载得到 state，再交给 fairseq；fairseq 不再自己重新反序列化。仅 HuBERT 入口登记实际检查点需要的 `fairseq.data.dictionary.Dictionary`；该类没有自定义 `__new__`、`__reduce__`、`__setstate__`。没有依据未知文件动态扩充允许表。
- 实时、STS、分离和训练进程还为第三方 `torch.load` 安装相同限制，避免 torchcrepe 等库绕过策略。自定义 pickle 反序列化器被拒绝。
- 安全拒绝携带 `model.safeLoadRejected` 消息码及原始错误，STS 和分离保持该消息码。原始异常链保留。
- 在项目内 `.local/security-v1` 的官方 CPU PyTorch 2.6 环境执行恶意 pickle 测试。测试密钥和恶意测试文件均不作为发行制品。
- 本机旧 Runtime 为 PyTorch 2.0，没有 `add_safe_globals`。这类 Runtime 无法安全恢复 HuBERT 元数据时明确拒绝；没有恢复旧的不受限路径。发行前必须验证并更新受影响的 Runtime，见“未完成与发布者操作”。

### F02：GUI 补丁双签名与版本约束

- 直接使用编译进应用的 `tauri.conf.json:plugins.updater.pubkey`，通过与现有 updater 相同的 minisign 验证实现校验。
- 每个补丁的 `signature` 是 `tauri signer sign` 对 ZIP 文件产生的签名。另签名精确 JSON 字符串 `signed_manifest`，其字段为 `product`、`version`、`package_type`、`sha256`、`min_app_version`；签名位于 `manifest_signature`。
- 检查更新先验证发布清单；安装时 Rust 重新取得并验证发布信息，不信任 IPC 提交的 URL／哈希。解压前按流验证文件签名。未签名、产品／版本／类型／哈希／最低外壳版本不匹配时拒绝。
- 补丁版本必须高于当前外壳和已认证界面的有效版本，最低外壳版本必须满足。安装后保存并复验 `frontend/release-auth.json`，替代不受认证的 `tm_package.json` 版本作为防降级依据。
- 补丁安装串行化，防止并行下载改写同一个已验证文件或暂存目录；完整安装包在同一安装锁下重新检查版本，避免与补丁并发安装造成降级。保留原有目录交换与失败回滚。
- 完整安装包的 Tauri updater 路径同样验证签名清单、认证版本和下载后 SHA-256，防止 feed 把新版本号与旧的有效签名安装包拼接。允许外壳追平已安装的同版本 GUI，拒绝实际降级。
- 发布脚本对文件和清单分别调用 Tauri signer，复用安装包的签名环境变量，并用内置公钥复验。没有新增或打印真实密钥。
- CI 增加模型／签名安全测试，构建补丁，在受保护的 release job 中与安装包一起签名。CNB 清单构建保留签名字段，发布前检查 updater 中的发布信息与签名附件一致。

### F08：解压预算与清理

- F08 所涉 ZIP 解压入口的总实际展开字节、单条目实际展开字节、条目数都有命名配置及默认值。先检查元数据，再在流式读取时累计实际输出。
- 使用自身创建的独立暂存目录，校验失败不修改已有目的目录。任意解压或写入错误均尝试清理暂存目录；成功时清理失败也返回错误。
- 音色导入仅展开模型、索引、配置、封面、预设等会被导入器使用的条目，不展开无关附件。条目数预算仍覆盖所有条目。
- 保留原有路径安全检查，拒绝符号链接；小体积高压缩比 ZIP、累计预算和流式计数均有回归测试。
- Runtime TAR 安装路径未改。只读统计本机 Runtime 已有 35,435 个非 pyc 文件、5,938,623,103 字节；将 10,000 条预算套用于它会使既有安装流程失败。TAR 若需同类限制，应另定符合实际制品的独立预算，不能直接复用音色 ZIP 默认值。

## 实际检查点依据

以 `pickletools` 静态检查 pickle 操作，不执行 pickle。随后在 CPU PyTorch 2.6 中受限加载正常文件。

| 文件 | SHA-256 | 额外允许类型 |
| --- | --- | --- |
| 官方 `assets/hubert/hubert_base.pt` | `f54b40fd2802423a5643779c4861af1e9ee9c1564dc9d32f54f20b5ffba7db96` | `fairseq.data.dictionary.Dictionary` |
| 官方 `assets/rmvpe/rmvpe.pt` | `6d62215f4306e3ca278246188607209f09af3dc77ed4232efdd069798c4ec193` | 无 |
| 本地已有 `assets/weights/Alice_JP.pth` | `23c5d316234faba91bb3c97849ae5e6d1d7bbc57748b36e260267879bed9a991` | 无 |
| 本地已有第三方 `assets/weights/keruanV1.pth` | `9b3808d83e99b7c7b01cc1e33cee79ab8f1ebed08708b72066917465ea336e56` | 无 |
| 本地已有第三方 `assets/weights/youzhanv2-xi.pth` | `88ad512ce774a929972ed27650aa80687fbe220ecdc20809a164c65dca4a408c` | 无 |

HuBERT 的隔离测试使用同名、只保存数据的 Dictionary 替身验证反序列化所需类型；没有在 Python 3.13 测试环境中运行完整 fairseq 推理。上述哈希用于记录检查样本，不是允许不受限加载的信任名单。

## 新配置与默认值

| 配置 | 默认值 | 用途 |
| --- | --- | --- |
| `TM_ARCHIVE_MAX_TOTAL_BYTES` | 8589934592（8 GiB） | 一次 ZIP 解压的实际展开总字节上限 |
| `TM_ARCHIVE_MAX_ENTRY_BYTES` | 4294967296（4 GiB） | 单文件实际展开字节上限 |
| `TM_ARCHIVE_MAX_ENTRIES` | 10000 | ZIP 全部条目的数量上限 |
| `TM_UPDATE_FEED_TIMEOUT_SECS` | 12 | 安装补丁时重新读取发布清单的超时秒数 |
| `TAURI_SIGNER_TIMEOUT_SECS` | 120 | 发布脚本每次调用 Tauri signer 的超时秒数 |
| GitHub repository variable `SECURITY_CHECK_TIMEOUT_MINUTES` | 15 | CI 安全测试 job 超时分钟数 |
| CI `FULL_PACKAGE_MIN_APP_VERSION` | `0.0.0` | 完整安装包签名清单的最低外壳版本 |
| `pack_gui_patch.py --min-app-version` | 当前 `app/package.json` 版本 | 补丁最低外壳版本；必须满足补丁所用 Rust 接口 |

资源配置必须为正整数，无效值回到默认值。GUI 补丁版本和最低外壳版本必须为稳定的 `X.Y.Z`。签名密钥沿用 `TAURI_SIGNING_PRIVATE_KEY`、`TAURI_SIGNING_PRIVATE_KEY_PASSWORD`，未新增密钥配置。

## 新语言键

所有 8 个语言包填相同中文原文，原有值未改；下列 `\n` 代表换行。

s.archiveEntryCountLimit | 压缩包条目数量超过允许上限，已停止解压。
s.archiveEntrySizeLimit | 压缩包单个文件的解压大小超过允许上限，已停止解压。
s.archiveTotalSizeLimit | 压缩包总解压大小超过允许上限，已停止解压。
s.updateSignatureInvalid | 更新包的发布者签名或发布信息无效，无法安装。请下载正式安装包。
s.updateVersionRejected | 此更新不满足本机版本要求，或会使版本降级，无法安装。
msg.model.safeLoadRejected | 无法安全加载模型“{name}”。该文件可能使用不安全的旧格式、不完整或已损坏。请从可信来源重新下载，或使用安全格式重新导出；本次未加载。\n原始错误：{error}

## 文件变更

- `.github/workflows/windows-release.yml`
- `app/i18n/locales/en-US.json`
- `app/i18n/locales/es-ES.json`
- `app/i18n/locales/fr-FR.json`
- `app/i18n/locales/ja-JP.json`
- `app/i18n/locales/ko-KR.json`
- `app/i18n/locales/ru-RU.json`
- `app/i18n/locales/zh-CN.json`
- `app/i18n/locales/zh-TW.json`
- `app/src-tauri/Cargo.lock`
- `app/src-tauri/Cargo.toml`
- `app/src-tauri/src/extract.rs`
- `app/src-tauri/src/store.rs`
- `app/src-tauri/src/update.rs`
- `docs/release.md`
- `gui_v1.py`
- `infer/lib/jit/get_hubert.py`
- `infer/lib/rmvpe.py`
- `infer/lib/rtrvc.py`
- `infer/lib/safe_load.py`
- `infer/modules/train/extract_feature_print.py`
- `infer/modules/train/train.py`
- `infer/modules/vc/utils.py`
- `scripts/build_catalog.py`
- `scripts/cnb_release.py`
- `scripts/github_release.mjs`
- `scripts/pack_gui_patch.py`
- `scripts/prepare_setup_release.py`
- `scripts/verify_voice_pack.py`
- `tests/test_cnb_release.py`
- `tests/test_model_apply.py`
- `tests/test_safe_load.py`
- `tools/infer_cli.py`
- `tools/msg_codes.py`
- `tools/pymss/modules/vocal_remover/vr_separator.py`
- `tools/pymss/separator.py`
- `tools/pymss_core/checkpoint.py`
- `tools/pymss_core/modules/legacy_demucs.py`
- `tools/separate_worker.py`
- `tools/sts_core.py`
- `tools/sts_worker.py`
- `docs/codex/security-fixes-v1-report.md`
- `scripts/sign_release.mjs`
- `tests/release_fixture.mjs`
- `tests/test_release_auth.mjs`
- `tests/test_security_models.py`

## 测试结果

- `npm test`：62 个文件、367 项测试全部通过。
- `npm --ignore-scripts run build`：通过，包含 ESLint、TypeScript、语言包、设计规范和 Vite 构建。只跳过 postbuild 的引擎复制步骤，避免把他人的未提交 nearfield 文件复制到构建产物。
- `npm run check:i18n`：通过；8 个语言包结构、占位符、引用和诊断键同步检查通过。专项比较确认新增 6 个键的中文值一致，所有原有值未变。
- `.local/security-v1/Scripts/python.exe -B -m unittest discover -s tests -p test_security_models.py -v`：7 项全部通过。覆盖恶意 pickle 无执行、普通 ZIP／旧 pickle-stream 检查点、安全参数不能关闭、旧 API 不能回退、TorchScript／旧 TAR 拒绝、第三方加载策略，以及 Demucs／Apollo 模型类型不能绕过限制。
- `test_safe_load.py`：21 项通过；`test_model_apply.py`：16 项通过；`test_prepare_setup_release.py` 在 Python 3.13 下 5 项通过。
- `node --test tests/test_release_auth.mjs tests/test_setup_signature.mjs`：6 项通过，测试密钥只在内存生成。覆盖正确签名、错误公钥、篡改文件／可信注释／发布信息、缺签名。
- 相关 Python 回归组合最终一次检查运行 131 项，0 项断言失败、1 项既有夹具错误、2 项跳过。错误为 `test_cnb_release.ReleaseCatalogTests.test_publish_retains_cnb_metadata_push` 缺少被 mock 掉的临时 updater 文件，已用 HEAD 版本原脚本复现。单独的清单字段保留测试通过。
- 按 README 运行 `scripts/run_tests.bat`（Runtime Python 3.9）：717 项，2 项失败、3 项错误、8 项跳过。该次运行后新增的 HuBERT state 与模型切换用例另行通过。范围外或环境问题如下，未修改这些功能：
  - `test_dsp_voice.ChainBudgetTests.test_all_effects_on_under_15_percent`：并行编译负载下 3.29 ms，高于 3.20 ms 预算；DSP 实现本次未修改，未将其认定为已验证的性能回归。
  - `test_train_worker.TrainPartialWarningUiTests.test_panel_keeps_skip_text_on_msg`：HEAD 前端已不含测试要求的 `phase === "skip"`。
  - `test_cnb_release.ReleaseCatalogTests.test_publish_retains_cnb_metadata_push`：上述 HEAD 已复现的夹具错误。
  - `test_dsp_voice.NativeDialogHintTests.test_hint_is_cleared_in_a_finally`：HEAD 已不存在 `app/src/lib/nativeDialog.ts`。
  - `test_prepare_setup_release.CandidateValidationTests.test_download_hash_detects_same_size_corruption`：Runtime Python 3.9 没有 `hashlib.file_digest`；HEAD 脚本已依赖此 Python 3.11+ API，同一测试在 Python 3.13 通过。
- 另用系统 Python 3.13 跑过全量测试，706 项中有 2 项失败、25 项错误、25 项跳过；其中多项为该解释器未安装 torch。真实模型安全测试因此专门在隔离 CPU PyTorch 2.6 环境运行，不把跳过当作通过。
- Python 修改文件、CI YAML 语法和 `git diff --check` 通过。
- `cargo build --offline --locked -j 1 --target x86_64-pc-windows-msvc --target-dir target/security-v1`：最终源码构建通过。
- `cargo test --lib --offline --locked -j 1 --target x86_64-pc-windows-msvc --target-dir target/security-v1 -- --quiet`：588 项通过、0 项失败、4 项忽略。最后的共同安装锁修正后再跑 `update::tests`，13 项全部通过；最终可执行文件的 `extract::tests` 7 项全部通过。
- 首次冷构建曾因 `phf_macros` 过程宏产物读取错误失败；显式指定 Windows target 后完成隔离编译、测试和构建，没有修改依赖源码或使用系统临时 target 目录。

## 数据迁移

无 D1 或其他数据库迁移。已有未签名 GUI 清单不被新客户端接受；后续 GUI 补丁需新增签名字段及附件。已签名补丁的安装记录为 `frontend/release-auth.json`。

## 未完成与发布者操作

1. 本次仅完成源代码、测试、CI 和文档修改，未使用真实签名私钥、未运行远端 Actions、未制作正式签名安装包，未推送、发布或部署，也未向生产服务发测试请求。
2. F01 的安全拒绝已经生效，但旧 Runtime 的兼容发布尚未完成。发布者须在 NVIDIA、NVIDIA 50 和 AMD／Intel 的实际 Runtime 中验证安全加载及 HuBERT 允许表 API，必要时重建 Runtime；不能以 `weights_only=False` 解决兼容问题。
3. 需要可执行 pickle 的旧 Demucs／Apollo 或其他模型会被拒绝。尚未为这些格式转换所有已发布模型；需在受信任的发布环境中导出仅含张量与安全元数据的检查点并重新发布。
4. 本轮改动涉及 Python 和 Rust，必须先发布完整安装包。确认 release 环境保留现有两个 Tauri signing secret，运行 CI，复核签名附件，再同步官网与 CNB 的 `app.gui` 字段。旧的无签名 feed 会被明确拒绝。
5. 未做真实设备完整变声、正式补丁安装和断电恢复验收；本地自动化验证范围见上。
6. Rust 构建仅使用仓库内 `app/src-tauri/target/security-v1`。

官方技术依据：[PyTorch serialization](https://docs.pytorch.org/docs/stable/notes/serialization.html)、[torch.load](https://docs.pytorch.org/docs/stable/generated/torch.load.html)、[Tauri updater](https://v2.tauri.app/plugin/updater/)。实现以本地安装的实际 API 与本次测试结果为准。

