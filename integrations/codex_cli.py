"""Non-interactive text adapter. No chat content in arguments, environment, or logs."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DISABLED = (
    "shell_tool",
    "unified_exec",
    "shell_snapshot",
    "js_repl",
    "plugins",
    "apps",
    "hooks",
    "image_generation",
    "view_image",
    "multi_agent",
    "memories",
)


def executable():
    path = shutil.which("codex.exe" if os.name == "nt" else "codex")
    if not path and os.name == "nt":
        candidate = Path.home() / ".codex/packages/standalone/current/bin/codex.exe"
        if candidate.is_file():
            path = str(candidate)
    return path


def environment():
    # Only the login of the Windows account running the bot may be used.
    keep = {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "HOME",
        "LOCALAPPDATA",
        "APPDATA",
        "CODEX_HOME",
        "LANG",
        "HOMEDRIVE",
        "HOMEPATH",
    }
    return {k: v for k, v in os.environ.items() if k.upper() in keep}


def status():
    path = executable()
    if not path:
        return "missing"
    try:
        proc = subprocess.run(
            [path, "login", "status"],
            capture_output=True,
            timeout=8,
            env=environment(),
            creationflags=FLAGS,
            stdin=subprocess.DEVNULL,
        )
        if proc.returncode:
            return "signed_out"
        info = (proc.stdout + proc.stderr).lower()
        return "chatgpt" if b"chatgpt" in info else "api_key" if b"api key" in info else "authenticated"
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"


def complete(prompt, schema):
    path = executable()
    if not path:
        raise FileNotFoundError("codex")
    with tempfile.TemporaryDirectory(prefix="bridge-cli-") as tmp:
        root = Path(tmp)
        spec = root / "response.json"
        spec.write_text(json.dumps(schema), encoding="utf-8")
        args = [
            path,
            "-a",
            "never",
            "exec",
            "--ignore-user-config",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "-c",
            'web_search="disabled"',
            "-c",
            "mcp_servers={}",
            "-c",
            "project_doc_max_bytes=0",
            "-c",
            'shell_environment_policy.inherit="none"',
            "--output-schema",
            str(spec),
            "--color",
            "never",
        ]
        for name in DISABLED:
            args.extend(["--disable", name])
        args.append("-")
        proc = subprocess.run(
            args,
            input=prompt.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=tmp,
            env=environment(),
            creationflags=FLAGS,
            timeout=120,
            check=True,
        )
        if len(proc.stdout) > 1024 * 1024:
            raise ValueError("invalid CLI output")
        return proc.stdout.decode("utf-8").strip()
