"""Platform-specific discovery, command lines, and console settings."""

import base64
import ntpath
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path, PureWindowsPath

WINDOWS = os.name == "nt"
POWERSHELL_SINGLE_QUOTES = "'\u2018\u2019\u201a\u201b"
POWERSHELL_PREFIX = ("powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand")


def utf8_stdio():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def claude_search_path(env, *, is_windows=WINDOWS):
    if is_windows:
        locations = (
            ("USERPROFILE", r".local\bin"),
            ("APPDATA", "npm"),
            ("LOCALAPPDATA", r"Programs\claude"),
            ("LOCALAPPDATA", "AnthropicClaude"),
        )
        extra = [ntpath.join(env[key], suffix) for key, suffix in locations if env.get(key)]
        return ";".join((env.get("PATH") or ntpath.defpath, *extra))
    extra = ("/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local/bin"),
             str(Path.home() / ".npm-global/bin"))
    return os.pathsep.join((env.get("PATH") or os.defpath, *extra))


def executable_path(value, *, search=None):
    found = shutil.which(os.path.expanduser(value), path=search) if value else None
    return os.path.abspath(found) if found else None


def is_windows_reserved(name):
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved()


def spawn_command(command, env, *, is_windows=WINDOWS):
    """Return the subprocess arguments and environment for an executable or batch shim."""
    if not is_windows or not command[0].lower().endswith((".cmd", ".bat")):
        return command, env

    # Quote for the final native executable's argv parser. The extra space
    # forces list2cmdline to surround even a single word with double quotes.
    quoted = [subprocess.list2cmdline([" " + arg]).replace('" ', '"', 1) for arg in command]
    batch_line = " ".join(quoted)
    # cmd toggles its quote state even at CRT-escaped quotes. The JSON schema
    # uses those quotes, so reject shell operators that would become exposed.
    operators = frozenset("&|<>()^")
    if any(char in batch_line for char in "\0\r\n") or any(
        not operators.isdisjoint(part) for part in batch_line.split('"')[::2]
    ):
        raise ValueError("Cannot pass these arguments through a Claude batch launcher. Set CLAUDE_BIN to claude.exe.")

    # cmd expands the variable once, preserving literal percent signs. Batch
    # shims forwarding %* perform one substitution without expanding the
    # resulting percent signs again. /v:off keeps exclamation marks literal.
    # /s strips the outer quotes. Pass the raw line to avoid CRT quoting /c.
    comspec = env.get("COMSPEC") or "cmd.exe"
    return (f'{subprocess.list2cmdline([comspec])} /d /s /v:off /c "%CLAUDE_CASTOR_BATCH_LINE%"',
            {**env, "CLAUDE_CASTOR_BATCH_LINE": batch_line})


def powershell_literal(value):
    quotes = str.maketrans({char: char * 2 for char in POWERSHELL_SINGLE_QUOTES})
    return "'" + str(value).translate(quotes) + "'"


def windows_script_command(python, script, args=(), *, guard=False, state_override=None):
    """Generate a command that either Windows shell can launch with inherited stdio."""
    lines = [f"$script = {powershell_literal(script)}", "$ErrorActionPreference = 'Stop'"]
    if guard:
        lines.append("if (!(Test-Path -LiteralPath $script -PathType Leaf)) { exit 0 }")
    if state_override:
        lines.append(f"$env:CLAUDE_CASTOR_STATE_DIR = {powershell_literal(state_override)}")
    arguments = subprocess.list2cmdline([str(script), *map(str, args)])
    lines.extend([
        "$info = New-Object System.Diagnostics.ProcessStartInfo",
        f"$info.FileName = {powershell_literal(python)}",
        f"$info.Arguments = {powershell_literal(arguments)}",
        "$info.UseShellExecute = $false",
        "$child = [System.Diagnostics.Process]::Start($info)",
        "$child.WaitForExit()",
        "exit $child.ExitCode",
    ])
    # -EncodedCommand is UTF-16LE and avoids both shells interpreting paths.
    encoded = base64.b64encode("\n".join(lines).encode("utf-16-le")).decode("ascii")
    return " ".join((*POWERSHELL_PREFIX, encoded))


def command_paths(command, *, is_windows=WINDOWS, comments=False):
    if not isinstance(command, str):
        return []
    path_type = PureWindowsPath if is_windows else Path
    try:
        parts = shlex.split(command, posix=not is_windows, comments=comments and not is_windows)
        if is_windows:
            parts = [part[1:-1] if len(part) >= 2 and part[0] in "\"'" and part[-1] == part[0] else part
                     for part in parts]
            if len(parts) == 5 and tuple(parts[:4]) == POWERSHELL_PREFIX:
                script = base64.b64decode(parts[4], validate=True).decode("utf-16-le")
                match = re.match(r"\$script = '([^\r\n]*)'\n", script)
                if not match:
                    return []
                path = re.sub(rf"([{POWERSHELL_SINGLE_QUOTES}])\1", r"\1", match[1])
                return [path_type(path)]
    except ValueError:
        return []
    return [path_type(part) for part in parts if part]
