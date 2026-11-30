import base64
import errno
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from support import IsolatedTest, PYTHON, ROOT

sys.path.insert(0, str(ROOT / "mcp"))
sys.path.insert(0, str(ROOT / "scripts"))

import doctor
import install
import platform_support
import server
import telemetry


class FileLockTests(unittest.TestCase):
    def test_contended_lock_and_release_after_exception(self):
        with tempfile.TemporaryDirectory() as directory:
            task = Path(directory)
            path = task / ".round.lock"
            running = {"status": "running"}
            self.assertFalse(telemetry.round_is_live(task, running))
            self.assertFalse(path.exists())
            with self.assertRaisesRegex(RuntimeError, "failure in lock body"):
                with telemetry.file_lock(path):
                    self.assertTrue(telemetry.round_is_live(task, running))
                    with self.assertRaises(BlockingIOError):
                        with telemetry.file_lock(path, blocking=False):
                            self.fail("Acquired a contended lock")
                    raise RuntimeError("failure in lock body")
            self.assertFalse(telemetry.round_is_live(task, running))

    def test_blocking_lock_waits_until_released(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "shared.lock"
            waiting, acquired = threading.Event(), threading.Event()

            def contender():
                waiting.set()
                with telemetry.file_lock(path):
                    acquired.set()

            thread = threading.Thread(target=contender, daemon=True)
            with telemetry.file_lock(path):
                thread.start()
                self.assertTrue(waiting.wait(2))
                self.assertFalse(acquired.wait(0.1))
            thread.join(2)
            self.assertTrue(acquired.is_set())

    def test_windows_locks_byte_zero_and_retries_only_contention(self):
        handle = Mock()
        handle.fileno.return_value = 12
        lock = Mock(side_effect=[PermissionError(errno.EACCES, "Already locked"), None, None])
        backend = SimpleNamespace(locking=lock, LK_NBLCK=2, LK_UNLCK=0)
        with patch.object(telemetry, "msvcrt", backend), patch.object(telemetry.time, "sleep") as sleep:
            telemetry.lock_file(handle)
            telemetry.unlock_file(handle)
            self.assertEqual(handle.seek.call_args_list, [call(0), call(0)])
            self.assertEqual(lock.call_args_list, [call(12, 2, 1), call(12, 2, 1), call(12, 0, 1)])
            sleep.assert_called_once()

            sleep.reset_mock()
            lock.side_effect = PermissionError(errno.EACCES, "Already locked")
            with self.assertRaises(BlockingIOError):
                telemetry.lock_file(handle, blocking=False)
            lock.side_effect = OSError(errno.EBADF, "Bad descriptor")
            with self.assertRaises(OSError) as result:
                telemetry.lock_file(handle)
            self.assertEqual(result.exception.errno, errno.EBADF)
            sleep.assert_not_called()


class WindowsCommandTests(unittest.TestCase):
    python = r"C:\Program Files\Python\python.exe"
    hook = PureWindowsPath(r"C:\Users\O'Neil’s Profile\.gemini\config\claude-castor\hook.py")

    def test_hook_command_with_drive_spaces_and_backslashes(self):
        state = r"D:\My State\%USERPROFILE%\工作 & tests"
        entry = install.hooks_entry(self.python, self.hook, state, is_windows=True)
        command = entry["PreInvocation"][0]["command"]
        prefix, encoded = command.rsplit(" ", 1)
        self.assertEqual(prefix, "powershell.exe -NoProfile -NonInteractive -EncodedCommand")
        script = base64.b64decode(encoded).decode("utf-16-le")
        self.assertIn(f"$info.FileName = '{self.python}'", script)
        self.assertIn(f"$env:CLAUDE_CASTOR_STATE_DIR = '{state}'", script)
        self.assertIn("O''Neil’’s Profile", script)
        self.assertIn("Test-Path -LiteralPath $script -PathType Leaf", script)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hooks.json"
            for candidate, expected in (
                (command, "PASS"),
                (f'"{self.python}" "{self.hook}"', "PASS"),
                (f'"{self.python}" "{self.hook}.old"', "FAIL"),
            ):
                entry["PreInvocation"][0]["command"] = candidate
                path.write_text(json.dumps({"claude-castor": entry}), encoding="utf-8")
                self.assertEqual(doctor.check_hooks(path, self.hook, is_windows=True)["status"], expected)

    def test_statusline_path_recognized_by_installer_and_doctor(self):
        statusline = self.hook.with_name("statusline.py")
        command = platform_support.windows_script_command(self.python, statusline, ["--max-lines", 1])
        self.assertTrue(install.owns_statusline(command, str(statusline).upper(), is_windows=True))
        self.assertFalse(install.owns_statusline(command, statusline.with_name("other.py"), is_windows=True))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text(json.dumps({"statusLine": {"command": command}}), encoding="utf-8")
            self.assertEqual(doctor.check_cli_statusline(path, is_windows=True)["status"], "PASS")

    def test_claude_search_directories(self):
        env = {
            "PATH": r"C:\bin;D:\tools", "USERPROFILE": r"C:\Users\dev",
            "APPDATA": r"C:\Users\dev\AppData\Roaming", "LOCALAPPDATA": r"C:\Users\dev\AppData\Local",
        }
        result = platform_support.claude_search_path(env, is_windows=True)
        self.assertEqual(result.split(";"), [
            r"C:\bin", r"D:\tools", r"C:\Users\dev\.local\bin", r"C:\Users\dev\AppData\Roaming\npm",
            r"C:\Users\dev\AppData\Local\Programs\claude", r"C:\Users\dev\AppData\Local\AnthropicClaude",
        ])
        self.assertEqual(platform_support.claude_search_path({"PATH": env["PATH"]}, is_windows=True), env["PATH"])

    def test_batch_command_keeps_crt_quoting_and_literal_percent_signs(self):
        shell = r"C:\Windows\System32\cmd.exe"
        batch = r"C:\Program Files\Claude & tools\Claude.CMD"
        extra_dir = r"D:\A %TEMP% !literal! (dir)" + "\\"
        schema = '{"type":"object"}'
        env = {"COMSPEC": shell}
        args = [batch, "--json-schema", schema, "--add-dir", extra_dir, ""]
        command, result_env = platform_support.spawn_command(args, env, is_windows=True)
        self.assertEqual(command, f'{shell} /d /s /v:off /c "%CLAUDE_CASTOR_BATCH_LINE%"')
        self.assertEqual(result_env["CLAUDE_CASTOR_BATCH_LINE"],
                         f'"{batch}" "--json-schema" "{{\\"type\\":\\"object\\"}}" '
                         f'"--add-dir" "{extra_dir}\\" ""')
        native = [r"C:\tools\claude.exe", "--version"]
        self.assertEqual(platform_support.spawn_command(native, env, is_windows=True), (native, env))
        self.assertEqual(platform_support.spawn_command(args, env, is_windows=False), (args, env))
        with self.assertRaisesRegex(ValueError, "batch launcher"):
            platform_support.spawn_command([batch, 'x"& whoami'], env, is_windows=True)
        with self.assertRaisesRegex(ValueError, "batch launcher"):
            platform_support.spawn_command([batch, "one\ntwo"], env, is_windows=True)

    def test_powershell_installer_targets_python_installer(self):
        launcher = (ROOT / "scripts/install.ps1").read_text(encoding="utf-8")
        self.assertIn("'install.py'", launcher)
        self.assertIn("@args", launcher)

    def test_taskkill_falls_back_to_terminating_worker(self):
        process = Mock(pid=42)
        process.poll.return_value = None
        process.wait.side_effect = subprocess.TimeoutExpired("worker", 1)
        with patch.object(server, "WINDOWS", True), patch.object(subprocess, "run", side_effect=OSError) as run:
            server.kill_group(process)
        self.assertEqual(run.call_args.args[0][1:], ["/PID", "42", "/T", "/F"])
        process.terminate.assert_called_once_with()
        process.kill.assert_called_once_with()


@unittest.skipUnless(os.name == "nt", "requires native Windows shells")
class NativeWindowsTests(IsolatedTest):
    def test_hook_runs_under_both_shells_with_inherited_utf8_stdio(self):
        scripts = self.scratch / "O'Neil’s tools & (开发) %TEMP%"
        scripts.mkdir()
        hook = scripts / "hook.py"
        hook.write_text(
            "import json, os, sys\n"
            "data = json.loads(sys.stdin.buffer.read())\n"
            "data['state'] = os.environ['CLAUDE_CASTOR_STATE_DIR']\n"
            "sys.stdout.buffer.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))\n",
            encoding="utf-8",
        )
        command = install.hooks_entry(PYTHON, hook, self.state)["PreInvocation"][0]["command"]
        cmd = os.environ.get("COMSPEC", "cmd.exe")
        payload = '{"prompt":"检查"}'.encode("utf-8")
        shells = [f'{subprocess.list2cmdline([cmd])} /d /s /c "{command}"',
                  ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]]
        for shell in shells:
            result = subprocess.run(shell, input=payload, capture_output=True, timeout=15, check=True)
            self.assertEqual(json.loads(result.stdout), {"prompt": "检查", "state": str(self.state)})
        hook.unlink()
        result = subprocess.run(shells[0], input=payload, capture_output=True, timeout=15, check=True)
        self.assertEqual(result.stdout, b"")

    def test_powershell_installer_forwards_arguments(self):
        gemini = self.scratch / "alternate Gemini"
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
             str(ROOT / "scripts/install.ps1"), "--dry-run", "--gemini-dir", str(gemini)],
            env=self.env, capture_output=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Dry run", result.stdout)
        self.assertIn(str(gemini), result.stdout)
        self.assertFalse(gemini.exists())
