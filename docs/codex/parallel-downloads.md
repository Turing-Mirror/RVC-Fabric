# 任务卡：资源下载逐项取消、引擎资源可取消（后端与任务状态）

## 背景

RVC Fabric 的附加资源下载已经按 key 记录（`extra_assets.rs` 的 `BUSY` 集合与 `CANCELS` 表），可以同时下载多项，但：

- `extra_cancel` 命令没有参数，`extra_assets::cancel()` 会取消全部下载；
- 引擎资源补全（`lib.rs` 的 `assets_ensure_engine_core`）的取消标志是局部变量，界面无法取消；`app/src/lib/extraJobs.ts` 在引擎资源补全时拒绝所有附加资源下载，反之亦然。

目标：每一项下载单独取消；引擎资源补全可以取消，并在没有文件冲突时与附加资源同时进行。界面（下载列表、按钮）由 Claude 做，**你只做下面列出的文件**。

当前分支 `tm-release`。不要提交，不要切换分支。

## 要做的事

1. `app/src-tauri/src/extra_assets.rs`：`cancel(key: Option<&str>)`，给定 key 只取消这一项，`None` 取消全部。检查两个不同 key 是否可能写同一个落地文件（判定方式与卸载时判定共用文件一致）；会冲突时，后开始的那项返回「正在下载」错误。
2. `app/src-tauri/src/lib.rs`：`extra_cancel` 接受可选参数 `key: Option<String>`；引擎资源补全的取消标志改为模块级可访问，新增命令 `assets_cancel_engine_core` 并注册；同一时间只允许一个引擎资源补全。取消后的错误按现有取消文本处理（与附加资源一致）。
3. 检查引擎资源（`engine_assets.rs`）与附加资源之间是否会写同一个文件或共用全局锁（包括 `download.rs` 的全局状态）。没有冲突就允许同时进行；有冲突就只在冲突时拒绝，并在完成说明里写清楚。
4. `app/src/lib/extraJobs.ts`：去掉引擎资源与附加资源互相阻塞的判断，增加任务列表：

```ts
export type DownloadJob = {
  id: string;                 // "extra:<key>" | "core"
  kind: "extra" | "core";
  key?: string;
  label: string;              // 调用方传入的显示名称
  phase: "run" | "cancelling" | "done" | "error" | "cancelled";
  done?: number;
  total?: number;
  percent?: number;           // 0-100，可计算时给出
  message?: string;
  error?: string;             // 失败时的诊断文本（与现在 msg 的格式一致）
  startedAt: number;
};
```

   - 快照新增 `jobs: DownloadJob[]`（按开始时间排序；结束的任务保留到 `dismissJob(id)` 或 `dismissFinished()`）。现有字段含义不变，供现有组件继续使用。
   - 函数：`startExtraDownload(key, label?)`、`cancelExtraDownload(key)`、`startEngineCoreDownload(label?)`、`cancelEngineCoreDownload()`、`dismissJob(id)`、`dismissFinished()`。
   - 取消成功的任务 phase 为 `cancelled`，不计为错误。
   - 更新或新增 `extraJobs` 的测试：两项同时进行、单项取消不影响另一项、取消不算错误、dismiss。

## 不做的事

- 不改 `components/`、`pages/`、翻译文件（如必须新增 Rust 侧文案，在完成说明里列出 key 和中文）。
- 不改角色包或音色下载（`storeJobs.ts`）。
- 不提交。

## 完成标准

- `cargo test`（`app/src-tauri`）中相关测试通过，新增测试覆盖按 key 取消只影响该 key、冲突文件拒绝并行。
- `npx vitest run src/lib` 与 `npx tsc --noEmit -p .` 通过。
- 在本文件末尾追加「完成说明」。

## 完成说明

已在 `tm-release` 完成，未切换分支，未提交或推送。

### 实现与接口

- `extra_assets.rs`：`cancel(Some(key))` 仅取消指定附加资源；`cancel(None)` 保留取消全部附加资源的兼容行为，不影响引擎任务。key、取消标志和文件占用统一登记并随任务退出释放，重试使用新的取消标志。
- `lib.rs`：`extra_cancel(key: Option<String>)` 已接通；新增并注册无参数命令 `assets_cancel_engine_core`。引擎取消标志在模块级保存，后台任务排队前登记；已有引擎任务时，第二次补全请求直接返回现有忙碌错误。取消请求不会提前释放占用。
- `extraJobs.ts`：移除引擎与附加资源之间的整体互斥，增加 `DownloadJob`、快照 `jobs` 和 `getExtraJobs()`，并提供任务卡列出的六个开始、取消、清除函数。可传入显示名称；默认附加资源名称为 key，引擎名称复用 `extras.engineTitle`。
- `jobs` 按 `startedAt` 升序排列，记录独立进度和诊断文本。完成、失败、已取消任务保留到清除；运行中和正在取消的任务不能被清除。同一 id 再次启动时记录新一轮任务。原有 busy、进度、消息、错误标志和完成代次字段继续可用，其他调用方发出的引擎进度也继续进入 `coreProg`。
- 取消命令成功返回只表示请求已送达，任务先保持 `cancelling`；下载命令返回取消结果后进入 `cancelled`，不计为错误。下载先完成则保留 `done`，其他失败仍保留诊断错误；上一轮迟到的取消回复不会修改重试任务。

调用示例：`invoke("extra_cancel", { key })` 取消一项；省略 key 仍取消全部附加资源；`invoke("assets_cancel_engine_core")` 单独取消引擎补全。

### 文件冲突与并行检查

- 下载与卸载共用完整落地路径身份判定，Windows 下统一大小写；同名但不同目录的文件允许并行。附加资源在写入前一次性占用全部文件，冲突请求返回 `s.42b898eb36`。占用范围同时包含最终文件、外层 `.part`、下载器内部 `.part.part` 和 `.part.part.src`，避免临时文件与另一条资源的最终文件相撞。卸载也检查同一占用表。
- 当前内置清单的附加模型位于 `assets/pretrained_v2/` 和 `assets/pymss/`，与核心的 Hubert、RMVPE、根目录 ffmpeg/ffprobe 文件没有重叠，因此允许并行。引擎提前占用核心路径、旧包目录对应路径和压缩包缓存；解压前再按 ZIP 的实际文件成员补充占用，包内其他文件也会参与冲突检查。
- `engine_assets.rs` 原有旧包兼容逻辑可能整目录替换 `assets/`。本次将引擎路径收窄为逐个移动已知核心文件，保留其他模型及下载中的临时文件。原有 `PACK_LOCK` 仍用于引擎、audio-tools、VB-Cable 包之间的协调；附加资源不使用它，因此不会被整类阻塞。引擎等待这把锁时也会检查取消。
- 已检查 `download.rs`：共享状态是多线程 Tokio runtime 和错误分类正则缓存；取消标志、目标路径、续传文件及进度状态均属于单次请求，没有阻止无冲突任务并行的全局下载锁。本次未修改该文件。
- 网络下载沿用现有下载器的取消机制。清单请求、同步哈希校验和 ZIP 解压在步骤返回后检查取消，目录整理逐文件检查；这些同步步骤期间会暂时保持 `cancelling`。已完成文件不回滚，取消不会提前报告已停止。

### 验证结果

| 检查 | 结果 |
| --- | --- |
| `cargo test --lib extra_assets::tests`（`app/src-tauri`） | 24 项通过 |
| `cargo test --lib -- engine_assets::tests engine_core_download_tests download::tests`（`app/src-tauri`） | 43 项通过，1 项原有联网清单测试保持忽略 |
| `npx vitest run src/lib`（`app`） | 25 个文件、151 项测试通过，其中 `extraJobs.test.ts` 为 10 项 |
| `npx tsc --noEmit -p .`（`app`） | 通过 |
| `git diff --check` | 通过 |

新增或补充的 Rust 用例覆盖按 key 取消、全部取消不影响 core、共享最终路径拒绝并行、临时文件冲突、不同目录同名文件并行、Windows 大小写身份、core/extra 双向冲突、core 单任务及退出后重试、ZIP 实际成员冲突、旧包整理保留邻近模型、等待锁与解压前取消。前端用例覆盖并行、逐项取消、取消诊断、完成竞争、真实失败、取消命令失败、重试回复隔离、清除记录、进度和旧调用方兼容。

最初在沙箱内运行 Vitest 遇到 esbuild `spawn EPERM`，Rust 遇到现有 target 构建锁访问被拒绝；改用获准的执行环境并加载本机 MSVC 环境后，上述测试均完成。原有 `live_dependency_catalog_urls` 未手动启用；本次验证为自动化测试，未进行真实大资源下载的桌面验收。

本次代码改动仅涉及 `extra_assets.rs`、`engine_assets.rs`、`lib.rs`、`extraJobs.ts` 及新增的 `extraJobs.test.ts`；本文件追加报告。未修改 `components/`、`pages/`、翻译文件或 `storeJobs.ts`，保留原有未跟踪文件。新测试和本报告不被忽略，构建目录与 `node_modules` 继续受现有 `.gitignore` 管理。

没有新增 Rust 文案 key。复用的取消文本为 `s.a5ffdc95ee`「已取消」，忙碌文本为 `s.42b898eb36`「当前已有下载任务正在运行，请稍候。」。
