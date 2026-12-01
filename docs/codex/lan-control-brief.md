# 讨论：LAN Control（局域网远程控制）

请以产品和架构角度讨论，只读，不改任何文件。工作目录是 F:\Dev\Turing-Mirror，下面的仓库都在里面。

## 用户的说法

「RVC Fabric 是依托于 Mobile App 的，而 GPT-SoVITS Fabric 貌似没必要。」要一份 LAN Control 方案。

## 已有的东西（请自己读代码核实）

1. RVC Fabric 手机配对（`RVC-Fabric/docs/mobile-v1.md`，代码 `app/src-tauri/src/mobile.rs`、`mobile/`、`tools/mobile_audio.py`、`app/src/.../MobileSection.tsx`、`useMobile.ts`）：二维码一次性票据、设备凭据、Bearer、只监听用户选的单一网卡、端口 8787；路由 `/v1/pair`、`/v1/health`、`/v1/ws`、`/v1/uploads`、`/v1/jobs`、`/v1/files`。手机可以选音色、开关变声、预设、录音转换、插播；手机麦克风 48 kHz PCM 进 worker；可切回电脑输入。
2. 手机 App：`RVC-Fabric-Mobile`（`docs/mobile-v4.md`，Android）。
3. `trm-app-protocol`：只监听 127.0.0.1 的 JSON-RPC + Bearer + MCP 桥，RVC 和 GSV 的桌面命令由 codegen 生成适配（`docs/protocol-v1.md`、`docs/hosting-v1.md`）。
4. GSV：OpenAI 兼容语音接口只监听 127.0.0.1（`GPT-SoVITS-Fabric/docs/api-v1.md`）。
5. 被关闭的 PR：GPT-SoVITS-Fabric #3「Add an opt-in LAN web preview」，用 Python 另写一套后台，把整个网页界面开到局域网（`gh pr view 3 --repo Turing-Mirror/GPT-SoVITS-Fabric`）。我们关闭的理由：重复实现已有后台；要从源码构建、不在安装包里；局域网无身份验证。回复里承诺「后续在桌面软件现有的后台上提供远程使用」。

## 请回答

1. LAN Control 对 RVC Fabric 合理的定义和范围：在已有手机配对协议上，补哪些「控制」能力（例如手机只当遥控器、用电脑麦克风时切音色/预设/音高/开关变声、查看状态）？哪些已经有了、哪些缺？列出具体的消息或接口。
2. 是否应该把 `trm-app-protocol` 的 JSON-RPC 经配对凭据开放到局域网，让其他电脑或工具（不只是手机 App）也能控制？与手机协议合并还是分开？利弊。
3. GSV 需不需要 LAN Control：它没有实时音频，主要是合成与训练。对比两种做法：完全不做；只把已有 OpenAI 兼容接口按配对凭据开放到局域网（让同网的其他电脑、手机调用）。PR #3 作者想要的是什么（读 PR 描述），哪种最省事又能满足。
4. 安全与默认值：默认关闭、只绑单网卡、凭据、撤销、Windows 防火墙提示、速率限制、不开放任意路径。
5. 需要用户拍板的问题，列成清单（每个一句话，附你的推荐）。

输出：先写事实（附文件路径和行号），再写方案。不要重复，不要绕圈。
