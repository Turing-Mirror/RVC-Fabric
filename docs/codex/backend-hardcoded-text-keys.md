# 后台界面文字迁移记录

分支：`Neptune`。任务卡：`docs/codex/backend-hardcoded-text.md`。

本次新增 127 个键：Rust 使用 47 个 `s.*` 键，Python 按任务卡第 2 项沿用 80 个 `msg.*` 键。全部 8 个语言包的新值均为中文原文，已有键值未改动。参数、文件名、底层错误和诊断详情保留原值。

## 文件用途与处理

修改前已逐个阅读任务卡列出的文件，并追踪调用与显示路径。

| 文件 | 用途与处理 |
| --- | --- |
| `app/src-tauri/src/mobile/firewall.rs` | 手机连接前检查 Windows 防火墙；两条返回界面的警告改为查语言包。 |
| `app/src-tauri/src/worker.rs` | 启动、控制并读取 Python 实时引擎；DSP 启动文字复用已有 `msg.engine.dsp_starting`。拒绝启动的前缀只写日志；实际返回的拒绝原因已由 `audio_probe::blocking_reason` 本地化。 |
| `app/src-tauri/src/download.rs` | 下载与重试判断；“已取消”用于识别错误，不是输出文案，保留。 |
| `app/src-tauri/src/voices.rs` | 音色目录与作者元数据；“未知／作者未知／未填写”用于识别旧数据中的空作者，保留。 |
| `app/src-tauri/src/i18n.rs` | 语言包查询与 worker 消息解析；原有中文是降级原因映射的输入，保留。补充批量失败首因、嵌套模型应用失败的消息码解析。 |
| `app/src-tauri/src/device_watch.rs` | 监听音频设备变化；中文只写 `shell_log!`，事件只含设备种类和名称，保留。 |
| `app/src-tauri/src/crash.rs` | 将退出码转为可读说明；返回值进入界面，中文括号格式改为语言键。 |
| `app/src-tauri/src/local_api.rs` | 构建本机能力清单与输入 schema；4 个标题、4 条说明、35 个参数名共 43 项改为语言键。已只读确认 TRM Nexus 的 `app/src/native/SchemaForm.tsx` 和 `app/src/comfy/capabilityCatalog.ts` 会显示这些字段。 |
| `app/src-tauri/src/consult.rs` | 按指定语言生成试音样本；样句和语言名称是有意固定的数据，按卡保留。 |
| `app/src-tauri/src/mic.rs` | 将录音 worker 输出转成麦克风测试事件；系统默认设备的显示标签在 Rust 查语言包。 |
| `app/src-tauri/src/diagnostics.rs` | 将 worker 错误转成命令错误和诊断数据；跳过文件的原因、模型应用失败按新码显示，原始证据保留。 |
| `tools/realtime_worker.py`、`tools/dsp_worker.py`、`tools/worker_protocol.py` | 实时进程入口、DSP 引擎、状态协议；已有消息码的路径不改。 |
| `tools/record_worker.py` | STS 录音与麦克风测试；8 条错误、4 种开始状态补消息码，原有 `code` 字段保留。 |
| `tools/train_worker.py` | 启动训练、报告步骤与产物；两种训练完成状态补消息码，其他已有消息码不改。 |
| `tools/sts_worker.py` | 冷启动离线转换；缺资源、开始状态、每个模型的加载失败补消息码。失败模型缓存只保留消息码和参数，不缓存异常 traceback。 |
| `tools/sts_core.py` | 热、冷 STS 共用转换循环；加载进度、单文件与批量进度、跳过原因、已识别的内存与后端错误补消息码；进度权重、节流与重试行为保持。 |
| `gui_v1.py` | 实时引擎及热路径 STS；热转换中未编码的状态和错误补码，两种模型切换失败记录补码。旧 FreeSimpleGUI 界面不在本次 Tauri worker 文案范围。 |
| `tools/msg_codes.py` | worker 消息码与中文兼容回退表；登记上述 80 个新码，并携带异常对应的码和参数。 |
| `tools/separate_worker.py`、`tools/ckpt_worker.py` | 分离、模型工具；自有固定消息已有消息码，保留。动态返回值见下节。 |
| `tools/infer_cli.py` | 旧离线推理命令行；当前 TTS 已改走 STS，`tts.rs` 只检查该文件是否存在，不再用它启动转换，因此未改 CLI 的 stderr。 |
| `app/i18n/locales/*.json` | 8 个语言包；每个增加相同的 127 个中文原文值。 |

## 保留内容与待确认边界

- `window_watch.rs`、`ui_assets.rs`、`gpu_pref.rs`、`paths.rs`、`audio_probe.rs`、`sts.rs`、`train.rs`、`voices.rs`、`worker.rs`、`consult.rs` 的开发日志保留。显卡名称中的“基本显示／虚拟”是匹配条件，保留。
- `tools/separate_worker.py:on_progress` 的消息来自上游分离实现，可能包含文件名或实现特有内容；未猜测并改写其含义。
- `tools/ckpt_worker.py:fail/do_info/do_export`、`tools/train_worker.py:fail` 的动态文本来自上游函数或模型元数据；未把可变内容伪装成固定消息。
- `tools/sts_worker.py` 最外层异常、worker 的 `detail`、traceback、系统或第三方库报错继续原样保留。已识别的 STS 显存不足、后端缺算子和自身固定前缀已经编码。
- `gui_v1.py` 已带消息码的设置无效、设备错误、启动失败等路径按任务卡保持；其原始诊断文本不翻译。
- 以上动态上游文本若也要求逐条本地化，需要确认是否扩大到上游推理、分离和模型工具实现；本次没有依据字符串猜测错误类别。

## 验证

- `cargo build --offline --locked -j 1`：通过。首次构建曾遇到依赖产物读取错误，重试以及最终构建均通过。
- `cargo test --lib --offline --locked -j 1`：581 项通过、1 项失败、4 项忽略。本次新增的 4 项消息解析／诊断回归测试全部通过；另单独执行的 14 项 `i18n::tests` 也通过。
- Rust 失败项：`mobile::integration_tests::clip_rpc_preserves_library_controls_and_write_authority`。返回 `control_lost`，断言期望 `control_required`。首轮验证已经出现；相关移动端文件有工作区中的并行修改，本次未改动或修复。
- Python 相关套件（`test_msg_codes.py`、`test_record_worker.py`、`test_train_worker.py`、`test_sts*.py`、`test_model_apply.py`、`test_realtime_protocol.py`）：194 项中 191 项通过，以下 3 项失败已通过读取 HEAD 原文件确认原本存在，未修复：
  - `test_msg_codes._UnittestBridge.test_placeholders_match_across_locales`：原有 `train.step_failed` 的中文包缺少回退表中的 `{code}`、`{log}`。
  - `test_msg_codes._UnittestBridge.test_zh_cn_pack_matches_the_python_fallback`：原有 `ckpt.name_empty` 的中文包与 Python 回退表不一致。
  - `test_train_worker.TrainPartialWarningUiTests.test_panel_keeps_skip_text_on_msg`：原有前端 `TrainPanel.tsx` 不含断言要求的 `phase === "skip"`。
- 只运行录音、STS、模型应用和实时协议套件：140 项全部通过。
- 额外内存内验证：与 HEAD 对比的 214 条 STS 进度事件、10 种开始文案组合、4 类模型加载／跳过错误保持原文字；7 类热路径 STS 错误正确输出消息码；源文件缺失仍为 `FileNotFoundError`。
- 新键专项检查：127 个键在 8 个语言包中逐项一致，80 个 Python 键与回退表一致；全部原有语言包值未变；报告键清单无重复。
- `node scripts/check_i18n.mjs`：未通过，仍为修改前的同 5 项问题，没有新增错误：缺少 `mobile.control`、`mobile.controlHeld`、`mobile.reclaim`，以及未引用的 `mobile.remembered`、`s.guide.notice.wait`。未猜测缺失文案，也未改动任务卡禁止修改且正在并行编辑的前端。
- 再次扫描 Rust 生产代码：剩余中文属于上述日志、输入匹配表、指定语言试音数据；未发现其他需要迁移的直接界面中文。
- Python 修改文件的语法编译与 `git diff --check` 通过。

## 新键清单

每行一个键。原文中的换行以字面量 `\n` 记载，语言包中仍保留真实换行。

键名 | 中文原文
--- | ---
s.mobileFirewallRuleMissing | Windows 防火墙未找到允许 TCP {a0} 的专用网络入站规则。请为 RVC Fabric 允许专用网络访问。
s.mobileFirewallRulesUnavailable | 无法读取 Windows 防火墙规则。请检查 RVC Fabric 的专用网络访问权限。
s.exitCodeDescription | {a0}（{a1}）
s.localApiConvertDescription | 将人声转换为所选音色。
s.localApiConvertTitle | 转换音色
s.localApiSeparateDescription | 从歌曲中分离人声与伴奏。
s.localApiSeparateTitle | 人声分离
s.localApiMixDescription | 调整音轨音量与时间，混合并导出音频。
s.localApiMixTitle | 混音
s.localApiVoicesDescription | 查看已安装的音色。
s.localApiVoicesTitle | 本机音色
s.localApiParamInput | 输入音频
s.localApiParamModelPath | 音色模型
s.localApiParamIndexPath | 索引文件
s.localApiParamPitch | 音高
s.localApiParamF0Method | 音高提取方法
s.localApiParamIndexRate | 索引比例
s.localApiParamProtect | 清辅音保护
s.localApiParamRmsMixRate | 响度包络比例
s.localApiParamFormat | 输出格式
s.localApiParamOutputDirectory | 输出目录
s.localApiParamModel | 分离模型
s.localApiParamAggression | 分离强度
s.localApiParamTracks | 音轨
s.localApiParamPath | 音频文件
s.localApiParamGainDb | 增益（dB）
s.localApiParamOffsetMs | 偏移（毫秒）
s.localApiParamSampleRate | 采样率
s.localApiParamChannels | 声道
s.localApiParamLimiter | 限制峰值
s.localApiParamRoleId | 角色
s.localApiParamText | 合成文本
s.localApiParamReferenceAudio | 参考音频
s.localApiParamReferenceText | 参考文本
s.localApiParamReferenceLanguage | 参考语言
s.localApiParamParameters | 合成参数
s.localApiParamTextLanguage | 文本语言
s.localApiParamSpeed | 语速
s.localApiParamTopK | 候选数量
s.localApiParamTopP | 采样范围
s.localApiParamTemperature | 采样温度
s.localApiParamRepetitionPenalty | 重复惩罚
s.localApiParamTextSplitMethod | 切句方式
s.localApiParamFragmentInterval | 句间间隔
s.localApiParamSeed | 随机种子
s.localApiParamSampleSteps | 采样步数
s.recordDefaultDevice | 系统默认
msg.sts.initializeEngine | 正在初始化引擎…
msg.sts.loadVoiceModel | 正在加载音色模型…
msg.sts.prewarmFeatures | 正在预热特征模型（hubert）…
msg.sts.prewarmPitch | 正在预热音高模型（{method}）…
msg.sts.preparing | 准备中…
msg.sts.fileStart | 开始转换 {name}
msg.sts.batchFileStart | [{index}/{total}] {name}：开始（已完成 {ok}，跳过 {skipped}）
msg.sts.readAudio | 读取音频…
msg.sts.batchReadAudio | [{index}/{total}] {name}：读取音频…
msg.sts.batchReadAudioUnnamed | [{index}/{total}] 音频：读取音频…
msg.sts.extractFeatures | 提取特征（hubert）…
msg.sts.batchExtractFeatures | [{index}/{total}] {name}：提取特征（hubert）…
msg.sts.batchExtractFeaturesUnnamed | [{index}/{total}] 音频：提取特征（hubert）…
msg.sts.extractPitch | 提取音高（{method}）…
msg.sts.batchExtractPitch | [{index}/{total}] {name}：提取音高（{method}）…
msg.sts.batchExtractPitchUnnamed | [{index}/{total}] 音频：提取音高（{method}）…
msg.sts.extractPitchProgress | 提取音高（{method}）… {percent}%
msg.sts.batchExtractPitchProgress | [{index}/{total}] {name}：提取音高（{method}）… {percent}%
msg.sts.batchExtractPitchProgressUnnamed | [{index}/{total}] 音频：提取音高（{method}）… {percent}%
msg.sts.convertAudio | 音色转换中…
msg.sts.batchConvertAudio | [{index}/{total}] {name}：音色转换中…
msg.sts.batchConvertAudioUnnamed | [{index}/{total}] 音频：音色转换中…
msg.sts.convertAudioProgress | 音色转换中… {percent}%
msg.sts.batchConvertAudioProgress | [{index}/{total}] {name}：音色转换中… {percent}%
msg.sts.batchConvertAudioProgressUnnamed | [{index}/{total}] 音频：音色转换中… {percent}%
msg.sts.writeOutput | 写入输出文件…
msg.sts.batchWriteOutput | [{index}/{total}] {name}：写入输出文件…
msg.sts.batchWriteOutputUnnamed | [{index}/{total}] 音频：写入输出文件…
msg.sts.processAudio | 处理中…
msg.sts.batchProcessAudio | [{index}/{total}] {name}：处理中…
msg.sts.batchProcessAudioUnnamed | [{index}/{total}] 音频：处理中…
msg.sts.fileDone | 完成 {name}
msg.sts.fileSkipped | 跳过 {name}
msg.sts.batchFileDone | [{index}/{total}] 完成 {name}（成功 {ok}，跳过 {skipped}）
msg.sts.batchFileSkipped | [{index}/{total}] 跳过 {name}（成功 {ok}，跳过 {skipped}）
msg.sts.startSingle | 共 1 个文件，准备开始
msg.sts.startSingleFcpe | 共 1 个文件，准备开始（离线转换不支持 fcpe，已改用 rmvpe）
msg.sts.startSingleUnknownPitch | 共 1 个文件，准备开始（未知音高算法 {method}，已改用 rmvpe）
msg.sts.startBatch | 共 {total} 个文件（按体积加权进度），准备开始
msg.sts.startBatchFcpe | 共 {total} 个文件（按体积加权进度），准备开始（离线转换不支持 fcpe，已改用 rmvpe）
msg.sts.startBatchUnknownPitch | 共 {total} 个文件（按体积加权进度），准备开始（未知音高算法 {method}，已改用 rmvpe）
msg.record.noOutput | 缺少输出路径
msg.record.componentUnavailable | 录音组件不可用：{error}
msg.record.enumFailed | 枚举输入设备失败：{error}
msg.record.deviceMissing | 找不到输入设备：{device}
msg.record.noInput | 没有读到任何输入
msg.record.empty | 没有录到声音
msg.record.noRequest | 缺请求文件参数
msg.record.badRequest | 请求文件读不了：{error}
msg.record.testing | 正在测试（{device}）
msg.record.recording | 正在录音（{device}）
msg.record.testingDefault | 正在测试（系统默认）
msg.record.recordingDefault | 正在录音（系统默认）
msg.train.done | 训练完成
msg.train.doneWithoutIndex | 训练完成（索引没建成，音色仍可用）
msg.sts.missingEngineAsset | 缺少 {asset}（引擎资源未补全）。期望路径：{path}\n请回到主界面完成「引擎资源」下载后再试。
msg.sts.sourceMissing | 源文件不存在（可能在任务开始前被移动或删除）
msg.sts.skipSourceMissing | 跳过 {name}：源文件不存在（可能在任务开始前被移动或删除）
msg.sts.unknownError | 未知错误
msg.sts.skipUnknownError | 跳过 {name}：未知错误
msg.sts.outOfMemory | 显存不够（CUDA OOM）。常见原因：实时变声还在跑、音频太长、或显卡显存较小（如 3GB）。\n请先在主界面停止变声，关闭其他占 GPU 的程序后重试；仍失败可把音高算法改成 harvest 或 pm（更省显存），或把长音频切短再转。
msg.sts.skipOutOfMemory | 跳过 {name}：显存不够（CUDA OOM）。常见原因：实时变声还在跑、音频太长、或显卡显存较小（如 3GB）。\n请先在主界面停止变声，关闭其他占 GPU 的程序后重试；仍失败可把音高算法改成 harvest 或 pm（更省显存），或把长音频切短再转。
msg.sts.unsupportedBackend | 显卡后端（DirectML）不支持这一步用到的算子，没法在显卡上完成转换。\n可以在系统环境变量里设 TM_USE_DML=0 改用 CPU 后端后重启软件（会慢一些）。\n原始报错：{error}
msg.sts.skipUnsupportedBackend | 跳过 {name}：显卡后端（DirectML）不支持这一步用到的算子，没法在显卡上完成转换。\n可以在系统环境变量里设 TM_USE_DML=0 改用 CPU 后端后重启软件（会慢一些）。\n原始报错：{error}
msg.sts.modelLoadFailed | 音色模型加载失败（{path}）：{error}
msg.sts.skipModelLoadFailed | 跳过 {name}：音色模型加载失败（{path}）：{error}
msg.sts.modelLoadOom | 音色模型加载失败（{path}）：显存不够（CUDA OOM）。常见原因：实时变声还在跑、音频太长、或显卡显存较小（如 3GB）。\n请先在主界面停止变声，关闭其他占 GPU 的程序后重试；仍失败可把音高算法改成 harvest 或 pm（更省显存），或把长音频切短再转。
msg.sts.skipModelLoadOom | 跳过 {name}：音色模型加载失败（{path}）：显存不够（CUDA OOM）。常见原因：实时变声还在跑、音频太长、或显卡显存较小（如 3GB）。\n请先在主界面停止变声，关闭其他占 GPU 的程序后重试；仍失败可把音高算法改成 harvest 或 pm（更省显存），或把长音频切短再转。
msg.sts.modelLoadBackend | 音色模型加载失败（{path}）：显卡后端（DirectML）不支持这一步用到的算子，没法在显卡上完成转换。\n可以在系统环境变量里设 TM_USE_DML=0 改用 CPU 后端后重启软件（会慢一些）。\n原始报错：{error}
msg.sts.skipModelLoadBackend | 跳过 {name}：音色模型加载失败（{path}）：显卡后端（DirectML）不支持这一步用到的算子，没法在显卡上完成转换。\n可以在系统环境变量里设 TM_USE_DML=0 改用 CPU 后端后重启软件（会慢一些）。\n原始报错：{error}
msg.sts.skipDetail | 跳过 {name}：{reason}
msg.sts.hotEmptyFields | 输入 / 输出目录不能为空
msg.sts.outputDirFailed | 输出目录建不了：{error}
msg.sts.reuseModelFailed | 复用实时模型失败：{error}
msg.sts.noResidentModel | 实时引擎里没有可用的模型
msg.sts.cancelled | 已取消
msg.vc.modelApplyMissing | 音色文件不在了，仍在用上一个音色
msg.vc.modelApplyFailed | 换模型失败，仍在用上一个音色
msg.sts.reuseModelOom | 复用实时模型失败：显存不够（CUDA OOM）。常见原因：实时变声还在跑、音频太长、或显卡显存较小（如 3GB）。\n请先在主界面停止变声，关闭其他占 GPU 的程序后重试；仍失败可把音高算法改成 harvest 或 pm（更省显存），或把长音频切短再转。
msg.sts.reuseModelBackend | 复用实时模型失败：显卡后端（DirectML）不支持这一步用到的算子，没法在显卡上完成转换。\n可以在系统环境变量里设 TM_USE_DML=0 改用 CPU 后端后重启软件（会慢一些）。\n原始报错：{error}

