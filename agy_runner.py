"""GeminiDock's portable backend for the official Antigravity CLI."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from dock_runtime import configure_stdio, new_task_id, pid_alive, state_dir


class TaskError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def agy_command() -> list[str]:
    """Resolve before switching to the project directory. Never run a shell shim."""
    explicit = os.environ.get("GEMINIDOCK_AGY_BIN")
    if explicit:
        binary = Path(explicit).expanduser()
        if not binary.is_absolute():
            raise TaskError(11, "GEMINIDOCK_AGY_BIN 必须是可执行文件的绝对路径")
        candidates = [binary]
    else:
        name = "agy.exe" if os.name == "nt" else "agy"
        # Avoid implicit/current-directory executable lookup on Windows.
        folders = [Path(p.strip('"')) for p in os.get_exec_path() if p]
        if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
            folders.append(Path(os.environ["LOCALAPPDATA"]) / "agy" / "bin")
        folders.append(Path.home() / ".local" / "bin")
        candidates = [p / name for p in folders if p.is_absolute()]
    for path in candidates:
        if not path.is_file():
            continue
        if explicit and path.suffix.lower() == ".py":
            return [sys.executable, str(path)]
        if os.name == "nt" and path.suffix.lower() != ".exe":
            continue
        if os.access(path, os.X_OK):
            return [str(path)]
    raise TaskError(11, "未找到可执行的 Antigravity CLI (agy)。请先安装并登录，或设置 GEMINIDOCK_AGY_BIN。")


def probe(flag: str) -> str:
    try:
        p = subprocess.run(
            [*agy_command(), flag],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise TaskError(11, f"agy {flag} 超时") from None
    if p.returncode:
        raise TaskError(11, (p.stderr or p.stdout or f"agy {flag} 失败").strip())
    return (p.stdout or p.stderr).strip()


def check() -> dict:
    version = probe("--version")
    help_text = probe("--help")
    required = (
        "--input-format",
        "--output-format",
        "stream-json",
        "--conversation",
        "--disable-slash-commands",
    )
    missing = [flag for flag in required if flag not in help_text]
    if missing:
        raise TaskError(11, f"请更新 agy，当前缺少 {', '.join(missing)}")
    return {
        "ok": True,
        "backend": "agy",
        "version": version,
        "state_dir": str(state_dir()),
        "message": f"Antigravity CLI (agy) {version} 可用。登录和模型权限请用 geminidock models 检查。",
    }


def project_dir(value: str) -> Path:
    path = Path(value).expanduser().resolve()
    if not path.is_dir():
        raise TaskError(2, f"项目目录不存在：{path}")
    roots = os.environ.get("GEMINIDOCK_ALLOWED_ROOTS")
    if roots is not None:
        allowed = [Path(p).expanduser() for p in roots.split(os.pathsep) if p]
        if not any(p.is_absolute() and p.is_dir() and path.is_relative_to(p.resolve()) for p in allowed):
            raise TaskError(13, f"项目不在 GEMINIDOCK_ALLOWED_ROOTS 允许的目录内：{path}")
    return path


def atomic_write(path: Path, text: str) -> None:
    # Keep incomplete JSON and results invisible to concurrent status calls.
    fd, name = tempfile.mkstemp(dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        for attempt in range(5):
            try:
                tmp.replace(path)
                return
            except PermissionError:
                # Windows readers may briefly hold the old file open.
                if os.name != "nt" or attempt == 4:
                    raise
                time.sleep(0.025)
    finally:
        tmp.unlink(missing_ok=True)


def history() -> list[dict]:
    items = []
    for path in (state_dir() / "tasks").glob("*.json"):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(item, dict) or item.get("backend") != "agy":
            continue
        if not all(
            k in item for k in ("status", "pid", "started_ts", "task_id", "dir", "conv_id", "result_path")
        ):
            continue
        if not isinstance(item["pid"], int) or not isinstance(item["started_ts"], (int, float)):
            continue
        if item["status"] == "running" and not pid_alive(item["pid"]):
            item["status"] = "exited"
        items.append(item)
    return sorted(items, key=lambda row: row["started_ts"], reverse=True)


@contextlib.contextmanager
def claim_conversation(cid: str, project: Path):
    """Resume only locally recorded sessions in the same canonical workspace."""
    if not cid:
        yield
        return
    locks = state_dir() / "locks"
    locks.mkdir(mode=0o700, exist_ok=True)
    key = hashlib.sha256(cid.encode("utf-8")).hexdigest()
    with (locks / key).open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise TaskError(13, f"无法独占会话 {cid}，请稍后查询状态") from exc
        previous = next((row for row in history() if row["conv_id"] == cid), None)
        if previous is None or Path(previous["dir"]) != project:
            raise TaskError(13, "会话不属于该项目，请使用本目录下的 GeminiDock conv_id")
        if previous["status"] == "running":
            raise TaskError(13, "会话仍在运行，请稍后查询状态")
        yield


def stop_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        taskkill = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                [str(taskkill), "/PID", str(proc.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW,
                check=False,
            )
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    if proc.poll() is None:
        proc.kill()


def run_turn(command: list[str], brief: str, project: Path, timeout: float, on_init) -> dict:
    """Send one NDJSON turn. Never put the brief on the process command line."""
    event = {"event": "user", "message": {"content": brief}}
    result = None
    expired = threading.Event()
    with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as diagnostics:
        source.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
        source.seek(0)
        with subprocess.Popen(
            command,
            cwd=project,
            stdin=source,
            stdout=subprocess.PIPE,
            stderr=diagnostics,
            start_new_session=os.name != "nt",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        ) as proc:

            def expire():
                if proc.poll() is None:
                    expired.set()
                    stop_tree(proc)

            watchdog = threading.Timer(timeout, expire)
            watchdog.start()
            try:
                for raw in proc.stdout:
                    if not raw.strip():
                        continue
                    try:
                        msg = json.loads(raw)
                    except ValueError as exc:
                        raise TaskError(14, "agy 返回了无效的 stream-json 数据") from exc
                    if not isinstance(msg, dict):
                        raise TaskError(14, "无效的 agy 事件")
                    if msg.get("event") == "init":
                        on_init(msg)
                    elif msg.get("event") == "result":
                        if result is not None:
                            raise TaskError(14, "单次派发收到多个结果")
                        result = msg.get("result")
                rc = proc.wait()
            except BaseException:
                stop_tree(proc)
                raise
            finally:
                watchdog.cancel()
                watchdog.join()
        if expired.is_set():
            raise TaskError(124, "等待 agy 回复超时，已停止本次任务")
        if not isinstance(result, dict):
            result = {}
        if rc or result.get("status") != "SUCCESS":
            diagnostics.seek(max(0, diagnostics.tell() - 2048))
            hint = result.get("error") or diagnostics.read().decode("utf-8", "replace").strip()
            raise TaskError(
                14,
                f"agy 运行失败 ({result.get('status', '无结果')}, exit {rc})："
                f"{hint or '请检查 agy 登录状态和版本'}",
            )
        return result


def dispatch(args, project: Path) -> Path:
    try:
        brief = Path(args.brief).expanduser().read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise TaskError(2, f"无法读取 UTF-8 任务书：{exc}") from exc
    if not brief.strip():
        raise TaskError(2, "任务书不能为空")
    model = (args.model or os.environ.get("GEMINI_APP_DEFAULT_MODEL", "")).strip()
    aliases = {"neon": "gemini-4-neon-medium", "hydrogen": "gemini-4-hydrogen-medium"}
    model = aliases.get(model.lower(), model)
    cmd = [
        *agy_command(),
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
    ]
    if model:
        cmd.extend(["--model", model])
    if args.conv_id:
        cmd.extend(["--conversation", args.conv_id])

    state = state_dir()
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    tasks = state / "tasks"
    tasks.mkdir(mode=0o700, exist_ok=True)
    with claim_conversation(args.conv_id, project):
        task_id = os.environ.pop("_GEMINIDOCK_TASK_ID", "") or new_task_id()
        if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{12}", task_id):
            raise TaskError(2, "无效的内部任务 ID")
        base = project / ".gemini-task"
        base.mkdir(mode=0o700, exist_ok=True)
        if base.resolve() != base:
            raise TaskError(13, "拒绝写入重定向的 .gemini-task 目录")
        folder = base / task_id
        folder.mkdir(mode=0o700)
        atomic_write(folder / "brief.md", brief)
        output = folder / "result.md"
        started = time.monotonic()
        meta = {
            "backend": "agy",
            "task_id": task_id,
            "pid": os.getpid(),
            "dir": str(project),
            "status": "running",
            "started_ts": time.time(),
            "conv_id": args.conv_id,
            "result_path": str(output),
            "model_tier": model,
            "timeout_min": args.timeout,
        }

        def save():
            meta["elapsed_sec"] = round(time.monotonic() - started, 3)
            atomic_write(tasks / f"{task_id}.json", json.dumps(meta, ensure_ascii=False) + "\n")

        def set_conversation(cid):
            if not isinstance(cid, str) or not cid.strip():
                raise TaskError(14, "agy 未返回会话 ID")
            if meta["conv_id"] and meta["conv_id"] != cid:
                raise TaskError(14, "agy 返回的会话 ID 与请求不一致，已停止")
            meta["conv_id"] = cid

        def on_init(msg):
            if msg.get("conversation_id"):
                set_conversation(msg["conversation_id"])
            info = msg.get("init")
            if isinstance(info, dict) and info.get("model"):
                meta["model_tier"] = info["model"]
            save()

        save()
        try:
            result = run_turn(cmd, brief, project, args.timeout * 60, on_init)
            set_conversation(result.get("conversation_id"))
            response = result.get("response")
            if not isinstance(response, str) or not response.strip():
                raise TaskError(16, "agy 返回空回复")
            text = response.rstrip()
            if text.splitlines()[-1].strip() != "DONE":
                text += "\n\nDONE"
            atomic_write(output, text + "\n")
        except (TaskError, OSError, UnicodeError, KeyboardInterrupt) as exc:
            code = exc.code if isinstance(exc, TaskError) else 11
            if isinstance(exc, KeyboardInterrupt):
                code = 130
            meta.update(status="failed", exit_code=code, error=str(exc) or "任务已取消")
            save()
            raise
        meta.update(status="done", exit_code=0)
        save()
        print(f"task_id={task_id} conv_id={meta['conv_id']}", file=sys.stderr)
        return output


def main() -> int:
    configure_stdio()
    if os.name != "nt":
        signal.signal(signal.SIGTERM, signal.default_int_handler)
    parser = argparse.ArgumentParser(
        prog="geminidock", description="通过 Antigravity CLI (agy) 在项目目录执行任务"
    )
    parser.add_argument("command", nargs="?", choices=("check", "models", "resolve-mount", "status"))
    parser.add_argument("--dir", help="项目目录")
    parser.add_argument("--brief", help="UTF-8 任务书")
    parser.add_argument("--model", help="agy models 列出的 ID 或 Neon / Hydrogen")
    parser.add_argument("--conv-id", default="", help="在此项目已有的会话中追问")
    parser.add_argument("--timeout", type=float, default=15, help="超时时间（分钟）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出检查或状态")
    parser.add_argument("--all", action="store_true", help="显示所有历史任务")
    args = parser.parse_args()
    try:
        if args.command == "models":
            print(probe("models"))
        elif args.command == "check":
            data = check()
            print(json.dumps(data, ensure_ascii=False) if args.json else data["message"])
        elif args.command == "status":
            items = history()
            if not args.all:
                active = [item for item in items if item["status"] == "running"]
                items = active + [item for item in items if item["status"] != "running"][:5]
            if args.json:
                print(json.dumps(items, ensure_ascii=False))
            elif not items:
                print("当前没有任务。")
            else:
                for item in items:
                    print(f"[{item['task_id']}] {item['status']} conv_id={item['conv_id']} {item['dir']}")
                    print(f"  {item.get('error') or item['result_path']}")
        else:
            if not args.dir:
                parser.error("需要 --dir")
            project = project_dir(args.dir)
            if args.command == "resolve-mount":
                data = {
                    "ok": True,
                    "backend": "agy",
                    "folder_mode": "local",
                    "target_dir": str(project),
                    "mount_dir": str(project),
                }
                print(json.dumps(data, ensure_ascii=False) if args.json else f"agy 工作目录：{project}")
            else:
                if not args.brief or not 0 < args.timeout * 60 <= threading.TIMEOUT_MAX:
                    parser.error("需要 --brief 和有效的正数 --timeout（分钟）")
                print(dispatch(args, project))
        return 0
    except (TaskError, OSError, UnicodeError) as exc:
        print(str(exc), file=sys.stderr)
        return exc.code if isinstance(exc, TaskError) else 11
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
