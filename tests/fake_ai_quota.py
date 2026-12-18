import json
import os


def main():
    raw = os.environ.get("FAKE_AI_QUOTA")
    if raw is None:
        return 1
    try:
        data = json.loads(raw)
    except ValueError:
        print("not json")
        return 1
    print(json.dumps(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
