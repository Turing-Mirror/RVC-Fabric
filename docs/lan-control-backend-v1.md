# LAN Control 后端接口 v1

实现对应 `docs/codex/lan-control-backend.md`。桌面界面和 Android App 需要按本接口接入；本次不修改它们。

## 传输与身份

- 默认关闭监听，由本机 `mobile_pairing({ host })` 开启所选网卡。默认端口 8787，端口占用返回错误。
- 默认 HTTPS/WSS。实例 CA 和叶证书保存在 `User_Data/mobile/tls-identity.json`；证书包含实际监听 IP。
- `POST /v1/pair` 接受 `{ ticket, device_id, name, kind? }` 或 `{ code, device_id, name, kind? }`。`kind` 为 `app`、`tool`、`browser`，默认 `app`。票据与六位码共享一次性有效期、失败次数和来源 IP 限速。
- 配对返回的 `token` 用于后续所有 HTTP 和 WebSocket 请求的 `Authorization: Bearer <token>`。凭据仅保存摘要；原 `pairing.json` 原位迁移，实例编号、设备编号和原凭据继续有效。
- 二维码保持 `rvcfabric://pair?data=...`，载荷 `kind=rvc-fabric-pairing`、`version=2`、`tls=true`，增加 CA 公钥 SPKI SHA-256 的标准 base64 `fingerprint`。App 必须固定该实例 CA，继续校验 IP SAN、证书链和有效期；指纹不匹配不得回退 HTTP。
- `User_Data/mobile/lan-settings.json` 支持 `port`（8787）、`allowHttp`（false）、`leaseTtlMs`（30000）、`renewIntervalMs`（10000）。显式开启 `allowHttp` 时，该监听器改用明文 HTTP/WS，仅供调试工具；它不是 TLS 校验失败后的自动降级。设置在下一次启动服务时读取，界面不增加开关。
- 浏览器类型设备及带 Origin 的请求执行同源检查。本版入口采用 Bearer，不提供 Cookie 登录或 URL 凭据；浏览器工具需由自己的后端代理连接。

## 控制 WebSocket

连接 `/v1/rpc` 后先接收以下通知；支持 JSON-RPC 单个请求、通知和批量请求：

```json
{"jsonrpc":"2.0","method":"session.ready","params":{"sessionId":"...","bootId":"...","renewIntervalMs":10000}}
```

每条连接拥有独立控制会话。调用 `control.acquire`，参数 `{ takeover?: true }`。返回 `{ holder, mine, lease, generation, expiresAt }`；`holder` 使用 `device_id`、`session_id` 字段，时间为 Unix 毫秒。`control.renew` 和 `control.release` 传入 `lease`、`generation`。续期可以在引擎冷启动期间执行。

所有 RVC 写方法的参数还需要：

```json
{"lease":"...","generation":1,"requestId":"unique-operation-id","expectedRevision":0}
```

`requestId` 在控制会话内去重，相同编号不同内容返回 `request_id_conflict`。使用最近快照的 `revision`；冲突后重新读取，不能直接覆盖。成功写入返回完整快照。只读方法不需要租约。

| 方法 | 业务参数 |
| --- | --- |
| `rvc.session.get` | 无 |
| `rvc.session.start`、`rvc.session.stop` | 无 |
| `rvc.voice.select` | `id`，来自音色目录 |
| `rvc.preset.select` | 当前音色的预设 `id` |
| `rvc.settings.update` | `patch` |
| `rvc.route.set` | `input`、完整 `outputs` 数组 |
| `rvc.catalog` | 无；返回 `voices`（音色及预设）、`inputs`、`outputs`（端点编号和展示名称）、`clips`（音频库条目） |
| `rvc.clip.play` | `id`，来自 `clips`；从条目裁剪起点播放，再次播放同一条目会重新开始 |
| `rvc.clip.control` | `id`、`action`、`value`；见下表 |

插播操作复用旧 `play`／`clip` 的实现，必须在持有租约的 `/v1/rpc` 连接发送，携带与其他写操作相同的四个校验字段。成功返回完整快照，顶层 `tracks` 为当前播放状态数组。`clips` 只包含条目元数据，不包含本机文件路径；条目字段为 `id`、`asset_id`、`name`、`number`、`start`、`end`、`volume`、`looped`。`tracks` 包含 `id`、`name`、`paused`、`pos`（48 kHz 样本位置）、`position` 和 `duration`（秒）、`gain`、`loop`。

| `rvc.clip.control` 的 `action` | 参数 |
| --- | --- |
| `pause` | `id`、布尔 `value`；`false` 恢复播放 |
| `stop` | `id`；停止该条目，已停止时保持停止 |
| `stop_all` | 无需 `id` 或 `value`；停止全部插播 |
| `loop` | `id`、布尔 `value` |
| `gain` | `id`、数值 `value`，范围 0 至 2 |
| `seek` | `id`、非负数值 `value`，单位为 48 kHz 样本；沿用旧协议，并保留暂停、增益和循环状态 |

目录与快照无需控制权。未知条目返回 `unknown_clip`，操作不存在的播放轨道返回 `unknown_track`（`stop` 除外），超过十六路返回 `clip_limit`，非法动作或参数返回 `invalid_setting`。状态变更仍通过 `rvc.session.changed` 推送。

支持的参数白名单：

| 键 | 范围 |
| --- | --- |
| `pitch` | -24 至 24，四舍五入为整数 |
| `formant` | -2 至 2 |
| `in_gain_db` | -12 至 24 |
| `out_gain_db` | -30 至 12 |
| `index_rate`、`rms_mix_rate` | 0 至 1 |
| `threhold` | -60 至 0，沿用引擎原拼写 |
| `I_noise_reduce`、`O_noise_reduce`、`f0_repair` | 布尔值 |

不接受本机路径、任意 Tauri 命令、退出程序或非白名单参数。错误使用 JSON-RPC `error.message` 的稳定代码，例如 `control_required`、`control_busy`、`control_lost`、`revision_conflict`、`conversion_busy`、`input_switching`、`device_not_ready`。原 `desktop_busy` 已删除。文件转换接口保留设备归属校验；实时引擎被占用时返回 `engine_in_use`。

通知为 `rvc.session.changed`、`rvc.route.changed`、`control.changed`、定向 `control.lost` 和 `server.stopping`。本机写操作收回远端租约。控制连接断开或租约到期不停止电脑输入；实际输入手机的音频连接断开时停止该输入，保留所选来源。

## 路由和状态

```json
{
  "input":{"kind":"computer","endpointId":"catalog-input-id"},
  "outputs":[
    {"kind":"computer","endpointId":"catalog-output-id","enabled":true,"gain":1.0},
    {"kind":"monitor","endpointId":"headphones-id","enabled":false,"gain":1.0},
    {"kind":"mobileMonitor","deviceId":"phone-id","enabled":true,"gain":1.0},
    {"kind":"mobileInject","deviceId":"phone-id","enabled":false,"gain":1.0}
  ]
}
```

手机输入使用 `{ kind:"mobile", deviceId:"..." }`。电脑输入空 `endpointId` 表示沿用当前配置。每种电脑输出最多一个端点；每台手机可同时开启监听与注入。增益为 0 至 2，默认 1。新路由先解析并准备所有电脑输出，失败保留原路由。输出故障只反映为不可用，不自动切换输入。

快照包含 `engine`、`route`、`devices`、`control`、`bootId`、`revision`、`streamId` 和音频 `generation`。输出带 `available`；设备带种类、在线状态、最后在线时间及会话能力。音频代次与控制租约代次是不同字段，不得混用。

## 音频 WebSocket

`/v1/ws` 使用同一 Bearer。握手：

```json
{"type":"stream.attach","version":2}
```

服务器返回 `stream.attached`，包含 `version`、`streamId`、`generation`、`sampleRate=48000`、`frameSamples=960`。

`phone_status` 只更新 `microphone_ready`、`monitor_ready`、`injection_ready`，不选择输入。只接收时 App 不得启动录音；监听和注入由 App 分别管理。每台手机只下行一份最终混音，App 按路由分别应用监听与注入的启用状态和增益。

V2 二进制帧采用 40 字节头加 1920 字节 PCM16 小端单声道：

| 偏移 | 内容 |
| --- | --- |
| 0 | ASCII `RVCA`，4 字节 |
| 4 | 版本 2，后接 3 个零字节 |
| 8 | 流编号，u64 大端 |
| 16 | 音频代次，u64 大端 |
| 24 | 序号，u64 大端 |
| 32 | 混音采样时间，Unix 微秒，u64 大端 |
| 40 | 960 个 PCM16 小端样本 |

客户端按快照或流握手更新代次，丢弃过期流与帧；新代次的序号可从零重新开始。服务器拒绝错误长度、错误流、旧代次和重复序号。协商 `version=1` 或旧客户端未协商时使用原始 1920 字节 PCM；V1 与 V2 不混读。

旧控制消息仍使用相同业务实现，必须在其自身 `/v1/ws` 连接上取得租约，并携带 `requestId`、`expectedRevision`。租约绑定实际连接的控制会话，不能通过消息字段借用其他连接的会话；同一设备的其他连接仍是查看者。新版 App 的业务控制统一在持有租约的 `/v1/rpc` 连接发送。

## 桌面接入

保留现有命令名称与界面：

- `mobile_pairing({ host? })`：二维码、六位码、指纹、监听地址与防火墙提示 `firewallWarning`。
- `mobile_status()`：设备列表、在线会话、种类、最后在线时间、当前控制权、输出设备及完整状态快照 `session`。`mobile-changed` 事件后可重新读取。
- `mobile_action({ action:{ type:"rename", id, name } })`：重命名。
- `mobile_action({ action:{ type:"revoke", id } })`：撤销凭据并断开该设备全部连接。
- `mobile_action({ action:{ type:"reclaim" } })`：本机收回控制权。
- `mobile_action({ action:{ type:"route", route:{ input, outputs } } })`：本机提交完整路由。
- 现有开始、停止、选择音色、参数和预设命令通过共用执行入口收回远端控制权。

防火墙只检查专用网络入站规则并返回提示，不添加规则、不提权修改系统设置。

## 验证边界

网络集成测试使用实际 HTTPS/WSS、实例 CA、配对凭据、租约与音频帧，注入模拟引擎以避免占用真实麦克风和 GPU。Python 测试执行真实分发器并模拟阻塞去向。它们不等同于 Android 真机、Root/Shizuku 注入、听感或真实局域网延迟验收。

最终执行命令和结果见任务卡末尾「完成说明」。TLS 服务适配采用 [axum-server 官方文档](https://docs.rs/axum-server/0.8.0/axum_server/) 所述配置入口；凭据和证书语义以共用模块 `docs/lan-v1.md` 为准。
