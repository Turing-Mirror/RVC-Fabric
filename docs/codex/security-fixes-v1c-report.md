# RVC-Fabric 安全兼容修正 v1c 报告

本轮仅执行 `security-fixes-v1c.md` 的 RVC-Fabric 部分，并遵循 v1 的共同规则。保持 Neptune 分支，未升级或修改交付 Runtime，未改动模型文件。

## 修改内容与文件

| 文件 | 修改内容 |
| --- | --- |
| `infer/lib/safe_load.py` | 集中保存内置检查点哈希与受限解析器允许表；为固定哈希 HuBERT 增加 PyTorch 2.0 兼容路径；兼容新旧 OmegaConf API。 |
| `tests/test_bundled_checkpoints.py` | 新增 7 项真实 PyTorch 回归测试，覆盖固定哈希、实际读取一次、路径替换、哈希不匹配和恶意 pickle。 |
| `tests/test_safe_load.py` | 验证 HuBERT 传入内置资源角色，以及新旧 OmegaConf API 均能接收配置。 |
| `tests/test_security_models.py` | 修正旧 API 模拟指向实际底层加载函数，并完整恢复测试前的全局策略状态，避免同进程测试互相影响。安全断言保留。 |
| `scripts/dev/probe_checkpoint_compat.py` | 可复用的本机模型探测与 CPU 实际转换脚本；不下载、不打开音频设备、不写用户设置。 |
| `docs/codex/security-fixes-v1c-report.md` | 本报告。 |

`safe_hubert_load` 内部选择 `hubert` 资源角色。加载器打开实际文件、读取一次，计算 SHA-256；匹配后仅将同一份内存字节交给受限 unpickler，不再按路径重新打开。路径在哈希检查之后被替换的回归测试通过。

集中表 `_BUNDLED_CHECKPOINTS` 当前仅包含任务卡给定的 HuBERT：

```text
文件大小：189,507,909 字节
SHA-256：f54b40fd2802423a5643779c4861af1e9ee9c1564dc9d32f54f20b5ffba7db96
```

使用 `pickletools` 检查该文件的 `archive/data.pkl`，协议为 2，实际 GLOBAL 对象只有以下 5 项。允许表固定在代码中，不根据待加载文件动态扩张：

- `collections.OrderedDict`
- `fairseq.data.dictionary.Dictionary`
- `torch.FloatStorage`
- `torch.HalfStorage`
- `torch._utils._rebuild_tensor_v2`

固定哈希路径显式向 PyTorch 提供自定义受限 pickle 模块，不依赖 `add_safe_globals`。哈希不匹配仍执行原有 `weights_only=True` 路径及 TorchScript／旧 TAR 拒绝规则；调用者不能通过 `weights_only=False` 关闭限制。

真实探测还发现交付的 OmegaConf 2.0.6 不支持 `create(..., flags=...)`。现按 API 参数选择调用方式：旧版直接转换基础配置，新版保留既有 `allow_objects` 行为。固定 HuBERT 的 `Dictionary` 位于 `task_state`，其 `cfg` 为基础配置数据。模型迁移、启动和转换均不增加用户操作或提示。

## 修改前后精确探测数字

环境：Windows，仓库内 `Runtime/python.exe`，Python 3.9.13、PyTorch 2.0.0+cu118、fairseq 0.12.2、OmegaConf 2.0.6、ONNX Runtime 1.15.1。两次探测均使用 CPU、2 个 PyTorch 线程；`add_safe_globals` 均不存在。修改前基于 `ecac3e7c` 的加载器执行。

| 项目 | 修改前 | 修改后 |
| --- | --- | --- |
| pickle 检查点加载 | 35 成功、1 失败 | 36 成功、0 失败 |
| 其中 HuBERT 完整模型构建 | 0/1 | 1/1；94,697,600 个参数 |
| 声音隔离 ONNX 会话加载 | 3/3 | 3/3 |
| 文件加载合计 | 38/39 | 39/39 |
| 实际语音转换 | 0/1，HuBERT 加载失败 | 1/1，完整链路返回 `Success` |

已逐一比较，39 个探测文件的哈希、转换输入及音色模型哈希在前后两次运行中完全相同。修复没有通过替换模型或升级 Runtime 改变结果。

除 HuBERT 外，以下 35 个 pickle 文件在交付 Runtime 上修改前后均加载成功：

| 目录 | 已检查的全部文件 |
| --- | --- |
| `assets/pretrained/` | `D32k.pth`、`D40k.pth`、`D48k.pth`、`f0D32k.pth`、`f0D40k.pth`、`f0D48k.pth`、`f0G32k.pth`、`f0G40k.pth`、`f0G48k.pth`、`G32k.pth`、`G40k.pth`、`G48k.pth`，共 12 个。 |
| `assets/pretrained_v2/` | 同上 12 个文件名，逐个加载。 |
| `assets/rmvpe/` | `rmvpe.pt`、`rmvpe_inputs.pth`。 |
| `assets/hubert/` | `hubert_inputs.pth`。 |
| `assets/` | `Synthesizer_inputs.pth`。 |
| `assets/uvr5_weights/` | `HP2_all_vocals.pth`、`HP3_all_vocals.pth`、`HP5_only_main_vocal.pth`、`VR-DeEchoAggressive.pth`、`VR-DeEchoDeReverb.pth`、`VR-DeEchoNormal.pth`，共 6 个。 |
| `assets/pymss/legacy_vr/vr_vocal_extraction/` | `3_HP-Vocal-UVR.pth`。 |

`tools/voice_isolation.py` 加载的资源为 ONNX，没有 pickle 文件；`enroll.onnx`、`chunk_int8.onnx`、`speaker.onnx` 均通过产品自身 CPU 会话加载入口验证。

另外只读核对了 Runtime 附带的 `torchcrepe/assets/full.pth`（88,991,291 字节）和 `tiny.pth`（1,962,363 字节）。以 `git show ecac3e7c:infer/lib/safe_load.py` 读取旧加载器并在内存执行，与当前加载器比较：两份权重修改前后均加载成功，各有 44 个张量，逐个比较完全相同。这两份 Runtime 权重单独验证，不包含在上述 39 个资源文件的 JSON 探测计数中。

### 实际端到端转换

使用现有本地语音的 3 秒片段，执行真实 `VC.get_vc` → `VC.vc_single` → HuBERT → RMVPE → 音色合成 → WAV 写入并重新解码。没有 mock 模型或推理步骤。

| 项目 | 实测结果 |
| --- | --- |
| 输入 | 44,100 Hz、单声道、132,300 个采样、3.000 秒；PCM16 WAV 264,644 字节。 |
| 输入 SHA-256 | `34ac32a9ed05e7541e83540dc9a3e13342baf25095097d1456cc311a04d0def2` |
| 音色 | `assets/weights/kikiV1.pth`，55,025,320 字节；SHA-256 `fb48c0a982317073c343e440e0c88337c3c605908429d81d420ea123bc83b5b5`。 |
| 参数 | CPU、FP32、音高偏移 0、RMVPE、索引混合 0；采用产品已有 CPU 窗口配置。 |
| 输出 | 40,000 Hz、单声道、119,200 个采样、2.980 秒；PCM16 WAV 238,444 字节。 |
| 数值检查 | 采样全部有限；峰值 `0.833343505859375`；RMS `0.11467601358890533`。 |
| 耗时 | 本次完整转换 `11.321379` 秒；产品返回的特征、音高、合成阶段耗时分别为 `0.55`、`1.11`、`5.47` 秒。 |
| 输出 SHA-256 | `fa2d3eaee6aa0d8762f2808a88e1c561c7657f83effcb33f89a345543cfe3b6e` |

完整原始探测数据位于本机忽略目录 `.local/security-v1c/before.json` 和 `after.json`，输出为 `.local/security-v1c/after.wav`。该次实测覆盖 CPU 离线转换；语音文件未加入 Git。

可用开发探测脚本复查，输入为维护者自己的本地语音：

```powershell
Runtime\python.exe -B scripts/dev/probe_checkpoint_compat.py --input <语音.wav> --voice assets/weights/kikiV1.pth --output .local/security-v1c --label verify
```

## 自动化测试

- 新增的 7 项固定哈希安全测试在 PyTorch 2.0 和 PyTorch 2.6 CPU 环境中均通过。
- 最终的 `test_bundled_checkpoints.py`、`test_security_models.py`、`test_safe_load.py` 组合在 PyTorch 2.6 CPU 环境中 36 项通过，覆盖恶意 pickle、旧 API 不回退、正常检查点和新旧 OmegaConf API。真实模型与转换探测使用交付 PyTorch 2.0 Runtime。
- 按 README 运行 `scripts/run_tests.bat`（交付 Runtime Python 3.9）：732 项，1 项失败、3 项错误、8 项跳过。本轮模型加载相关的 36 项均通过，包括原有恶意 pickle 拒绝测试。完整日志位于 `.local/security-v1c-python.log`。
- `npm test`：62 个文件、367 项全部通过。
- `npm --ignore-scripts run build`：通过，包含 ESLint、TypeScript、语言包、设计规范和 Vite 构建。跳过 postbuild 引擎复制，避免复制他人未提交的 nearfield 文件；本轮未制作安装负载。
- `npm run check:i18n`：通过，8 个语言包 × 2711 条，诊断键同步检查通过。
- `cargo test --lib --offline --locked -j 1 --target x86_64-pc-windows-msvc --target-dir target/security-v1 -- --quiet`：597 项通过、0 项失败、4 项忽略；使用仓库内 target 目录。
- `test_prepare_setup_release.py` 使用系统 Python 3.13 复查，5 项通过。
- Python 修改文件语法检查、`git diff --check` 通过。

Python 全量测试未通过项均已在 v1／v1b 报告记录，本轮未修改对应实现：

| 用例 | 原因 |
| --- | --- |
| `test_train_worker.TrainPartialWarningUiTests.test_panel_keeps_skip_text_on_msg` | 当前训练面板没有测试要求的 `phase === "skip"`。 |
| `test_cnb_release.ReleaseCatalogTests.test_publish_retains_cnb_metadata_push` | 被 mock 的发布流程缺少临时 `catalog/updater.json` 夹具。 |
| `test_dsp_voice.NativeDialogHintTests.test_hint_is_cleared_in_a_finally` | 测试读取的 `app/src/lib/nativeDialog.ts` 已不存在。 |
| `test_prepare_setup_release.CandidateValidationTests.test_download_hash_detects_same_size_corruption` | Python 3.9 没有 `hashlib.file_digest`，该发布脚本要求 Python 3.11+。 |

## 配置、语言键及数据迁移

没有新增产品环境变量、用户设置、语言键或数据迁移。固定哈希与解析允许表属于代码内的资源身份信息，不提供运行时覆盖入口。

开发探测脚本提供 `--seconds`（默认 3 秒）、`--threads`（默认 2）以及必填的输入、音色、输出目录和标签参数。它不参与产品用户流程。

## 发布者操作及未执行事项

1. 需要通过现有签名发布流程交付完整安装包。已核对 `pack_gui_patch.py`：GUI 补丁只替换 `frontend/`，不能交付本次 Python 引擎修正；应确认安装包负载包含更新后的 `infer/lib/safe_load.py`。
2. 原有 Runtime 和本次验证的 HuBERT 文件可继续使用，不需要模型转换、依赖升级或用户确认步骤。
3. 尚未生成正式签名安装包，未执行安装后验收或其他 GPU Runtime 的真实转换。本轮已完成当前交付 Runtime 的 CPU 实际模型加载和端到端转换；其他基础资源验证范围为加载。
4. 未推送、部署、发布或访问生产服务；未改动其他仓库，也未触碰他人的 `tools/nearfield/`、`temp/` 未提交文件。
5. 全量 Python 测试中列明的 1 项失败和 3 项错误尚未修复。本轮没有 Rust 源码变更，未另行运行桌面可执行文件构建。

实现依据：[PyTorch 2.0 序列化源码](https://github.com/pytorch/pytorch/blob/v2.0.0/torch/serialization.py)、[Python 受限全局对象解析](https://docs.python.org/3/library/pickle.html#restricting-globals)。实现与兼容性结论以本机实际依赖及上述测试为准。
