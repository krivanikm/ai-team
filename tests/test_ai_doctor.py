import json
import os
from pathlib import Path
import subprocess
import sys


SCRIPT = Path(__file__).parents[1] / "bin" / "ai-doctor"


def make_cli(directory, name, body):
    path = directory / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_doctor_reports_cli_config_and_quota_filtered_chains(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("copilot", "codex", "agy", "opencode"):
        make_cli(bindir, name, "exit 0")
    make_cli(bindir, "ai-quota", "printf '%s' '{\"copilot_remaining\":10,\"agy_percent\":null}'")
    make_cli(bindir, "ai-usage", "exit 0")
    config = tmp_path / "config.toml"
    config.write_text(
        "[auto]\nlow = [\"copilot\", \"codex\", \"agy\"]\n"
        "medium = [\"agy\", \"opencode\"]\n"
        "[quota]\ncopilot_min_credits = 20\nagy_min_percent = 15\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.update({
        "HOME": str(tmp_path),
        "AI_TEAM_CONFIG": str(config),
        "AI_RUN_SKIP_CODEX": "0",
        "PATH": f"{bindir}:{os.environ['PATH']}",
    })
    result = subprocess.run([sys.executable, str(SCRIPT)], text=True, capture_output=True,
                            env=env, check=False)
    assert result.returncode == 0
    assert "Detected CLIs" in result.stdout
    assert "opencode     yes" in result.stdout
    assert "Config: $AI_TEAM_CONFIG (found)" in result.stdout
    assert "low    agy" in result.stdout
    assert "medium agy, opencode" in result.stdout
