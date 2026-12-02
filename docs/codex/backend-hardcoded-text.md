# 任务卡：后台写死的界面文字改走语言包（RVC Fabric）

分支：Neptune。只改 `app/src-tauri/src/**/*.rs`、引擎的 Python 工作进程（先找到它们所在目录）和 `app/i18n/locales/*.json`。不改 `app/src/` 下的前端文件（我正在改前端），不改 trm 目录，不改 `RVC-Fabric-Mobile`。

## 背景

界面语言是英文时，后台生成的文字仍显示中文。后台语言由 `crate::i18n::t(key)` 按当前语言查 `app/i18n/locales/{code}.json`；前端已经在启动和换语言时调用 `i18n_set_locale` 同步语言。凡是直接写在 Rust 或 Python 字符串里、会显示给用户的文字，都要改成查语言包。

## 范围

1. 下列文件中会显示给用户的中文字符串（返回给前端的错误、状态、标题、说明、列表分隔符）：
   - `mobile/firewall.rs:16-17`：防火墙提示。
   - `worker.rs:916`「正在启动 DSP 变声…」；`worker.rs:897` 若拒绝原因会显示给用户，也要处理。
   - `download.rs:119`「已取消」。
   - `voices.rs:134`「未知」、`141`「作者未知」、`142`「未填写」。
   - `i18n.rs:410-413`：先看这几条是兜底文字还是映射表；显示给用户的改走语言包。
   - `device_watch.rs:99`、`crash.rs:81`：先判断是否显示给用户，是就改走语言包，只进日志就不动。
   - `local_api.rs`（约 43 处）：本机接口的名称、说明、参数名。先查这些文字最终显示在哪里，显示给用户的就改走语言包。
   - `consult.rs:58-81` 是各语言的试音样句，按语言写死是有意的，不动。
2. 引擎的 Python 工作进程：搜索发给界面的中文消息（`message`、`error`、`detail` 一类字段）。已有 `message_code` 机制的保持不动；直接把中文句子发给界面的，改成发 `message_code`，前端用 `msg.*` 键显示。逐条列出，改不了的说明原因。
3. 不在范围内：`log::`、`eprintln!`、写进日志文件的文字（例如 `window_watch.rs`、`ui_assets.rs`、`gpu_pref.rs`、`paths.rs`、`audio_probe.rs`、`sts.rs`、`train.rs`、`voices.rs` 的回收站日志、`worker.rs` 的进程日志、`consult.rs` 的生成日志）。这些是给开发者看的，保持原样。拿不准的列出来问我。

## 写法

- 新键放进 `s` 命名空间，键名用有意义的英文驼峰，例如 `s.accountHttpsRequired`、`s.vulkanUnavailable`。不要用随机哈希。
- 带参数的用 `crate::i18n::te` / `t2` / `t_vars`，占位符与现有写法一致。
- 新键加到全部 8 个语言包，值先一律填中文原文。翻译由我来做，你不要翻译。
- 把新增的全部键名和中文原文列进 `docs/codex/backend-hardcoded-text-keys.md`（一行一个：`键名 | 中文`）。

## 完成标准

- `cargo build` 通过；`cargo test --lib` 中与改动相关的测试通过（原本就失败的测试列出名字，不要修）。
- `node scripts/check_i18n.mjs` 通过（在 `app` 目录运行）。
- 再扫一遍：`app/src-tauri/src` 中除日志外不再有显示给用户的中文字符串。
- 提交到 Neptune 分支，提交信息用英文，结尾加一行 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。不要推送，不要合并到 tm-release 或 main。
- 汇报：改了哪些文件、新增多少键、哪些没改及原因。
