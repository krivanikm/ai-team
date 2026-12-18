import asyncio
import hashlib
import hmac
import os
import re
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import aiohttp
from aiohttp import web

VERIFY = bytes.fromhex("__KEY_DIGEST__")
MODEL = "qwen3.6-35b"
MODELS = {
    "qwen3.6-35b": (
        "lmstudio-community/Qwen3.6-35B-A3B-GGUF/resolve/68a34855558af61cbef0324d31f411be8a506b08/Qwen3.6-35B-A3B-Q4_K_M.gguf",
        21166757728,
        "4ac6a06bce551257267f49ad2226f8671a22519ccc1a4dde9d5b433d1f2a410d",
    ),
    "gpt-oss-20b": (
        "ggml-org/gpt-oss-20b-GGUF/resolve/41e8a94d15d62070b36cf4553a0250717ecf46b8/gpt-oss-20b-MXFP4.gguf",
        12109566624,
        "27cd6c432c7672cb812a92f611cf3ba7bbc35928262bb1e1253ff4ee6ae35901",
    ),
}
LLAMA = "https://github.com/ggml-org/llama.cpp/releases/download/b13468/"
ARCHIVE = "llama-b13468-bin-ubuntu-cuda-12.8-x64.tar.gz"
ORIGIN = "http://127.0.0.2:8080"


async def run(*cmd):
    p = await asyncio.create_subprocess_exec(*cmd)
    try:
        if await p.wait():
            raise RuntimeError(f"{cmd[0]} failed: {p.returncode}")
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()


async def model_download(url, dest, size):
    async def part(start, end):
        for attempt in range(4):
            try:
                async with session.get(url, headers={"Range": f"bytes={start}-{end}"}) as resp:
                    if resp.status != 206 or resp.headers.get("Content-Range") != f"bytes {start}-{end}/{size}":
                        raise OSError(f"Unexpected range response: {resp.status}")
                    async for chunk in resp.content.iter_chunked(1024 * 1024):
                        if os.pwrite(f.fileno(), chunk, start) != len(chunk):
                            raise OSError("Short write")
                        start += len(chunk)
                    if start != end + 1:
                        raise OSError("Incomplete range")
                    print(f"Downloaded through byte {end}", flush=True)
                    return
            except (aiohttp.ClientError, OSError):
                if attempt == 3:
                    raise
                await asyncio.sleep(2**attempt)

    timeout = aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=45)
    async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
        with dest.open("wb") as f:
            async with asyncio.TaskGroup() as group:
                for i in range(8):
                    group.create_task(part(size * i // 8, size * (i + 1) // 8 - 1))


async def download(url, dest, digest, size=None):
    if size:
        await model_download(url, dest, size)
    else:
        await run("curl", "-fsSL", "--retry", "3", "--connect-timeout", "15",
                  "--speed-limit", "10000", "--speed-time", "40", "-o", dest, url)
    with dest.open("rb") as f:
        actual = await asyncio.to_thread(hashlib.file_digest, f, "sha256")
    if actual.hexdigest() != digest:
        raise RuntimeError(f"Bad digest: {dest.name}")
    print("Verified", dest.name, flush=True)


async def prepare(root):
    path, size, digest = MODELS[MODEL]
    await asyncio.gather(
        download("https://huggingface.co/" + path, root / "model.gguf", digest, size),
        download(LLAMA + ARCHIVE, root / ARCHIVE, "c09ce103b527ce6692c755b1bb18e17556d17de6c0bed94c7421fb743fff3c4d"),
        download(LLAMA + "cudart-" + ARCHIVE, root / "cuda.tar.gz", "a948f26ea9c8696c548778de76bd15af3680e74b0de7e2a71484aa1fe0c70531"),
    )
    for archive in (ARCHIVE, "cuda.tar.gz"):
        await run("tar", "-xzf", root / archive, "--strip-components=1", "-C", root)


async def tunnel(root):
    exe = root / "cloudflared"
    await download("https://github.com/cloudflare/cloudflared/releases/download/2026.12.2/cloudflared-linux-amd64",
                   exe, "758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2")
    exe.chmod(0o700)
    p = await asyncio.create_subprocess_exec(
        exe, "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", "http://localhost:8080",
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        async for line in p.stderr:
            match = re.search(rb"https://[a-z0-9-]+\.trycloudflare\.com", line)
            if match:
                print("CLOUD_URL", match.group().decode(), flush=True)
            elif b"ERR" in line or b"Registered tunnel" in line:
                print(line.decode().strip(), flush=True)
        raise RuntimeError(f"Tunnel stopped: {await p.wait()}")
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()


async def gpu_info():
    return await asyncio.to_thread(subprocess.check_output, ["nvidia-smi", "--query-gpu=name,memory.used,memory.total",
                                                           "--format=csv,noheader"], text=True)


async def main(root):
    gpus = (await gpu_info()).splitlines()
    print("GPU:", gpus, flush=True)
    if len(gpus) != 2 or not all("T4" in gpu for gpu in gpus):
        raise RuntimeError("Expected 2x T4")
    key = asyncio.Future()
    stop = asyncio.Event()
    last = time.monotonic()
    active = 0

    async def route(req):
        nonlocal last, active
        if req.path == "/proof":
            nonce = req.query.get("nonce", "")
            return web.Response(text=hmac.digest(VERIFY, nonce.encode(), "sha256").hex())
        auth = req.headers.get("Authorization", "")
        token = auth.removeprefix("Bearer ")
        if not auth.startswith("Bearer ") or not hmac.compare_digest(hashlib.sha256(token.encode()).digest(), VERIFY):
            raise web.HTTPUnauthorized()
        if req.method == "POST" and req.path == "/stop":
            stop.set()
            return web.Response(text="stopping")
        if req.method == "POST" and req.path == "/start":
            if not key.done():
                key.set_result(token)
            return web.Response(text="starting")
        if req.path == "/vram":
            return web.Response(text=await gpu_info())
        if not req.path.startswith("/v1/"):
            raise web.HTTPNotFound()
        active += 1
        try:
            headers = {"Authorization": auth, "Content-Type": req.content_type, "Accept-Encoding": "identity"}
            async with client.request(req.method, ORIGIN + req.raw_path, headers=headers,
                                      data=await req.read(), allow_redirects=False) as upstream:
                resp = web.StreamResponse(status=upstream.status, headers={"Content-Type": upstream.headers["Content-Type"]})
                await resp.prepare(req)
                async for chunk in upstream.content.iter_any():
                    await resp.write(chunk)
                return resp
        except aiohttp.ClientConnectorError:
            raise web.HTTPServiceUnavailable()
        finally:
            active -= 1
            if req.method == "POST":
                last = time.monotonic()

    async def serve():
        nonlocal last
        token = await asyncio.wait_for(key, timeout=160)
        print("Downloading", MODEL, flush=True)
        await asyncio.wait_for(prepare(root), timeout=900)
        proc = await asyncio.create_subprocess_exec(
            root / "llama-server", "--model", root / "model.gguf", "--host", "127.0.0.2", "--port", "8080",
            "--alias", MODEL, "--jinja", "--reasoning", "off", "--no-webui", "--ctx-size", "32768",
            "--parallel", "1", "--split-mode", "layer", "--tensor-split", "1,1", "-ngl", "all", "-fa", "on",
            env={**os.environ, "LLAMA_API_KEY": token, "LD_LIBRARY_PATH": f"{root}:{os.getenv('LD_LIBRARY_PATH', '')}"},
            stderr=asyncio.subprocess.PIPE,
        )
        last = time.monotonic()
        try:
            async for line in proc.stderr:
                if re.search(rb"(CUDA[01]|offloaded|error|failed|listening|loaded model|warning)", line, re.IGNORECASE):
                    print(line.decode(errors="replace").strip().replace(token, "[redacted]"), flush=True)
            raise RuntimeError(f"llama-server stopped: {await proc.wait()}")
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    async def watchdog():
        while active or time.monotonic() - last < 1200:
            await asyncio.sleep(2)
        print("Idle timeout", flush=True)

    app = web.Application(client_max_size=16 * 1024**2)
    app.router.add_route("*", "/{path:.*}", route)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 8080).start()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1200)) as client:
        jobs = [asyncio.create_task(f) for f in (tunnel(root), serve(), watchdog(), stop.wait())]
        try:
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for job in done:
                job.result()
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            await runner.cleanup()


with tempfile.TemporaryDirectory(dir="/tmp") as tmp, ThreadPoolExecutor(max_workers=1) as pool:
    pool.submit(asyncio.run, main(Path(tmp))).result()
