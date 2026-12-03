# RVC-Fabric 安全修复 v1b 报告

本轮仅执行 `security-fixes-v1b.md` 中 RVC-Fabric 的 N10、N13、N15，并遵循 `security-fixes-v1.md` 的共同规则。工作分支为 Neptune，基于已有 v1 修复继续完善。

## 修改文件

| 文件 | 修改内容 |
| --- | --- |
| `app/src-tauri/src/community_account.rs` | 退出前撤销刷新令牌；失败日志；本机 HTTP 模拟测试。 |
| `app/src-tauri/src/extract.rs` | 实际读取增加 `take(remaining + 1)`；无限数据源与伪造 ZIP 大小测试。 |
| `app/src-tauri/src/audio_recovery.rs` | 音频后端 wheel 使用共用限量解压流程；验证目标 DLL；清理暂存目录；新增回归测试。 |
| `app/src-tauri/src/engine_assets.rs` | 枚举 ZIP 写入路径前检查条目数。 |
| `app/src-tauri/src/publication_packs.rs` | 检查 ZIP 条目数；权重比对由本地文件大小与配置预算确定读取上限；新增回归测试。 |
| `scripts/publish_asset.py` | 删除本机令牌位置和权限说明，保留 `CNB_TOKEN` 环境变量入口。 |
| `scripts/upload_all.ps1` | 删除固定凭据读取逻辑；缺少 `CNB_TOKEN` 时在上传前退出。 |
| `tests/test_publish_environment.py` | 新增环境变量及上传前失败测试，CLI 调用使用 mock。 |
| `docs/release.md` | 补充维护者在当前终端设置 `CNB_TOKEN` 的方法。 |
| `docs/codex/security-fixes-v1b-report.md` | 本报告。 |

## 实现选择

### N10：退出时撤销刷新令牌

持有现有会话缓存锁，读取当前保存的刷新令牌，然后向当前账户 issuer 下的 `/api/auth/oauth2/revoke` 发送表单 POST。字段为 `token`、`token_type_hint=refresh_token`、`client_id=tm-desktop-v1`。撤销请求完成或失败之后，才删除系统钥匙串条目并清空会话缓存，避免与刷新令牌轮换并发。

复用现有禁止重定向的 HTTP 客户端。请求设置独立超时；连接失败、超时或非成功状态均记录固定原因，继续本地退出。日志不包含令牌、请求体、响应体或钥匙串内容。读取已存账户失败时也保留原有本地清理行为；钥匙串删除失败沿用原有错误处理。

### N13：ZIP 实际读取上限

在 v1 的逐块计数、头部预检与暂存清理基础上，先计算单条目预算和总剩余预算的较小值，再用 `take(remaining + 1)` 包装读流。多读一个字节用于检测超限，头部声明不能放大读取上限。

音频后端的 DLL、许可证和 README 改用同一 ZIP 解压实现；仅提取需要的成员，保持许可证平铺名称以及原有 wheel URL、SHA-256 和安装位置。外层暂存目录独占创建，成功与失败均清理；缺少目标 DLL 时不发布许可证或 DLL。

发布音色包时，配置 JSON 原有的 `take(1 MiB + 1)` 保持有效；权重流的上限来自已安装文件的实际大小，并受共用归档预算约束，不再由 ZIP 头部单独决定。仅枚举名称的入口也检查共用条目数上限。已核对 Rust 的生产 ZIP 读取入口；测试中读取自建小 ZIP 的代码不属于生产入口。原报告 N13 针对 ZIP，Runtime TAR 管线本轮未改动。

### N15：发布脚本只读取环境变量

两个脚本均由维护者提供当前进程的 `CNB_TOKEN`，不再展示本机令牌位置或令牌权限说明。`upload_all.ps1` 从 `Set-Location` 开始的上传命令与 HEAD 完全一致；`publish_asset.py` 的 CLI 参数、附件处理及 TTL 行为保持原样。文档提供 PowerShell 与 POSIX 的占位符示例，不保存实际令牌。

对 Git 已跟踪的 `scripts/`、`docs/` 扫描，未发现旧本机令牌位置、固定凭据名称或相关权限说明。未改写 Git 历史；旧说明仍可在上述两个脚本的历史版本中找到。

## 配置及语言键

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| `TRM_ACCOUNT_REVOKE_TIMEOUT_SECS` | 5 秒 | 新增。正整数；缺失、无效或为零时使用默认值。 |
| `TM_ARCHIVE_MAX_TOTAL_BYTES` | 8 GiB | 复用 v1 的总展开字节预算。 |
| `TM_ARCHIVE_MAX_ENTRY_BYTES` | 4 GiB | 复用 v1 的单条目字节预算。 |
| `TM_ARCHIVE_MAX_ENTRIES` | 10,000 | 复用 v1 的 ZIP 条目数预算。 |
| `CNB_TOKEN` | 无 | 既有维护者令牌环境变量；缺失则停止上传。 |

没有新增语言键。归档与音频后端错误复用现有语言键，未修改界面或语言包。

## 测试与结果

- Rust 全量单元测试：`cargo test --lib --offline --locked -j 1 --target x86_64-pc-windows-msvc --target-dir target/security-v1 -- --quiet`，597 项通过、0 项失败、4 项忽略。本轮新增 9 项 Rust 测试，覆盖撤销顺序及表单编码、HTTP 失败、连接失败、无令牌退出、实际读取上限、伪造头部、高压缩比预算、音频解压清理及权重比对。
- 最后的音频暂存目录独占创建及缺少 DLL 清理修正，另行运行 `audio_recovery::tests`：4 项通过、0 项失败。
- 最终源码运行 `cargo build --offline --locked -j 1 --target x86_64-pc-windows-msvc --target-dir target/security-v1`：通过；产物保留在项目内。
- `npm test`：62 个文件、367 项全部通过。首次受沙箱的 esbuild 子进程权限限制，使用获准的权限重跑后通过。
- `npm --ignore-scripts run build`：通过，含 ESLint、TypeScript、语言包检查、设计规范检查及 Vite 构建。跳过 postbuild 引擎复制，避免复制他人未提交的 nearfield 内容。
- `npm run check:i18n`：通过，8 个语言包 × 2711 条，诊断键同步检查通过。
- `python -B -X utf8 -m unittest discover -s tests -p test_publish_environment.py -v`：3 项通过；未连接任何发布服务。
- 按 README 运行 `scripts/run_tests.bat`（内置 Runtime Python 3.9）：724 项，2 项失败、3 项错误、8 项跳过。完整日志保存在本机忽略目录 `.local/security-v1b-python.log`。失败项逐条列于下方，未把全量结果记为通过。
- `test_security_models.py` 单独在内置 Runtime 和隔离 CPU PyTorch 2.6 环境中各运行 7 项，均通过；恶意 pickle 未执行。内置 Runtime 需显式把仓库根加入 `sys.path`。
- `test_prepare_setup_release.py` 在系统 Python 3.13 中运行 5 项，均通过。
- Python 修改文件语法、公开文件定向扫描、上传命令一致性比较及 `git diff --check` 通过。

Python 全量测试的非通过项：

| 用例 | 实际结果 |
| --- | --- |
| `test_security_models.CheckpointSecurityTests.test_no_unrestricted_override_or_old_api` | 全量同进程运行时，模拟旧 API 的断言未抛错；单独在内置 Runtime 和 CPU PyTorch 环境重跑均通过。尚未完整定位跨用例状态影响；本轮未改动安全模型加载器及此测试。 |
| `test_train_worker.TrainPartialWarningUiTests.test_panel_keeps_skip_text_on_msg` | 当前 HEAD 的训练面板没有测试要求的 `phase === "skip"`。面板本轮未改动。 |
| `test_cnb_release.ReleaseCatalogTests.test_publish_retains_cnb_metadata_push` | 被 mock 的发布流程缺少临时 `catalog/updater.json` 夹具。脚本与测试本轮未改动，v1 已记录同一错误。 |
| `test_dsp_voice.NativeDialogHintTests.test_hint_is_cleared_in_a_finally` | 当前仓库已不存在测试读取的 `app/src/lib/nativeDialog.ts`。 |
| `test_prepare_setup_release.CandidateValidationTests.test_download_hash_detects_same_size_corruption` | 内置 Python 3.9 没有 `hashlib.file_digest`；同一测试使用系统 Python 3.13 通过。 |

## 数据迁移

无数据库、钥匙串格式或安装数据迁移；现有账户凭据可直接用于退出撤销。未改动其他仓库。

## 发布者操作及未执行事项

1. Rust 外壳有变动，需要按现有签名 CI 流程构建完整安装包，单独 GUI 补丁无法交付这些修复；本轮没有新增 CI secret 或工作流。
2. 使用上述两个上传脚本前，在维护者终端或 CI 环境设置 `CNB_TOKEN`。不得将真实值写入源码、日志或报告。
3. 发布前使用真实系统钥匙串与账户验证一次在线退出和离线退出，并验收音色包导入、资源安装及音频兼容后端安装。本轮只使用本机模拟 HTTP 服务和合成 ZIP，未执行这些真实账户、设备及安装验收。
4. 网络失败时本地退出已完成，但服务器端撤销不能视为成功；本轮未增加离线撤销重试队列。
5. Python 全量测试上述失败尚未修复，其中跨用例状态影响尚未完整定位。本轮 N10、N13、N15 的新增测试通过情况见上。
6. 保持 Neptune 分支；只暂存本轮文件，未触碰他人的 `tools/nearfield/`、`temp/` 未提交内容。未推送、部署、发布，也未向生产服务发测试请求。

技术依据：[RFC 7009](https://www.rfc-editor.org/rfc/rfc7009.html)、[Rust Read::take](https://doc.rust-lang.org/std/io/trait.Read.html#method.take)。实现以本地依赖 API 与测试结果为准。
