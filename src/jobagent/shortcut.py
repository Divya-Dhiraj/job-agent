"""A "Job Agent" icon on the Desktop that starts the dashboard (if it isn't running) and opens it."""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from . import config, osutil

APPLESCRIPT = '''-- Job Agent launcher: starts the local app server if needed and opens it in the browser.
set projectDir to "{root}"
do shell script "cd " & quoted form of projectDir & " && mkdir -p data/logs && (nohup {exe} ui >> data/logs/ui.log 2>&1 &)"
'''


def create() -> str:
    exe = osutil.venv_bin("jobagent")
    desk = osutil.home_desktop()
    if osutil.IS_MAC:
        src = Path(tempfile.mkdtemp()) / "JobAgent.applescript"
        src.write_text(APPLESCRIPT.format(root=config.ROOT, exe=exe), encoding="utf-8")
        out = desk / "Job Agent.app"
        r = subprocess.run(["osacompile", "-o", str(out), str(src)], capture_output=True, text=True)
        return f"✓ {out}" if r.returncode == 0 else f"✗ {r.stderr.strip()[:200]}"
    if osutil.IS_WIN:
        out = desk / "Job Agent.cmd"
        out.write_text(f'@echo off\r\ncd /d "{config.ROOT}"\r\nstart "" /min "{exe}" ui\r\n', encoding="utf-8")
        return f"✓ {out}"
    out = desk / "job-agent.desktop"
    out.write_text(f"[Desktop Entry]\nType=Application\nName=Job Agent\nExec={exe} ui\nPath={config.ROOT}\n", encoding="utf-8")
    out.chmod(0o755)
    return f"✓ {out}"
