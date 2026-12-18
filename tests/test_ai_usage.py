import json
import os
from pathlib import Path
import subprocess
import sys
import time


SCRIPT = Path(__file__).parents[1] / "bin" / "ai-usage"


def run_usage(tmp_path, *args, input_text=None):
    env = os.environ.copy()
    env.update({
        "HOME": str(tmp_path),
        "AI_TEAM_CACHE": str(tmp_path / "cache"),
        "CODEX_HOME": str(tmp_path / "codex"),
    })
    return subprocess.run([sys.executable, str(SCRIPT), *args], input=input_text, text=True,
                          capture_output=True, env=env, check=False)


def write_claude(tmp_path, five_hour, seven_day, reset=None):
    cache = tmp_path / "cache"
    cache.mkdir(exist_ok=True)
    window = {"used_percentage": five_hour}
    other = {"used_percentage": seven_day}
    if reset is not None:
        window["resets_at"] = reset
        other["resets_at"] = reset
    (cache / "claude-usage.json").write_text(json.dumps({
        "rate_limits": {"five_hour": window, "seven_day": other}
    }), encoding="utf-8")


def test_prefer_uses_lower_usage_and_chatgpt_on_tie(tmp_path):
    write_claude(tmp_path, 22, 40)
    result = run_usage(tmp_path, "--prefer")
    assert result.stdout.strip() == "claude"

    codex = tmp_path / "codex" / "sessions"
    codex.mkdir(parents=True)
    (codex / "session.jsonl").write_text(json.dumps({
        "type": "event_msg",
        "payload": {"type": "token_count", "info": {"rate_limits": {
            "primary": {"used_percent": 22}, "secondary": {"used_percent": 40}
        }}}
    }), encoding="utf-8")
    write_claude(tmp_path, 22, 40)
    result = run_usage(tmp_path, "--prefer")
    assert result.stdout.strip() == "chatgpt"


def test_prefer_single_known_value_uses_seventy_percent_threshold(tmp_path):
    write_claude(tmp_path, 69, 69)
    assert run_usage(tmp_path, "--prefer").stdout.strip() == "claude"
    write_claude(tmp_path, 70, 70)
    assert run_usage(tmp_path, "--prefer").stdout.strip() == "chatgpt"
    (tmp_path / "cache" / "claude-usage.json").unlink()
    assert run_usage(tmp_path, "--prefer").stdout.strip() == "chatgpt"


def test_near_limit_requires_an_unreset_window(tmp_path):
    future = time.time() + 3600
    write_claude(tmp_path, 95, 10, future)
    assert run_usage(tmp_path, "--near-limit", "claude").returncode == 0
    write_claude(tmp_path, 95, 10, time.time() - 10)
    assert run_usage(tmp_path, "--near-limit", "claude").returncode == 1


def test_capture_claude_stores_statusline_json(tmp_path):
    payload = {"rate_limits": {"five_hour": {"used_percentage": 35}}}
    result = run_usage(tmp_path, "--capture-claude", input_text=json.dumps(payload))
    assert result.returncode == 0
    saved = json.loads((tmp_path / "cache" / "claude-usage.json").read_text(encoding="utf-8"))
    assert saved["data"] == payload
