# RVC Fabric 发版

整体流程和两款 Fabric 共用的地址见官网仓库 `docs/fabric-release-v1.md`。本文写 RVC Fabric 的具体操作。

## 1. 准备版本

将 `app/package.json`、`app/src-tauri/Cargo.toml`、`app/src-tauri/tauri.conf.json`、`scripts/installer/RVC_Fabric_Setup.iss` 及 `scripts/shell_version.py` 同步到新版本，同时更新 npm 和 Cargo 锁文件中的应用版本。在 `docs/releases/X.Y.Z.md` 写用户能看到的变化，每行一条。运行 `python -m unittest tests.test_version_sync` 后推送 `tm-release`。

## 2. 构建安装包

打开 [Build RVC Fabric](https://github.com/Turing-Mirror/RVC-Fabric/actions/workflows/windows-release.yml)，点 **Run workflow**，选择 `tm-release`，勾选 **Prepare release**。Actions 用项目私钥签名，并用客户端内置的公钥验证，然后在 [Releases](https://github.com/Turing-Mirror/RVC-Fabric/releases) 生成本版草稿。附件应有 `RVC-Fabric-Setup-X.Y.Z.exe`、同名的 `.sig`、`.sha256` 和 `updater.json`。

只想试装时取消勾选 **Prepare release**，在本次运行的 **Artifacts** 下载 **RVC Fabric Setup x64**。

签名用的 GitHub Secrets 在 RVC Fabric 仓库的 `release` 环境中。保管好私钥及其密码。

安装包和 GUI 补丁现在都必须同时具有文件签名和发布清单签名。CI 使用同一组 `TAURI_SIGNING_PRIVATE_KEY`、`TAURI_SIGNING_PRIVATE_KEY_PASSWORD`，通过 `scripts/sign_release.mjs` 调用 `tauri signer sign` 两次。脚本会用 `tauri.conf.json` 内的 updater 公钥复验，不输出私钥。

每个文件还会生成 `.manifest.json`、`.manifest.json.sig`、`.release.json`，与文件本身和 `.sig` 一起保留。清单固定绑定 `product=rvc-fabric`、`version`、`package_type`、`sha256`、`min_app_version`。`updater.json.release` 保留安装包的同一份发布信息；CNB 发布脚本会验证并传入 `app.gui`。新客户端拒绝没有这些签名的旧清单，因此必须同步更新官网和 CNB 清单，不能只替换下载文件。

## GUI 补丁签名

GUI 补丁只更新前端。Python、Rust、安全加载器或签名校验器的修改必须发布完整安装包。构建前端后，使用：

```powershell
python scripts/pack_gui_patch.py --version X.Y.Z --min-app-version A.B.C --out dist/RVC-Fabric-GUI-X.Y.Z.zip
```

脚本默认签名；`--defer-signing` 仅供 CI 的无密钥构建阶段使用，产物必须在受保护的 release job 完成签名后才能发布。CI 对安装包和补丁都执行签名与复验，并上传全部签名附件。手动签名或复验使用：

```powershell
node scripts/sign_release.mjs sign dist/RVC-Fabric-GUI-X.Y.Z.zip X.Y.Z gui_patch A.B.C
node scripts/sign_release.mjs verify dist/RVC-Fabric-GUI-X.Y.Z.zip
```

将 `.release.json` 的 `version`、`package_type`、`min_app_version`、`sha256`、`signature`、`signed_manifest`、`manifest_signature` 原样放入清单的 `app.gui`，另填下载 `url`。不要重新格式化 `signed_manifest` 字符串。`build_catalog.py` 会保留签名字段。`min_app_version` 是补丁所需的最低 Rust 外壳版本，不能依赖未签名的 feed 覆盖它。

客户端在检查更新和安装时验证清单签名，在解压前验证文件签名；已安装补丁的认证版本保存在 `frontend/release-auth.json`。版本必须高于当前外壳及已认证界面的有效版本。安装包的最低外壳版本由 CI 的 `FULL_PACKAGE_MIN_APP_VERSION` 配置，默认 `0.0.0`，允许旧客户端升级完整安装包；GUI 补丁默认要求当前构建的外壳版本。

本轮安全修复不执行上述发布命令。发布者还须验证各 Runtime 中的 PyTorch 支持受限加载及 `torch.serialization.add_safe_globals`；旧 Runtime 或依赖可执行 pickle 的模型将被拒绝。不得恢复不受限加载以绕过兼容问题。

## 3. 公开 GitHub Release

确认更新说明后，在草稿里点 **Publish release**。

## 4. 发布到 Cloudflare、ModelScope 与 CNB 清单仓

在源码根目录运行：

```powershell
python scripts/cnb_release.py --publish
```

版本号默认读取 `app/package.json`，也可以用 `--version` 指定。脚本核对已公开 GitHub Release 的签名与 SHA-256，把版本化安装包和固定名 `RVC_Fabric_Setup.exe` 上传到 Cloudflare R2 的 `trm-releases/rvc-fabric/`。两份 CDN 下载均通过 SHA-256 与大小检查后，删除同前缀中的旧版本化安装包。安装包清单使用 `https://cdn.turingmirror.com/f/rvc-fabric/` 下的版本化地址。

随后将版本化安装包上传至 ModelScope 仓库 `Kara251/kara-rvc-model` 的 `fabric/setup/`，核对 SHA-256 与大小后，将固定提交的下载地址写入 `updater.json` 的 `urls`，置于 CDN 地址之后。1.8.2 之后的客户端在 CDN 下载失败时按 `urls` 顺序改用 ModelScope；检查更新时若无法访问官网，则改读 CNB 发布仓的 `index.json` 与 `updater.json`。

清单源、index、更新日志和 updater 仍提交并推送 CNB 发布仓。省略 `--publish` 只在临时目录演练；同版本重跑可迁移地址，不重复写入更新日志。

需要 Python 3.11 或更高版本、PyYAML、Node.js、Git、GitHub CLI、CNB CLI、Wrangler 和 ms-hub。CNB Git 推送继续使用 CNB CLI 的凭据；R2 复用 Wrangler 登录或 Cloudflare 环境变量；ModelScope 复用 `ms-hub login` 保存的登录，也可用 `TRM_MS_HUB` 指定 CLI。多个 Cloudflare 账户时设置 `CLOUDFLARE_ACCOUNT_ID`，也可用 `TRM_WRANGLER` 指定 CLI。中途断线可以重复运行。

使用 `scripts/publish_asset.py` 或 `scripts/upload_all.ps1` 前，由维护者在当前终端设置 `CNB_TOKEN`。这两个脚本只读取该环境变量，不自动查找本机凭据。PowerShell 示例中的占位符应替换为维护者自己的值，不要写入仓库：

```powershell
$env:CNB_TOKEN = '<token>'
```

POSIX 终端使用 `export CNB_TOKEN='<token>'`。运行日志与报告不得包含实际令牌。

## 5. 同步官网

在官网仓库运行 `npm run sync:releases -- rvc-fabric X.Y.Z`，构建后推送 `main`，Cloudflare Pages 自动部署。部署完成后确认 `https://www.turingmirror.com/releases/rvc-fabric/updater.json` 是新版本，下载按钮拿到的也是新版安装包。

## 社区公告和图片

在官网仓库编辑 `public/releases/rvc-fabric/plaza.json`，将配图放在同目录的 `images/` 下。公告里填 `images/文件名.webp` 即可。运行 `npm run build` 后，把改过的源文件和对应的 `dist/` 文件一起推送到 `main`。
