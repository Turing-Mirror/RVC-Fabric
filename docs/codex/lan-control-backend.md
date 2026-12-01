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
