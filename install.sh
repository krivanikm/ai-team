#!/usr/bin/env bash
set -eu
root=${BASH_SOURCE[0]}
[[ $root == */* ]] || root=./$root
exec python3 "${root%/*}/tools/install.py" "$@"
