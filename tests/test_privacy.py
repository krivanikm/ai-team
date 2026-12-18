import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

HOME_PATH = re.compile(r"/home/[a-z]")
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
EMAIL = re.compile(
    r"[A-Za-z0-9._%+\-]+" + "@" + r"[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"
)
SECRETS = [
    re.compile(r"sk-[A-Za-z0-9]{16,}"),
    re.compile("gh" + "p_[A-Za-z0-9]{16,}"),
    re.compile(r"hf_[A-Za-z0-9]{20,}"),
    re.compile("KG" + "AT_[A-Za-z0-9]{20,}"),
]


def tracked_files():
    try:
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        result = None
    if result is not None and result.stdout:
        names = [name for name in result.stdout.split("\0") if name]
        return [ROOT / name for name in names]
    files = []
    for path in ROOT.rglob("*"):
        if path.is_file() and ".git" not in path.parts:
            files.append(path)
    return sorted(files)


def is_private_ipv4(value):
    parts = [int(part) for part in value.split(".")]
    if any(part > 255 for part in parts):
        return False
    if parts == [127, 0, 0, 1]:
        return False
    if parts[0] == 10:
        return True
    if parts[0] == 172 and 16 <= parts[1] <= 31:
        return True
    if parts[0] == 192 and parts[1] == 168:
        return True
    return False


def is_placeholder_email(value):
    return value.lower().startswith("noreply@")


def scan_line(line):
    if HOME_PATH.search(line):
        return True
    for match in IPV4.finditer(line):
        if is_private_ipv4(match.group(0)):
            return True
    for match in EMAIL.finditer(line):
        if not is_placeholder_email(match.group(0)):
            return True
    for pattern in SECRETS:
        if pattern.search(line):
            return True
    return False


def test_no_private_data():
    hits = []
    for path in tracked_files():
        relative = path.relative_to(ROOT).as_posix()
        text = path.read_bytes().decode("utf-8", "replace")
        for number, line in enumerate(text.splitlines(), 1):
            if scan_line(line):
                hits.append(f"{relative}:{number}")
    assert not hits, "private data found:\n" + "\n".join(hits)
