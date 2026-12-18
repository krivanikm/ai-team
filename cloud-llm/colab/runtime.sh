#!/usr/bin/env bash
set -euo pipefail
umask 077
cd /content
[[ -n ${TBE_RUNTIME_ADDR:-} && -s cloud-llm.key ]]
nvidia-smi --query-gpu=name,memory.free,driver_version --format=csv
port=$(python3 - <<'PY'
import socket
with socket.socket() as sock:
    try:
        sock.bind(("127.0.0.1", 8080))
    except OSError:
        sock.bind(("127.0.0.1", 0))
    print(sock.getsockname()[1])
PY
)
echo "llama-server port: $port"
download() {
    curl -fsSL --retry 3 --connect-timeout 15 --max-time 600 -o "$1" "$2"
    printf '%s  %s\n' "$3" "$1" | sha256sum -c -
}
release=https://github.com/ggml-org/llama.cpp/releases/download/b13468
archive=llama-b13468-bin-ubuntu-cuda-12.8-x64.tar.gz
download model.gguf https://huggingface.co/ggml-org/gpt-oss-20b-GGUF/resolve/41e8a94d15d62070b36cf4553a0250717ecf46b8/gpt-oss-20b-MXFP4.gguf \
    27cd6c432c7672cb812a92f611cf3ba7bbc35928262bb1e1253ff4ee6ae35901 &
model=$!
download cloudflared https://github.com/cloudflare/cloudflared/releases/download/2026.12.2/cloudflared-linux-amd64 \
    758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2 &
cloud=$!
download server.tar.gz "$release/$archive" c09ce103b527ce6692c755b1bb18e17556d17de6c0bed94c7421fb743fff3c4d
tar -xzf server.tar.gz
bin=$(dirname "$(find . -name llama-server -type f -print -quit)")
export LD_LIBRARY_PATH="$PWD/$bin:${LD_LIBRARY_PATH:-}"
if ldd "$bin/libggml-cuda.so" | grep -q 'not found'; then
    download cudart.tar.gz "$release/cudart-$archive" a948f26ea9c8696c548778de76bd15af3680e74b0de7e2a71484aa1fe0c70531
    tar -xzf cudart.tar.gz
    export LD_LIBRARY_PATH="$PWD/$(dirname "$(find . -name 'libcublas.so.12*' -print -quit)"):$LD_LIBRARY_PATH"
fi
"$bin/llama-server" --list-devices 2>&1 | grep CUDA0
wait "$cloud"
chmod 700 cloudflared
wait "$model"
touch activity
record() {
    while IFS= read -r line; do
        printf '%s\n' "$line"
        case "$line" in
            *"processing task,"*|*"prompt processing,"*|*"n_gen ="*|*"stop processing:"*) touch activity ;;
        esac
    done >server.log
}
"$bin/llama-server" -m model.gguf --alias gpt-oss-20b --api-key-file cloud-llm.key \
    --host 127.0.0.1 --port "$port" --no-webui --jinja --reasoning-effort low \
    -c 32768 -np 1 -ngl all -fa on -b 512 -ub 256 > >(record) 2>&1 &
server=$!
until curl -fs --max-time 3 "http://127.0.0.1:$port/health" >/dev/null; do
    kill -0 "$server"
    sleep 1
done
kill -0 "$server"
./cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$port" >tunnel.log 2>&1 &
tunnel=$!
until grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' tunnel.log >ready.tmp; do
    kill -0 "$tunnel"
    sleep 1
done
mv ready.tmp ready
touch activity
while kill -0 "$server" 2>/dev/null && kill -0 "$tunnel" 2>/dev/null; do
    sleep 10
    if (( $(date +%s) - $(stat -c %Y activity) >= 1200 )); then break; fi
done
kill "$server" "$tunnel" 2>/dev/null || true
until python3 -c 'from google.colab import runtime; runtime.unassign()'; do sleep 15; done
