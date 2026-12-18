#!/usr/bin/env bash
set -euo pipefail
if ! result=$(colab stop -s cloud-llm-t4 2>&1); then
    if [[ $result != *"Session 'cloud-llm-t4' not found."* ]]; then
        printf '%s\n' "$result" >&2
        exit 1
    fi
fi
rm -f "$HOME/.cache/ai-team/cloud/colab.url"
