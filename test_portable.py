"""End-to-end tests of the portable CLI and MCP transport, without an account."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CLI = [sys.executable, str(ROOT / "gemini-app-run")]
MCP = [sys.executable, str(ROOT / "mcp_server.py")]
if os.environ.get("GEMINIDOCK_TEST_INSTALLED") == "1":
    CLI = [shutil.which("geminidock") or "geminidock"]
    MCP = [shutil.which("geminidock-mcp") or "geminidock-mcp"]

# Stand-in at the external program boundary. No shell, network, or real agy.
FAKE_AGY = r"""
import json, os, sys, time, uuid
from pathlib import Path
args = sys.argv[1:]
if args == ['--version']:
    print("1.6.4")
    sys.exit()
if args == ['--help']:
    print("--input-format --output-format stream-json --conversation --disable-slash-commands --model")
    sys.exit()
if args == ['models']:
    print("gemini-4-neon-medium    Gemini Neon (Medium)")
    sys.exit()
assert args[:4] == ["--input-format", "stream-json", "--output-format", "stream-json"]
assert "--dangerously-skip-permissions" not in args and "--disable-slash-commands" in args
line, = sys.stdin.buffer.readlines()
event = json.loads(line)
assert event["event"] == "user"
text = event["message"]["content"]
cid = args[args.index("--conversation")+1] if "--conversation" in args else str(uuid.uuid4())
model = args[args.index("--model")+1] if "--model" in args else ""
def emit(**kwargs):
    print(json.dumps(kwargs), flush=True)
emit(event="init", conversation_id=cid, init={"model":model})
emit(event="step_update", step_update={"text_delta":"not the answer"})
if text == "pause":
    time.sleep(2.5)
if text == "timeout":
    time.sleep(10)
    Path("unexpected").touch()
if text == "failure":
    emit(event="result", result={"status":"ERROR", "error":"not logged in", "response":"fake answer"})
    sys.exit(0)
if text == "login":
    sys.stderr.write("authentication required")
    sys.exit(1)
if text == "broken":
    print("not JSON")
    sys.exit()
if text == "wrong":
    cid = str(uuid.uuid4())
response = json.dumps({"dir":str(Path.cwd()), "text":text, "model":model, "resume":"--conversation" in args}, ensure_ascii=False)
if text == "empty":
    response = "  "
emit(event="result", result={"conversation_id":cid, "response":response, "status":"SUCCESS"})
"""


class PortableTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="geminidock test ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "空 格 & project"
        self.project.mkdir()
        self.brief = self.root / "brief.md"
        self.brief.write_text("分析项目\nline 2", encoding="utf-8-sig")
        self.agy = self.root / "test agy.py"
        self.agy.write_text(FAKE_AGY, encoding="utf-8")
        self.state = self.root / "state"
        self.env = dict(
            os.environ,
            GEMINIDOCK_AGY_BIN=str(self.agy),
            GEMINI_APP_RUN_STATE_DIR=str(self.state),
            GEMINI_APP_DEFAULT_MODEL="",
            PYTHONIOENCODING="utf-8",
        )
        for name in ("GEMINI_APP_RUN_BIN", "GEMINIDOCK_ALLOWED_ROOTS", "GEMINIDOCK_BACKEND"):
            self.env.pop(name, None)
        if sys.platform == "darwin":
            self.env["GEMINIDOCK_BACKEND"] = "agy"

    def cli(self, *args, code=0):
        p = subprocess.run(
            [*CLI, *map(str, args)],
            cwd=self.root,
            capture_output=True,
            env=self.env,
            timeout=30,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(p.returncode, code, (p.stdout, p.stderr))
        return p.stdout if not code else p.stderr

    def test_local_check_and_models(self):
        self.assertIn("1.6.4", self.cli("check"))
        self.assertIn("gemini-4-neon-medium", self.cli("models"))
        self.assertFalse(self.state.exists())
        self.env["GEMINIDOCK_AGY_BIN"] = str(self.root / "missing agy")
        self.assertIn("agy", self.cli("check", code=11))

    def test_task_followup_and_status(self):
        target = ["--dir", self.project, "--brief", self.brief]

        def read_answer(path):
            body, end = Path(path.strip()).read_text(encoding="utf-8").strip().rsplit("\n", 1)
            self.assertEqual(end, "DONE")
            return json.loads(body)

        output = self.cli(*target, "--model", "Neon")
        answer = read_answer(output)
        self.assertEqual(answer["model"], "gemini-4-neon-medium")
        self.assertEqual(answer["text"], "分析项目\nline 2")
        self.assertEqual(Path(answer["dir"]), self.project)
        self.assertFalse(answer["resume"])
        (record,) = json.loads(self.cli("status", "--json"))
        self.assertEqual(record["status"], "done")
        self.assertEqual(record["result_path"], output.strip())
        cid = record["conv_id"]
        self.assertTrue(cid)
        self.brief.write_text("继续", encoding="utf-8")
        followup = self.cli(*target, "--conv-id", cid)
        self.assertTrue(read_answer(followup)["resume"])
        self.assertNotEqual(output, followup)
        second, first = json.loads(self.cli("status", "--all", "--json"))
        self.assertEqual(second["conv_id"], cid)
        self.assertEqual(first["conv_id"], cid)
        self.assertEqual(read_answer(output)["text"], "分析项目\nline 2")

    def test_failure_does_not_publish_done_or_partial_output(self):
        for text, code in (("failure", 14), ("login", 14), ("empty", 16), ("broken", 14), ("timeout", 124)):
            with self.subTest(text=text):
                self.brief.write_text(text, encoding="utf-8")
                timeout = "0.01" if text == "timeout" else "1"
                self.cli("--dir", self.project, "--brief", self.brief, "--timeout", timeout, code=code)
                failed = json.loads(self.cli("status", "--all", "--json"))[0]
                self.assertEqual(failed["status"], "failed")
                self.assertEqual(failed["exit_code"], code)
                self.assertTrue(failed["error"])
                self.assertFalse(Path(failed["result_path"]).exists())
        self.assertFalse((self.project / "unexpected").exists())

    def test_workspace_restrictions_and_mismatched_resumes(self):
        self.env["GEMINIDOCK_ALLOWED_ROOTS"] = os.pathsep.join([str(self.root / "missing"), str(self.project)])
        self.assertIn("local", self.cli("resolve-mount", "--dir", self.project, "--json"))
        self.cli("--dir", self.root, "--brief", self.brief, code=13)
        self.assertFalse((self.root / ".gemini-task").exists())
        self.cli("--dir", self.project, "--brief", self.brief)
        (record,) = json.loads(self.cli("status", "--json"))
        self.env.pop("GEMINIDOCK_ALLOWED_ROOTS")
        args = ["--conv-id", record["conv_id"], "--brief", self.brief]
        self.cli(*args, "--dir", self.root, code=13)
        self.assertFalse((self.root / ".gemini-task").exists())
        self.brief.write_text("wrong", encoding="utf-8")
        self.cli(*args, "--dir", self.project, code=14)

    def test_long_multilingual_brief_never_passed_as_argv(self):
        text = '中文 含空格 $HOME & echo "hello" | %path%\n' * 2500
        self.brief.write_text(text, encoding="utf-8")
        self.env["GEMINI_APP_DEFAULT_MODEL"] = "gemini-4-neon-high"
        result = self.cli("--dir", self.project, "--brief", self.brief)
        response = json.loads(Path(result.strip()).read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(response["text"], text)
        self.assertEqual(response["model"], "gemini-4-neon-high")

    def rpc(self, name, **arguments):
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        proc = subprocess.run(
            MCP,
            cwd=self.root,
            env=self.env,
            input=json.dumps(request, ensure_ascii=False) + "\n",
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=True,
        )
        answer = json.loads(proc.stdout)
        self.assertIn("result", answer, answer)
        result = answer["result"]
        self.assertFalse(result.get("isError"), result)
        return json.loads(result["content"][0]["text"])

    def test_stdio_background_and_same_conversation(self):
        args = {"dir": str(self.project), "model": "gemini-4-neon-high"}
        dispatched = self.rpc("dispatch", **args, brief_text="pause", wait_seconds=0.1)
        self.assertEqual(dispatched["status"], "running")
        self.assertTrue(dispatched["task_id"])
        current = self.rpc("status", task_id=dispatched["task_id"])
        self.assertEqual(current["status"], "running")
        deadline = time.monotonic() + 15
        while current["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.3)
            current = self.rpc("status", task_id=dispatched["task_id"])
        self.assertEqual(current["status"], "done", current)
        self.assertEqual(current["model_tier"], args["model"])
        followup = self.rpc("followup", **args, conv_id=current["conv_id"], text="继续")
        self.assertEqual(followup["conv_id"], current["conv_id"])
        self.assertEqual(followup["status"], "done")
        self.assertIn("继续", followup["result"])

    def test_two_writers_cannot_resume_the_same_conversation(self):
        args = ["--dir", self.project, "--brief", self.brief]
        self.cli(*args)
        (first,) = json.loads(self.cli("status", "--json"))
        args.extend(["--conv-id", first["conv_id"]])
        self.brief.write_text("pause", encoding="utf-8")
        with subprocess.Popen(
            [*CLI, *map(str, args)], env=self.env, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as writer:
            until = time.monotonic() + 10
            while len(list((self.state / "tasks").glob("*.json"))) == 1:
                self.assertIsNone(writer.poll())
                self.assertLess(time.monotonic(), until)
                time.sleep(0.05)
            self.cli(*args, code=13)
            _, err = writer.communicate(timeout=20)
            self.assertEqual(writer.returncode, 0, err)
        self.assertEqual(len(json.loads(self.cli("status", "--all", "--json"))), 2)


if __name__ == "__main__":
    unittest.main()
