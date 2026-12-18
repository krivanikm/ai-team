import fcntl
import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "bin/ai-run"


@pytest.fixture
def run(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python3").symlink_to(sys.executable)
    for name in ("ai-quota", "ai-usage", "agy", "opencode", "copilot", "codex", "claude"):
        (bin_dir / name).symlink_to(ROOT / "tests/stubs/worker")
    cache = tmp_path / "cache"
    config = tmp_path / "config.toml"

    def invoke(*args, responses=(), quota=None, **extra):
        env = {
            "PATH": str(bin_dir),
            "HOME": str(tmp_path),
            "AI_TEAM_CONFIG": str(config),
            "AI_TEAM_CACHE": str(cache),
            "STUB_RESPONSES": json.dumps(responses),
            "STUB_QUOTA": json.dumps(quota or {}),
            **extra,
        }
        return subprocess.run(
            [RUN, *args], env=env, cwd=tmp_path, text=True, capture_output=True, timeout=8
        )

    invoke.config = config
    invoke.cache = cache
    invoke.home = tmp_path
    invoke.calls = lambda: [json.loads(line) for line in (cache / "calls.jsonl").read_text().splitlines()]
    return invoke


@pytest.mark.parametrize(("level", "expected"), [
    ("low", "opencode"), ("medium", "agy"), ("high", "codex"), ("xhigh", "codex")
])
def test_default_auto_chain(run, level, expected):
    result = run("auto", "--level", level, "task")
    assert result.returncode == 0, result.stderr
    assert [call["worker"] for call in run.calls()] == [expected]


def test_attempts_and_summary(run):
    prompt = "Keep {model} literal\n\tand " + "x" * 70
    output = "\n".join(["AI Credits 42", "AI Credits 0.75"] + [str(i) for i in range(60)])
    result = run("copilot", prompt, responses=[{"output": output}], AI_RUN_LABEL="batch")
    assert result.returncode == 0, result.stderr
    call, = run.calls()
    assert call["args"][:2] == ["-p", prompt]
    assert "--model" not in call["args"]
    worker, model, start, label, cwd = call["marker"].split("\t")
    assert (worker, model, label, cwd) == ("copilot", "auto", "batch", str(run.home))
    assert start.isdigit()
    assert not list((run.cache / "running").iterdir())
    log, = (run.cache / "logs").glob("*.log")
    assert log.read_text() == output + "\n"
    lines = result.stdout.splitlines()
    assert lines[:2] == [
        f">>> copilot auto (level medium, kind code) in {run.home}", f">>> log: {log}"
    ]
    assert lines[2:-1] == [str(i) for i in range(60)]
    assert re.fullmatch(r"<<< copilot auto \| \d+s \| exit 0 \| credits 0\.75 \| " + re.escape(str(log)), lines[-1])
    row = (run.cache / "runs.tsv").read_text().splitlines()[0].split("\t")
    assert row[1:4] == ["copilot", "auto", cwd]
    assert row[4] in lines[-1]
    assert row[5:] == ["0", "0.75", prompt[:70].replace("\n\t", "  ")]


def test_rate_limit_tries_models_then_workers(run):
    run.config.write_text("""
[auto]
medium = ["opencode", "copilot"]
[workers.opencode.models]
default = ["first", "second"]
""")
    result = run("auto", "task", responses=[
        {"output": "Rate limit reached", "rc": 1}, {"output": "Error: RESOURCE_EXHAUSTED"}
    ])
    assert result.returncode == 0, result.stderr
    first, second, third = run.calls()
    assert [first["args"][4], second["args"][4]] == ["first", "second"]
    assert third["worker"] == "copilot"
    assert len((run.cache / "runs.tsv").read_text().splitlines()) == 3
    assert len(list((run.cache / "logs").iterdir())) == 3
    assert result.stdout.count("<<< ") == 1
    assert "<<< copilot auto | " in result.stdout


def test_exhaustion(run):
    result = run("opencode", "task", responses=[
        {"output": "HTTP 429", "rc": 1}, {"output": "Too many requests", "rc": 2}
    ])
    assert result.returncode == 3
    assert len(run.calls()) == 2
    last = result.stdout.splitlines()[-1]
    assert last.startswith("<<< exhausted (last: opencode opencode/big-pickle) -> use a stronger fallback | ")
    assert Path(last.split(" | ")[-1]).read_text() == "Too many requests\n"


def test_ordinary_failure_does_not_retry(run):
    result = run("auto", "task", responses=[{"output": "invalid input", "rc": 7}])
    assert result.returncode == 7
    assert len(run.calls()) == 1
    assert " | exit 7 | credits - | " in result.stdout.splitlines()[-1]


@pytest.mark.parametrize(("credits", "percent", "expected"), [
    (None, None, "copilot"), (19, None, "agy"), (20, 0, "copilot"),
    (19.5, 15, "agy"), (0, 14, "claude"), ("0", 0, "copilot")
])
def test_quota_skip_only_for_numbers_below_threshold(run, credits, percent, expected):
    run.config.write_text('[auto]\nmedium = ["copilot", "agy", "claude"]\n')
    result = run("auto", "task", quota={"copilot_remaining": credits, "agy_percent": percent})
    assert result.returncode == 0, result.stderr
    assert [call["worker"] for call in run.calls()] == [expected]


def test_custom_thresholds(run):
    run.config.write_text("""
[auto]
medium = ["copilot", "agy", "claude"]
[quota]
copilot_min_credits = 30
agy_min_percent = 25
""")
    result = run("auto", "task", quota={"copilot_remaining": 21, "agy_percent": 20})
    assert result.returncode == 0
    assert [call["worker"] for call in run.calls()] == ["claude"]


@pytest.mark.parametrize("env", [{"AI_RUN_SKIP_CODEX": "1"}, {"STUB_USAGE_RC": "0"}])
def test_auto_skips_codex_but_direct_does_not(run, env):
    run.config.write_text('[auto]\nmedium = ["codex"]\n')
    result = run("auto", "task", **env)
    assert result.returncode == 3
    assert result.stdout.splitlines()[-1] == "<<< exhausted (last: none) -> use a stronger fallback | -"
    assert not (run.cache / "runs.tsv").exists()
    direct = run("codex", "task", **env)
    assert direct.returncode == 0
    assert run.calls()[0]["worker"] == "codex"


def test_creative_variant_and_copilot_model_flag(run):
    result = run("opencode", "--kind", "creative", "task")
    assert result.returncode == 0
    assert "opencode/deepseek-v4.1-flash-free#creative" in run.calls()[0]["args"]
    result = run("copilot", "--model", "custom", "task")
    assert result.returncode == 0
    assert run.calls()[1]["args"][-2:] == ["--model", "custom"]


@pytest.mark.parametrize(("kind", "level", "expected"), [
    ("creative", "low", "exact"), ("creative", "high", "specific"),
    ("creative", "medium", "generic"), ("vision", "high", "level"),
    ("vision", "low", "fallback"), ("code", "high", "kind")
])
def test_model_lookup(run, kind, level, expected):
    run.config.write_text("""
[workers.opencode.models]
"creative.low" = ["exact"]
"text.high" = ["specific"]
text = ["generic"]
code = ["kind"]
high = ["level"]
default = ["fallback"]
""")
    result = run("opencode", "--kind", kind, "--level", level, "task")
    assert result.returncode == 0
    assert expected in run.calls()[0]["args"]


@pytest.mark.parametrize(("options", "model", "effort"), [
    ([], "demo", "high"), (["--effort", "low"], "demo", "low"),
    (["--model", "manual"], "manual", "medium")
])
def test_command_and_effort(run, options, model, effort):
    run.config.write_text("""
[workers.codex]
command = ["codex", "--effort={effort}", "{model}", "{prompt}"]
[workers.codex.models]
default = ["demo:high"]
""")
    result = run("codex", *options, "task")
    assert result.returncode == 0
    assert run.calls()[0]["args"] == [f"--effort={effort}", model, "task"]
    assert f"<<< codex {model}:{effort} | " in result.stdout


@pytest.fixture
def endpoint():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"data":[{"id":"present"}]}')

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", requests
        finally:
            server.shutdown()
            thread.join()


def local_config(run, options, variants=None):
    run.config.write_text("""
[auto]
medium = ["local", "claude"]
[workers.local]
models = ["lan/missing", "lan/present"]
opencode_config = "~/opencode.json"
""")
    config = {"provider": {"lan": {"options": options}}}
    if variants is not None:
        config["providers"] = {"lan": {"models": {"present": {"variants": variants}}}}
    (run.home / "opencode.json").write_text(json.dumps(config))


def test_offline_local(run):
    with HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler, bind_and_activate=False) as server:
        server.server_bind()
        local_config(run, {"baseURL": f"http://127.0.0.1:{server.server_port}/v1"})
        result = run("local", "task")
    assert result.returncode == 3
    assert "endpoint unavailable" in result.stdout
    assert not (run.cache / "runs.tsv").exists()


@pytest.mark.parametrize(("variants", "suffix"), [
    (None, ""), ({"creative": {}}, "#creative"), ([{"id": "creative"}], "#creative")
])
def test_online_local_creative(run, endpoint, variants, suffix):
    url, requests = endpoint
    local_config(run, {"baseURL": url}, variants)
    result = run("local", "--kind", "creative", "task")
    assert result.returncode == 0, result.stderr
    assert "model not listed" in result.stdout
    assert requests == [("/v1/models", None)]
    assert f"lan/present{suffix}" in run.calls()[0]["args"]


def test_default_local_path_and_provider_variants(run, endpoint):
    path = run.home / ".config/opencode/opencode.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"provider": {"lan": {
        "options": {"baseURL": endpoint[0]},
        "models": {"present": {"variants": {"creative": {}}}},
    }}}))
    result = run("local", "--kind", "creative", "--model", "lan/present", "task")
    assert result.returncode == 0
    assert "lan/present#creative" in run.calls()[0]["args"]


@pytest.mark.parametrize("key_from_file", [True, False])
def test_local_key_and_url_resolution(run, endpoint, key_from_file):
    url, requests = endpoint
    value = os.urandom(8).hex()
    (run.home / "value").write_text((value if key_from_file else url) + "\n")
    file_ref, env_ref = "{file:~/value}", "{env:STUB_VALUE}"
    local_config(run, {
        "baseURL": env_ref if key_from_file else file_ref,
        "apiKey": file_ref if key_from_file else env_ref,
    })
    result = run("local", "--model", "lan/present", "task", STUB_VALUE=url if key_from_file else value)
    assert result.returncode == 0
    assert requests == [("/v1/models", f"Bearer {value}")]
    assert value not in result.stdout + result.stderr


def test_busy_gpu_skipped_in_auto(run, endpoint):
    local_config(run, {"baseURL": endpoint[0]})
    run.cache.mkdir()
    with (run.cache / "local.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = run("auto", "task")
    assert result.returncode == 0
    assert "GPU busy" in result.stdout
    assert run.calls()[0]["worker"] == "claude"


def test_timeout_and_marker_cleanup(run):
    result = run("claude", "task", responses=[{"delay": 10}], AI_RUN_TIMEOUT="0.3")
    assert result.returncode == 124
    assert " | exit 124 | " in result.stdout
    assert not list((run.cache / "running").iterdir())


@pytest.mark.parametrize("args", [[], ["auto"], ["unknown", "task"], ["auto", "--level", "bad", "task"]])
def test_usage_error(run, args):
    assert run(*args).returncode == 2


def test_success_output_mentioning_quota_is_not_a_rate_limit(tmp_path):
    import subprocess as sp, sys as _s
    from pathlib import Path as _P
    root = _P(__file__).resolve().parents[1]
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "opencode").write_text("#!/bin/sh\necho 'implemented quota check, 429 handling'\nexit 0\n")
    (stub / "opencode").chmod(0o755)
    env = {"PATH": f"{stub}:/usr/bin:/bin", "HOME": str(tmp_path), "AI_TEAM_CACHE": str(tmp_path / "c"), "AI_TEAM_CONFIG": str(tmp_path / "none.toml")}
    out = sp.run([_s.executable, str(root / "bin/ai-run"), "opencode", "--level", "low", "x"], env=env, capture_output=True, text=True, cwd=tmp_path)
    assert out.returncode == 0
    assert out.stdout.count(">>> opencode ") == 1
    assert "<<< opencode" in out.stdout
