import os
import pathlib
import re
import sys


def main():
    prompt = sys.argv[4]
    cwd = pathlib.Path.cwd()
    markers = [line.strip() for line in prompt.splitlines() if line.strip().startswith("FAKE:")]
    fail = any(marker == "FAKE: fail" for marker in markers)
    notail = any(marker == "FAKE: notail" for marker in markers)
    succeed_on = 1
    for marker in markers:
        match = re.fullmatch(r"FAKE:\s*succeed_on=(\d+)", marker)
        if match:
            succeed_on = int(match.group(1))
    count_file = cwd / ".fake_count"
    count = int(count_file.read_text()) + 1 if count_file.exists() else 1
    if any(marker.startswith("FAKE: succeed_on=") for marker in markers):
        count_file.write_text(str(count))
        fail = count < succeed_on
    if not fail:
        for marker in markers:
            if marker.startswith("FAKE: write "):
                assignments = marker[len("FAKE: write "):].split(";")
                for assignment in assignments:
                    path, separator, content = assignment.strip().partition("=")
                    if path.startswith("write "):
                        path = path[len("write "):]
                    if separator:
                        target = cwd / path.strip()
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(content)
            elif marker.startswith("FAKE: outside="):
                target = pathlib.Path(marker[len("FAKE: outside="):].strip())
                if not target.is_absolute():
                    target = cwd / target
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("outside")
    exit_code = 1 if fail else 0
    if not notail:
        author = os.environ.get("FAKE_AI_AUTHOR", "fake fake-model")
        print(f"<<< {author} | 1s | exit {exit_code} | credits 0.1 | /dev/null")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
