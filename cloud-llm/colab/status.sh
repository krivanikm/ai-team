#!/usr/bin/env bash
set -uo pipefail
cache=$HOME/.cache/ai-team/cloud/colab.url
key=$HOME/.config/ai-team/cloud-llm.key
url=${1:-}
if [[ -z $url && -s $cache ]]; then read -r url <"$cache"; fi
if [[ -s $key && $url =~ ^https://[a-z0-9-]+\.trycloudflare\.com$ ]] &&
    printf 'Authorization: Bearer %s\n' "$(<"$key")" |
    curl -qfs --max-time 8 -H @- -H 'Content-Type: application/json' \
        --data '{"model":"gpt-oss-20b","messages":[{"role":"user","content":"ping"}],"max_tokens":1,"stream":false}' \
        "$url/v1/chat/completions" >/dev/null 2>&1; then
    echo "up $url"
else
    echo down
fi
