# 任务卡：LAN Control 后端（Neptune 分支）

## 背景

方案：`docs/lan-control-v1.md`（已定稿，各方推荐项均已采纳）。共用模块：`F:\Dev\Turing-Mirror\trm-app-protocol` 的 `lan` 与 `lan-tls` 功能（任务卡 `trm-app-protocol/docs/codex/lan-v1.md`；开发期用本地路径依赖，发版前改回 git 依赖）。

本卡只做电脑端（Rust 外壳与 Python 引擎）。手机 App 与桌面界面另行安排；需要它们配合的地方写进完成说明。

## 要做的事

### 1. 用共用模块替换配对

- `app/src-tauri/src/mobile/pairing.rs` 改为基于 `trm_app_protocol::lan`（邀请、设备凭据、撤销事件、限速）。现有 `User_Data/mobile/pairing.json` 的设备与实例编号要迁移过去，已配对的手机不需要重新配对。
- 邀请同时提供二维码票据与六位码（供其他工具在无摄像头时使用）。二维码载荷保持现有 `rvc-fabric-pairing` 格式，`version` 升为 2，新增 `fingerprint`（CA 公钥 SPKI 的 SHA-256，base64）和 `tls: true`；旧版 App 读到 version 2 会拒绝，这是预期行为（同步发新版 App）。

### 2. 控制租约与公共方法

- 用 `lan::lease` 管理控制权。电脑本机界面的写操作始终允许，并在远端持有租约时撤销它、广播 `control.lost`。
- 把开始、停止、换音色、改参数、切换输入、设置路由抽成公共方法（一处实现），桌面 Tauri 命令、手机 `/v1/ws` 旧消息、新的 `/v1/rpc` 都调用它。
- 删除 `desktop_busy` 判断，改为：没有控制权 `control_required` / `control_busy`；引擎被文件转换占用、设备未就绪、正在切换输入时返回具体资源冲突；电脑麦克风正常变声时，持有租约的设备可以换音色和改支持热更新的参数。
- `phone_status` 只报告状态，不再切换输入来源。遥控断线不停止电脑上的变声；手机作为输入断线时停止手机这一路。

### 3. `/v1/rpc`

JSON-RPC 2.0，同一端口（8787），与手机共用配对和撤销。方法：

| 方法 | 说明 |
| --- | --- |
| `control.acquire` `{ takeover?: bool }` / `control.renew` / `control.release` | 租约。返回 `{ holder, mine, lease, generation, expiresAt }`。 |
| `rvc.session.get` | 完整状态快照（方案「状态模型」一节）。 |
| `rvc.session.start` / `rvc.session.stop` | 开始、停止变声。 |
| `rvc.route.set` `{ input, outputs }` | 一次提交完整路由，返回实际生效结果。 |
| `rvc.voice.select` `{ id }`、`rvc.preset.select` `{ id }` | 换音色、预设。 |
| `rvc.settings.update` `{ patch }` | 只接受白名单参数（音高、增益、降噪、响应阈值等，列出）。 |
| `rvc.catalog` | 音色与预设列表（只给编号和展示数据）。 |

写方法要求 `lease` 与 `generation` 匹配，带 `requestId` 去重、`expectedRevision` 防覆盖。通知：`rvc.session.changed`、`rvc.route.changed`、`control.changed`、`control.lost`、`server.stopping`。不开放 `ui.invoke`、本机路径、退出程序。

### 4. 输出分发与手机监听下行

- 引擎（`gui_v1.py` 的 `_commit_output` 一带）：RVC、DSP、静音三个分支的输出统一进入输出分发；每个去向独立的有界队列与格式转换，慢的去向丢帧而不阻塞推理和本机播放。PCM 桥不再要求先打开电脑播放设备。
- 电脑麦克风作为输入时，最终混音（含插播）可下行到任意已连接且启用了耳机监听或应用注入的手机；可同时多部。
- `/v1/ws` 音频帧：新版帧头含流编号、代次、序号、采样时间；通过 `stream.attach` 协商版本，旧版原始 PCM 帧保留给旧客户端，二者不混读。
- 某个去向失效只影响该去向，输入来源不自动改变。

### 5. TLS

- 用 `lan::tls` 生成并持久化实例 CA（`User_Data/mobile/` 下），8787 改为 HTTPS/WSS。叶证书包含当前所有已绑定地址。
- 首版保留 HTTP 回退开关（默认关闭，仅供调试与旧工具），写进设置文件，界面不暴露。

### 6. 防火墙与设备管理

- 首次开启时检查 Windows 防火墙「专用网络」规则，缺失时返回可读提示，不自动修改。
- 桌面 Tauri 命令：设备列表（含在线状态、种类、最后在线）、撤销、重命名、当前控制权、本机收回。界面由 Claude 做。

## 测试

- 单元测试：配对迁移、租约与公共方法的权限判断、`desktop_busy` 移除后的各冲突返回、路由提交的原子性、新旧音频帧协商。
- 引擎测试：输出分发在去向阻塞时不阻塞推理（模拟慢接收端），三个输出分支都进入分发。
- 集成测试：起服务，「配对、取租约、电脑麦克风开始、换音色、设置路由加手机监听、收到下行帧、另一设备接管、原设备收到 control.lost、撤销后断开」。
- `cargo test`、`cargo clippy --all-targets -- -D warnings`、Python 相关测试通过。

## 不做的事

- 不改界面、文案和手机 App（Kotlin），不提交、不推送。完成后在本卡末尾写「完成说明」：改了哪些模块、对 App 与界面的接口要求、测试结果。

## 完成说明

2026-12-01，Neptune 分支。LAN 后端功能已实现；严格 Clippy 尚未通过，因此尚未满足本卡「全部检查通过」的验收条件。未修改前端界面、产品文案或 Kotlin，未提交、未推送。

### 实现范围

- `Cargo.toml`、`Cargo.lock` 使用 `../../../trm-app-protocol` 本地路径，运行依赖开启 `lan`、`lan-tls`，构建依赖保留 `codegen`。共用仓库已核对为 `93459a6`，未修改它。Cargo 构建目录为项目内 `app/src-tauri/target/lan-v1`，新增 LAN 测试数据位于 `app/src-tauri/target/lan-tests`，均已被 Git 忽略。
- `mobile/pairing.rs` 接入共用邀请、六位码、设备凭据、撤销事件与限速；原设备编号、实例编号、凭据摘要原位迁移。二维码保持原载荷类型并升级为 v2，携带 CA SPKI 指纹和 `tls: true`。
- `mobile/control.rs`、`rpc.rs`、`backend.rs` 与 `lib.rs` 共用业务执行入口，使用设备加会话身份的单写租约、本机优先撤销、请求去重和版本检查；支持完整路由提交、参数白名单及要求的 JSON-RPC 方法和通知。撤销会使排队请求重新验证身份并关闭该设备连接。`phone_status` 不选择输入，控制断线不停止电脑输入，输入手机的最后一条音频连接断开才停止该输入。
- `mobile/gateway.rs` 默认提供 HTTPS/WSS，使用持久化实例 CA，证书包含实际绑定地址；保留显式 `allowHttp` 调试配置。`mobile/firewall.rs` 仅读取专用网络入站规则并返回提示。桌面命令增加设备列表、重命名、撤销、收回控制权和完整 `session` 快照。
- `gui_v1.py`、`tools/dsp_worker.py`、`tools/output_distribution.py` 将 RVC、DSP、静音输出统一接入独立、有界的去向队列；慢去向丢帧，格式转换在各去向执行。`audio_distribution.rs`、`audio_bus.rs`、`audio_voice.rs` 提供无播放设备依赖的软件混音及最终混音下行，包含电脑端插播。完整路由接管后释放原有重复监听，各去向失效不自动切换输入。
- `mobile/stream.rs` 实现协商的 v1 原始 PCM 与 v2 40 字节帧头，携带流编号、音频代次、序号、采样时间，拒绝旧代次和重复帧。支持多部手机同时接收。

### App 与桌面界面接入

完整契约见 [LAN Control 后端接口 v1](../lan-control-backend-v1.md)，包括 JSON 示例、参数白名单、错误码、帧头偏移和桌面调用方式。

- App 接受 v2 配对载荷，固定实例 CA 公钥指纹，并对配对、RPC、音频和文件接口共用 TLS 校验；指纹不符不得降级。
- 控制连接使用 `/v1/rpc`，先申请租约，每次写入携带 `lease`、`generation`、`requestId`、`expectedRevision`，按服务器给出的间隔续期，处理接管与 `control.lost`。
- 音频连接使用 `/v1/ws` 和 `stream.attach`，按快照更新音频代次；分别上报麦克风、监听、注入就绪状态。每部手机接收一份最终混音，由 App 按路由分别应用监听、注入的启用状态和增益。只接收时不启动录音。
- 桌面复用 `mobile_pairing`、`mobile_status`、`mobile_action`；`mobile_status.session` 是完整快照。设备管理和控制权界面仍需另外接入，本次未改界面。

### 验证结果

- `cargo test --manifest-path app/src-tauri/Cargo.toml -j 4`：574 项通过，0 项失败；库内 4 项及独立实时下载验收 1 项按既有配置忽略。
- 真实 HTTPS/WSS 集成测试通过：配对两部设备、只读/写入权限、租约竞争、模拟电脑输入开始、换音色与请求重放、无效路由不提交、两部手机分别接收 v1/v2 下行、远端接管、旧租约拒绝、本机收回、撤销后断开及 HTTP 401。网络、CA、凭据和帧真实运行；引擎使用注入模拟实现，不占用真实麦克风和 GPU。
- 收尾时额外运行 `cargo test --manifest-path app/src-tauri/Cargo.toml --lib mobile:: -j 4`，8 项全部通过；包含同一设备的另一连接不能借用租约持有者会话的集成断言。
- 配对迁移、凭据撤销、资源冲突、序号/代次检查及无播放设备下麦克风加插播混音测试通过。
- `python -X utf8 -m unittest tests.test_output_distribution tests.test_audio_pcm_bridge tests.test_mobile_audio tests.test_worker_features tests.test_audio_io_ring tests.test_audio_coexistence tests.test_audio_backend`：28 项通过；相关 Python 文件语法检查通过。修正了既有 worker 单测夹具遗漏的模型锁初始化。
- `cargo clippy --manifest-path app/src-tauri/Cargo.toml --all-targets -j 4 -- -D warnings`：未通过。现有诊断封装的 `result_large_err`、共享模块生成代码的重复转换和 `unit_arg`，以及其他既有模块的风格告警仍会被提升为错误；本次没有通过全局禁用告警来绕过检查。
- 额外执行 `test_audio_*.py` 的 25 项测试时，24 项通过，1 项既有界面文本断言失败：`test_audio_tools_payload.AudioToolsPayload.test_download_is_offered_not_silent` 仍要求 `onDone` 内直接出现 `promptAudioTools`，而当前界面通过 `finishProvision` 调用。对应前端与该测试未修改。
- `git diff --check` 通过。日志保存在 `app/src-tauri/target/lan-test-v1.log`、`lan-final-tests.log`、`lan-clippy-v1.log`、`lan-python.log` 和 `lan-python-audio.log`。构建期间遇到 Windows DLL/rustdoc 文件占用，相关命令已重试；未改用系统临时构建目录。

尚未进行 Android 真机、Root/Shizuku 注入、实际麦克风和 GPU 变声、听感及跨设备端到端延迟验收；这些仍需 App 与桌面界面接入后联调。
