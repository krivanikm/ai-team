#!/usr/bin/env python3
from pathlib import Path
import stat
import sys


MESSAGE = "Create it with: umask 077; openssl rand -hex 32 > ~/.config/ai-team/cloud-llm.key"


def load_key(path=None):
    path = Path(path) if path is not None else Path.home() / ".config/ai-team/cloud-llm.key"
    try:
        key = path.read_text(encoding="utf-8").strip()
        mode = path.stat().st_mode
    except (OSError, UnicodeError) as error:
        raise ValueError(MESSAGE) from error
    if len(key) < 32 or stat.S_IMODE(mode) & 0o077:
        raise ValueError(MESSAGE)
    return key


def main():
    try:
        load_key()
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
