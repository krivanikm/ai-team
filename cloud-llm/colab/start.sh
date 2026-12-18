#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
key=$HOME/.config/ai-team/cloud-llm.key
cache=$HOME/.cache/ai-team/cloud/colab.url
session=cloud-llm-t4
python3 ../keycheck.py
mkdir -p "${cache%/*}"
if [[ $(./status.sh) == up\ * ]]; then
    cat "$cache"
    exit 0
fi
rm -f "$cache"
colab new -s "$session" --gpu T4 >&2
trap './stop.sh >&2' EXIT
trap 'exit 130' INT TERM
colab upload -s "$session" "$key" /content/cloud-llm.key >&2
colab upload -s "$session" runtime.sh /content/runtime.sh >&2
colab exec -s "$session" --timeout 60 <<'CELL' >&2
%%bash
set -eu
cd /content
chmod 600 cloud-llm.key
nohup bash runtime.sh >runtime.log 2>&1 </dev/null &
echo $! >runtime.pid
CELL
result=$(colab exec -s "$session" --timeout 960 <<'CELL'
%%bash
cd /content
for ((i=0;i<450;i++)); do
    if [[ -s ready ]]; then cat ready; exit; fi
    if ! kill -0 "$(cat runtime.pid)" 2>/dev/null; then break; fi
    sleep 2
done
tail -n 30 runtime.log server.log tunnel.log 2>/dev/null || true
CELL
)
if ! [[ $result =~ https://[a-z0-9-]+\.trycloudflare\.com ]]; then
    printf '%s\n' "$result" >&2
    exit 1
fi
url=${BASH_REMATCH[0]}
for ((i=0;i<90;i++)); do
    if ./status.sh "$url" | grep -q '^up '; then
        printf '%s\n' "$url" >"$cache"
        trap - EXIT INT TERM
        printf '%s\n' "$url"
        exit 0
    fi
    sleep 2
done
echo "Tunnel not ready" >&2
exit 1
