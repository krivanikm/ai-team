import os
import pathlib
import sys


def main():
    prompt = sys.stdin.read()
    state = pathlib.Path(os.environ["FAKE_REVIEW_STATE"])
    state.mkdir(parents=True, exist_ok=True)
    count_file = state / "count"
    count = int(count_file.read_text()) + 1 if count_file.exists() else 1
    count_file.write_text(str(count))
    (state / f"prompt{count}.txt").write_text(prompt)
    (state / "argv.txt").write_text("\n".join(sys.argv[1:]))
    mode = os.environ.get("FAKE_REVIEW", "ok")
    if mode == "crash":
        print("boom")
        return 1
    if mode == "fail" or (mode == "fail_once" and count == 1):
        print("Diff analysis")
        print("- error: function returns the wrong result for empty input")
        print("REVIEW: FAIL")
        return 0
    print("Everything matches")
    print("REVIEW: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
