# Windows 和 Linux 安装指南

GeminiDock 在本地启动 [Google Antigravity CLI](https://antigravity.google/download/)（`agy`），用它的[非交互接口](https://antigravity.google/docs/cli/headless/)派发任务和恢复会话。Windows 和 Linux 都能独立运行，无需 Mac、Swift、WSL 或图形桌面。Windows 版使用 `agy.exe`，不操作 Windows 版 Gemini 桌面应用。

## 准备工作

1. 安装 Python 3.9 或更新版本。在 Google 下载页选 **Antigravity CLI** 并安装。
2. 在准备运行 GeminiDock 的系统和用户账号下，打开终端运行 `agy`，完成登录后退出。
3. 运行 `agy models` 查看可用模型。GeminiDock 沿用 agy 的登录、权限和额度。任务内容及 agy 选取的上下文会发送给配置的服务。只在可信项目中使用。

`geminidock check` 检查本地版本和命令参数，不派发任务。此版本按 agy 1.6.4 验证，需支持 `--input-format stream-json`、`--output-format stream-json`、`--conversation` 和 `--disable-slash-commands`。

## Windows · PowerShell

在包含安装包的目录中运行。虚拟环境的路径固定，Codex 重启后也能直接调用它。

```powershell
$Venv = Join-Path $env:LOCALAPPDATA "GeminiDock\venv"
py -3 -m venv $Venv
& "$Venv\Scripts\python.exe" -m pip install .\geminidock-1.5.0.dev0-py3-none-any.whl
& "$Venv\Scripts\geminidock.exe" check
& "$Venv\Scripts\geminidock.exe" models
```

使用源码安装时，进入含 `pyproject.toml` 的目录，将上面的安装命令换成 `& "$Venv\Scripts\python.exe" -m pip install .`。如果系统只提供 `python`，可将 `py -3` 换成 `python`。

可选接入 Codex。在同一个 PowerShell 窗口运行以下命令。已有同名服务时先检查原配置。

```powershell
codex mcp add gemini-app -- "$Venv\Scripts\geminidock-mcp.exe"
codex mcp get gemini-app
```

## Linux · Bash

```bash
VENV="$HOME/.local/share/geminidock-venv"
python3 -m venv "$VENV"
"$VENV/bin/python" -m pip install ./geminidock-1.5.0.dev0-py3-none-any.whl
"$VENV/bin/geminidock" check
"$VENV/bin/geminidock" models
```

可选接入 Codex。

```bash
codex mcp add gemini-app -- "$VENV/bin/geminidock-mcp"
codex mcp get gemini-app
```

Linux 也可直接用源码中的 Bash 脚本安装，无需 pip。任选一种安装方法即可。

```bash
bash install.sh --add-path
"$HOME/.local/bin/geminidock" check
bash scripts/doctor.sh
# 可选接入 Codex
bash scripts/setup-agent.sh --agent codex --no-agents-md
```

## MCP 和 CLI 使用示例

接入后重启宿主或新开 Codex 会话。其他 stdio MCP 宿主将启动命令设为 `geminidock-mcp` 的绝对路径即可。从源码直接运行时，将启动命令设为 Python 解释器的绝对路径，参数填 `mcp_server.py` 的绝对路径。不要把此服务再注册给负责执行这些任务的 agy，避免递归调用。

在 [Codex 的 MCP 配置](https://learn.chatgpt.com/docs/extend/mcp) 中，可以给 `[mcp_servers.gemini-app]` 添加 `tool_timeout_sec = 3600`。接入提供三个工具，选择模型时把模型 ID 传给工具，ChatGPT 模型列表保持原样。

| 工具 | 用法 |
| --- | --- |
| `dispatch` | 传入项目绝对路径 `dir` 和任务书 `brief_text`。可指定 `model`、`timeout_min`、`background` 和 `wait_seconds`。 |
| `status` | 收到 `running` 后用 `task_id` 查询。任务完成后返回 `result` 和 `conv_id`。等待超时不会自动重派。 |
| `followup` | 传入原来的 `dir`、`conv_id` 和新问题 `text`。同一会话上一次运行结束后才可追问。 |

例如，在 Codex 中说「让 GeminiDock 使用 Neon 阅读指定项目的 README，列出三个安装步骤。不要修改源文件。」默认任务时限为 15 分钟。MCP 同步等待默认 145 秒，宿主超时时间较短时使用 `background=true`。

下列示例会真正调用已登录的 agy。请在项目目录运行，用 `agy models` 中可用的模型替换示例。使用新终端时先按上文设置 `$Venv` 或 `VENV`。

```powershell
# Windows
$Dock = Join-Path $Venv "Scripts\geminidock.exe"
"Summarize README.md in three lines. Do not edit source files." |
  Set-Content -LiteralPath "$env:TEMP\geminidock-brief.md" -Encoding utf8
& $Dock --dir "$PWD" --brief "$env:TEMP\geminidock-brief.md" --model Neon
& $Dock status --json
```

```bash
# Linux
DOCK="$VENV/bin/geminidock"
brief="$(mktemp)"
printf '%s\n' '用三句话概括 README.md。不要修改源文件。' > "$brief"
"$DOCK" --dir "$PWD" --brief "$brief" --model Neon
"$DOCK" status --json
```

成功时，标准输出末行是 `<项目>/.gemini-task/<task_id>/result.md` 的绝对路径，标准错误输出任务和会话 ID。将 `--conv-id <原会话ID>` 加在同一条派发命令后并换用新任务书即可追问。状态文件必须保留，目录必须相同。macOS 原生版的会话 ID 与 agy 的 ID 不通用。

## 配置和权限

| 环境变量 | 用途 |
| --- | --- |
| `GEMINIDOCK_AGY_BIN` | 指定 `agy` 或 `agy.exe` 的绝对路径。默认查找 PATH、Windows 的 `%LOCALAPPDATA%\agy\bin` 和用户的 `.local/bin`。 |
| `GEMINI_APP_DEFAULT_MODEL` | 未传 `--model` 时优先使用，留空则采用 agy 的默认模型。`Neon` 和 `Hydrogen` 分别映射为 `gemini-4-neon-medium` 和 `gemini-4-hydrogen-medium`。可直接指定完整模型 ID。 |
| `GEMINIDOCK_ALLOWED_ROOTS` | 可选的工作目录白名单，路径为绝对路径，Windows 用分号、Linux 用冒号分隔。未设置时可指定任意本机可访问的项目目录。 |
| `GEMINI_APP_RUN_STATE_DIR` | 改变任务记录与会话锁的目录。默认 Windows 存放于 `%LOCALAPPDATA%\geminidock\agy`，Linux 位于 `$XDG_STATE_HOME/geminidock/agy` 或 `~/.local/state/geminidock/agy`。 |
| `GEMINIDOCK_BACKEND` | Linux 和 Windows 自动使用 `agy`。macOS 源码版默认使用 Gemini.app，设为 `agy` 可单次切换。Python wheel 仅包含 agy 后端。 |

白名单只限制 GeminiDock 的任务起始目录。文件访问、网络访问和命令执行由 agy 及操作系统的权限设置控制。GeminiDock 不会传入跳过审批的选项。需要人工审批的操作可能被 agy 拒绝，即便它仍返回一份回复。请核对实际文件变动与验收结果。[Google 的权限说明](https://antigravity.google/docs/cli/headless/#permissions-in-headless-mode)

`brief.md` 和 `result.md` 会保存在项目内，建议将 `.gemini-task/` 加入该项目的 `.gitignore`。收到成功回复后 GeminiDock 会保存正文并补上 `DONE` 标记。该标记表示回复已收齐。原生版的窗口控制、预建会话池、自动重启、质量复查、Colab 和本地命令网关不包含在可移植安装包内。

## 排查与卸载

- 退出码 `2` 表示参数、项目目录或 UTF-8 任务书无效。`11` 表示本地程序、文件系统或版本问题。
- 退出码 `13` 表示目录受限、会话忙或会话未与项目匹配。可用 `geminidock resolve-mount --dir . --json` 检查工作目录。
- 退出码 `14` 表示 agy 执行失败或返回格式错误。先用 `agy` 登录，再用 `agy models` 核对模型。`16` 表示空回复，`124` 表示超过总时限。重试前用 `geminidock status --all` 检查上一轮状态。
- 如已按上文接入 Codex，先运行 `codex mcp remove gemini-app`。pip 版使用安装时同一解释器执行 `python -m pip uninstall geminidock`。Linux Bash 版使用 `bash uninstall.sh`。任务记录和各项目的交接文件由用户自行保留或清理。
