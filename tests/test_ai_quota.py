import json
import os
from pathlib import Path
import subprocess
import sys


SCRIPT = Path(__file__).parents[1] / "bin" / "ai-quota"


def make_cli(directory, name, body):
    path = directory / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def run_quota(tmp_path, *args):
    env = os.environ.copy()
    env.update({
        "HOME": str(tmp_path),
        "AI_TEAM_CACHE": str(tmp_path / "cache"),
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
    })
    return subprocess.run([sys.executable, str(SCRIPT), *args], text=True, capture_output=True,
                          env=env, check=False)


def test_unknown_quota_is_null_and_cached(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    make_cli(bindir, "gh", "exit 1")
    make_cli(bindir, "agy", "exit 1")

    first = run_quota(tmp_path, "--json", "--refresh")
    data = json.loads(first.stdout)
    assert data == {
        "copilot_remaining": None,
        "copilot_entitlement": None,
        "copilot_reset": None,
        "agy_percent": None,
    }

    make_cli(bindir, "gh", "printf '{\\\"quota_snapshots\\\":{\\\"premium_interactions\\\":{\\\"remaining\\\":80,\\\"entitlement\\\":100}}}'")
    make_cli(bindir, "agy", "printf '95% remaining\\n'")
    second = run_quota(tmp_path, "--json")
    assert json.loads(second.stdout) == data


def test_quota_parses_copilot_and_agy_remaining(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    make_cli(
        bindir,
        "gh",
        "printf '%s' '{\"quota_snapshots\":{\"premium_interactions\":{\"remaining\":61,\"entitlement\":200,\"reset_date\":\"tomorrow\"}}}'",
    )
    make_cli(bindir, "agy", "printf '%s\\n' '80% remaining'")
    result = run_quota(tmp_path, "--json", "--refresh")
    assert result.returncode == 0
    assert json.loads(result.stdout) == {
        "copilot_remaining": 61,
        "copilot_entitlement": 200,
        "copilot_reset": "tomorrow",
        "agy_percent": 80.0,
    }
