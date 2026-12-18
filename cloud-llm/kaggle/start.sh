#!/usr/bin/env python3
import contextlib
import fcntl
import hashlib
import hmac
import http.client
import json
import os
import queue
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root.parent))
from keycheck import load_key

try:
    key = load_key()
except ValueError as error:
    raise SystemExit(str(error)) from error

meta = root / "kernel-metadata.json"


def username():
    name = os.getenv("KAGGLE_USERNAME")
    if not name:
        config = Path(os.getenv("KAGGLE_CONFIG_DIR") or Path.home() / ".kaggle") / "kaggle.json"
        name = json.loads(config.read_text())["username"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("Invalid Kaggle username")
    return name


metadata = json.loads(meta.read_text())
metadata["id"] = metadata["id"].replace("{username}", username())
slug = metadata["id"]
cache = Path.home() / ".cache/ai-team/cloud/kaggle.url"
digest = hashlib.sha256(key.encode()).digest()
pattern = r"https://[a-z0-9-]+\.trycloudflare\.com"


def request(url, path, body=None, timeout=8):
    if not re.fullmatch(pattern, url):
        raise ValueError("Invalid tunnel URL")
    headers = {"Content-Type": "application/json"}
    if not path.startswith("/proof?"):
        headers["Authorization"] = "Bearer " + key
    with contextlib.closing(http.client.HTTPSConnection(url[8:], timeout=timeout)) as conn:
        conn.request("GET" if body is None else "POST", path,
                     None if body is None else json.dumps(body), headers)
        resp = conn.getresponse()
        data = resp.read().decode()
        if resp.status != 200:
            raise OSError(f"{path.split('?')[0]}: HTTP {resp.status}")
        return data


def verify(url):
    nonce = secrets.token_hex(24)
    if not hmac.compare_digest(request(url, "/proof?nonce=" + nonce), hmac.digest(digest, nonce.encode(), "sha256").hex()):
        raise ValueError("Tunnel identity mismatch")


def cached():
    url = cache.read_text().strip()
    verify(url)
    return url


def models(url):
    return [m["id"] for m in json.loads(request(url, "/v1/models"))["data"]]


def cli(*args):
    return subprocess.check_output(["kaggle", "kernels", *args], text=True, timeout=50).strip()


def running(ref, allow_new=False):
    try:
        status = cli("status", ref)
    except subprocess.CalledProcessError as exc:
        if allow_new and "Cannot access kernel" in exc.output:
            return False
        raise
    print(status, file=sys.stderr)
    return not re.search(r"\b(COMPLETE|ERROR|CANCELLED|CANCELED|FAILED)\b", status)


def push(model):
    with tempfile.TemporaryDirectory(dir=root) as folder:
        stage = Path(folder)
        (stage / meta.name).write_text(json.dumps(metadata, indent=2))
        script = (root / "kernel.py").read_text().replace("__KEY_DIGEST__", digest.hex())
        script = script.replace('MODEL = "qwen3.6-35b"', f'MODEL = "{model}"')
        (stage / "kernel.py").write_text(script)
        result = cli("push", "-p", folder, "-t", "21600", "--accelerator", "NvidiaTeslaT4")
    print(result, file=sys.stderr)
    version = re.search(r"Kernel version (\d+) successfully pushed", result)
    if not version:
        raise RuntimeError("Kernel push failed")
    return slug + "/" + version[1]


@contextlib.contextmanager
def logs(ref):
    q = queue.Queue()
    proc = subprocess.Popen(["kaggle", "kernels", "logs", "-f", ref], stdout=subprocess.PIPE, text=True)

    def read():
        for line in proc.stdout:
            print(line.rstrip(), file=sys.stderr, flush=True)
            match = re.search("CLOUD_URL (" + pattern + ")", line)
            if match:
                q.put(match[1])
        q.put(None)

    threading.Thread(target=read, daemon=True).start()
    try:
        yield q
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def stop(url):
    verify(url)
    print(request(url, "/stop", {}), file=sys.stderr)
    cache.unlink(missing_ok=True)


def confirm_stop():
    deadline = time.monotonic() + 90
    while running(slug):
        if time.monotonic() > deadline:
            raise TimeoutError("Kaggle has not confirmed shutdown")
        time.sleep(5)


def start(model):
    started = time.monotonic()
    if cache.exists():
        try:
            url = cached()
            loaded = models(url)
        except (OSError, http.client.HTTPException):
            pass
        else:
            if model not in loaded:
                raise RuntimeError("Stop the existing model first")
            print(url)
            return
    if running(slug, allow_new=True):
        raise RuntimeError("Kernel already running; check kaggle kernels logs -f " + slug)
    cache.unlink(missing_ok=True)
    ref = push(model)
    url = None
    try:
        with logs(ref) as stream:
            deadline = time.monotonic() + 200
            while time.monotonic() < deadline:
                try:
                    url = stream.get(timeout=15)
                    if not url:
                        raise RuntimeError("Log stream ended before tunnel opened")
                    break
                except queue.Empty:
                    if not running(ref):
                        raise RuntimeError("Kernel exited")
            if not url:
                raise TimeoutError("No tunnel")
            time.sleep(6)
            booted = False
            deadline = time.monotonic() + 1050
            while time.monotonic() < deadline:
                try:
                    if not booted:
                        verify(url)
                        request(url, "/start", {})
                        booted = True
                    if json.loads(request(url, "/v1/health"))["status"] == "ok" and model in models(url):
                        print(request(url, "/vram").strip(), file=sys.stderr)
                        print(f"Ready in {time.monotonic() - started:.1f}s", file=sys.stderr)
                        cache.parent.mkdir(parents=True, exist_ok=True)
                        cache.write_text(url + "\n")
                        print(url)
                        return
                except (OSError, http.client.HTTPException) as exc:
                    if not booted or str(exc) != "/v1/health: HTTP 503":
                        print(exc, file=sys.stderr)
                try:
                    if stream.get(timeout=5) is None:
                        raise RuntimeError("Remote log stream ended")
                except queue.Empty:
                    pass
            raise TimeoutError("Server not ready")
    except BaseException:
        if url:
            with contextlib.suppress(Exception):
                stop(url)
        raise


def bench():
    url = cached()
    model = models(url)[0]
    print("models:", model)
    task = {"model": model, "temperature": 0, "max_tokens": 256, "stream": False,
            "messages": [{"role": "user", "content": "Call get_weather for Paris now. Do not answer directly."}],
            "tools": [{"type": "function", "function": {"name": "get_weather", "parameters": {
                "type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]}
    reply = json.loads(request(url, "/v1/chat/completions", task, 115))
    call = reply["choices"][0]["message"]["tool_calls"][0]["function"]
    if call["name"] != "get_weather" or "Paris" not in json.loads(call["arguments"])["city"]:
        raise RuntimeError("Incorrect tool call")
    print("tool_call:", call)
    task.pop("tools")
    task["messages"][0]["content"] = "Explain how a compiler optimizes loops in detail, at least 500 words."
    t = time.monotonic()
    reply = json.loads(request(url, "/v1/chat/completions", task, 115))
    elapsed = time.monotonic() - t
    n = reply["usage"]["completion_tokens"]
    print(f"{n} tokens, {elapsed:.2f}s, {n / elapsed:.2f} tok/s end-to-end", reply.get("timings", {}))
    print(request(url, "/vram").strip())


os.umask(0o077)
signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
action = sys.argv[1:] or ["qwen3.6-35b"]
if action == ["--status"]:
    try:
        url = cached()
        if not models(url):
            raise RuntimeError()
        print("up", url)
    except (OSError, ValueError, RuntimeError, KeyError, http.client.HTTPException):
        print("down")
elif action == ["--stop"]:
    if cache.exists():
        try:
            stop(cache.read_text().strip())
            confirm_stop()
        except Exception:
            if running(slug):
                raise
            cache.unlink(missing_ok=True)
    elif running(slug):
        with logs(slug) as stream:
            url = stream.get(timeout=130)
            if url:
                stop(url)
                confirm_stop()
            elif running(slug):
                raise RuntimeError("Tunnel unavailable; stop the kernel on Kaggle")
elif action == ["--bench"]:
    bench()
elif action in (["qwen3.6-35b"], ["gpt-oss-20b"]):
    with meta.open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        start(action[0])
else:
    sys.exit("usage: start.sh [qwen3.6-35b|gpt-oss-20b|--bench]")
