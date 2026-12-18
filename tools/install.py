import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME = Path.home()
STATE = HOME / ".config/ai-team"
MANIFEST = STATE / "installed.txt"
CLIS = ("opencode", "claude", "codex", "copilot", "agy", "gh", "kaggle", "colab", "cloudflared")
COMPONENTS = ("bin", "opencode", "claude", "codex")
CLOUD_MODELS = {"colab": "gpt-oss-20b", "kaggle": "qwen3.6-35b"}
START, END = b"<!-- ai-team:start -->", b"<!-- ai-team:end -->"
STRING = r'"(?:[^"\\]|\\.)*"'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def read_jsonc(data):
    original = data.decode("utf-8-sig")
    text = re.sub(STRING + r"|//[^\r\n]*", lambda m: " " if m[0].startswith("/") else m[0], original)
    has_comments = text != original
    text = re.sub(STRING + r"|(?<=[\w\"}\]])\s*,(?=\s*[}\]])",
                  lambda m: m[0] if m[0].startswith('"') else "", text)
    obj = json.loads(text, object_pairs_hook=unique_object)
    if not isinstance(obj, dict):
        raise TypeError("Expected a JSON object")
    json.dumps(obj, allow_nan=False)
    return obj, has_comments


def opencode_snippet(data, *, cloud, unattended):
    snippet, _ = read_jsonc(data)
    for key in ("permission", "permissions"):
        snippet.pop(key, None)
    if not cloud:
        for key in ("provider", "providers"):
            for name in CLOUD_MODELS:
                snippet.get(key, {}).pop(name, None)
    if unattended:
        for name, agent in snippet.get("agents", {}).items():
            if not name.endswith("-worker"):
                continue
            command = f"ai-run {name.removesuffix('-worker')} *"
            for rule in agent.get("permissions", []):
                if rule == {"action": "shell", "resource": command, "effect": "ask"}:
                    rule["effect"] = "allow"
    return snippet


def merge(current, example):
    changed = False
    for key, value in example.items():
        if key not in current:
            current[key] = value
            changed = True
        elif isinstance(current[key], dict) and isinstance(value, dict):
            changed |= merge(current[key], value)
    return changed


def replace_lists(text, table, values):
    section = re.search(rf"(?ms)^[ \t]*\[{re.escape(table)}\][^\n]*\n(.*?)(?=^[ \t]*\[[\w\"']|\Z)", text)
    if not section:
        raise ValueError(f"Missing [{table}]")
    body = section[1]
    for key, items in values.items():
        body = re.sub(rf"(?m)^([ \t]*{re.escape(key)}[ \t]*=[ \t]*)\[[^\]]*\]",
                      lambda m, chain=items: m[1] + json.dumps(chain), body)
    return text[:section.start(1)] + body + text[section.end(1):]


def filter_config(text, detected, *, cloud):
    config = tomllib.loads(text)
    available = detected | ({"local"} if "opencode" in detected else set())
    if "auto" in config:
        for key, chain in config["auto"].items():
            config["auto"][key] = [w for w in chain if w in available]
        text = replace_lists(text, "auto", config["auto"])
    models = config.get("workers", {}).get("local", {}).get("models")
    if cloud and models is not None:
        models.extend(f"{provider}/{model}" for provider, model in CLOUD_MODELS.items())
        text = replace_lists(text, "workers.local", {"models": models})
    if tomllib.loads(text) != config:
        raise ValueError("Unsupported config template layout")
    return text


def source(name):
    path = ROOT / name
    if path.is_file():
        return path.read_bytes()
    print(f"Skip {name}: missing source")
    return None


def marker_span(data):
    if START not in data and END not in data:
        return None
    match = re.search(rb"(?ms)^" + START + rb"\r?\n.*?^" + END + rb"(?=\r?$)", data)
    if not match or data.count(START) != 1 or data.count(END) != 1:
        raise ValueError("Ambiguous ai-team markers")
    return match.span()


class Installer:
    def __init__(self, args):
        self.args = args
        self.bin = (args.prefix or HOME / ".local").expanduser().absolute() / "bin"
        self.detected = {name for name in CLIS if shutil.which(name)}
        if MANIFEST.is_symlink():
            raise ValueError(f"Refusing symlink: {MANIFEST}")
        self.records = json.loads(MANIFEST.read_bytes()) if MANIFEST.exists() else {}
        if not isinstance(self.records, dict):
            raise TypeError(f"Invalid manifest: {MANIFEST}")

    def backup(self, path):
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns()}"
        backup = path.with_name(f"{path.name}.bak-{stamp}")
        if self.args.dry_run:
            print(f"Would back up {path} to {backup}")
        else:
            shutil.copy2(path, backup)
            print(f"Backup {backup}")
        return backup

    def change(self, path, data):
        action = "Remove" if data is None else "Write"
        print(f"{action} {path}")
        if self.args.dry_run:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        if data is None:
            path.unlink()
        else:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                try:
                    tmp.write(data)
                    tmp.flush()
                    if path.exists():
                        shutil.copymode(path, tmp.name)
                    os.replace(tmp.name, path)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)

    def save(self):
        if self.records:
            data = (json.dumps(self.records, indent=2, sort_keys=True) + "\n").encode()
            if not MANIFEST.exists() or MANIFEST.read_bytes() != data:
                self.change(MANIFEST, data)
        elif MANIFEST.exists():
            self.change(MANIFEST, None)

    def write(self, component, path, data, *, merge_file=False, comments=False, **extra):
        if data is None:
            return
        if path.is_symlink() or (path.exists() and not path.is_file()):
            print(f"Skip {path}: not a regular file")
            return
        old = path.read_bytes() if path.exists() else None
        if old == data:
            return
        previous = self.records.get(str(path), {})
        owned = old is not None and digest(old) == previous.get("sha256")
        replace = self.args.yes if component == "claude" else owned
        if old is not None and not merge_file and not replace:
            print(f"Skip {path}: already exists")
            return
        backup = self.backup(path) if old is not None else None
        if comments:
            location = "would be at" if self.args.dry_run else "is at"
            print(f"Warning: // comments in {path} will be lost; backup {location} {backup}")
        self.change(path, data)
        record = {"component": component, "sha256": digest(data), **extra}
        if owned:
            if "original" in previous:
                record["original"] = previous["original"]
        elif backup:
            record["original"] = {"path": str(backup), "sha256": digest(old)}
        self.records[str(path)] = record

    def install_bin(self):
        files = sorted(p for p in (ROOT / "bin").glob("*") if p.is_file())
        if not files:
            print("Skip bin/*: missing source")
        for src in files:
            dest = self.bin / src.name
            if dest.is_symlink() or dest.exists():
                if not dest.is_symlink() or dest.readlink() != src:
                    print(f"Skip {dest}: already exists")
                continue
            print(f"Link {dest} -> {src}")
            if not self.args.dry_run:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.symlink_to(src)
            self.records[str(dest)] = {"component": "bin", "link": str(src)}
        config = STATE / "config.toml"
        if not config.exists() and not config.is_symlink():
            mode = "unattended" if self.args.unattended else "example"
            template = source(f"config/config.{mode}.toml")
            if template is not None:
                text = filter_config(template.decode(), self.detected, cloud=self.args.cloud)
                self.write("bin", config, text.encode())
        elif self.args.cloud or self.args.unattended:
            print(f"Keep {config}: already exists; review worker commands and local models manually.")

    def install_opencode(self):
        dest = HOME / ".config/opencode"
        for name in ("plugins/team-handoff/index.ts", "team.md"):
            self.write("opencode", dest / name, source("opencode/" + name))
        example = source("opencode/opencode.example.jsonc")
        if example is None:
            return
        snippet = opencode_snippet(example, cloud=self.args.cloud, unattended=self.args.unattended)
        path = dest / "opencode.json"
        try:
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise ValueError
            current, comments = read_jsonc(path.read_bytes()) if path.exists() else ({}, False)
        except (OSError, TypeError, ValueError, RecursionError):
            print(f"Cannot safely parse {path}; merge this snippet manually:")
            print(json.dumps(snippet, indent=2))
            return
        if merge(current, snippet):
            data = (json.dumps(current, indent=2) + "\n").encode()
            self.write("opencode", path, data, merge_file=True, comments=comments)

    def install_claude(self):
        agents = sorted((ROOT / "claude-code/agents").glob("*.md"))
        if not agents:
            print("Skip claude-code/agents/*.md: missing source")
        for path in [*agents, ROOT / "claude-code/skills/router/SKILL.md"]:
            dest = HOME / ".claude" / path.relative_to(ROOT / "claude-code")
            self.write("claude", dest, source(path.relative_to(ROOT)))

    def install_codex(self):
        path = HOME / ".codex/AGENTS.md"
        brief = source("codex/AGENTS.md")
        if brief is None:
            return
        if path.is_symlink() or (path.exists() and not path.is_file()):
            print(f"Skip {path}: not a regular file")
            return
        old = path.read_bytes() if path.exists() else b""
        try:
            span = marker_span(old)
        except ValueError as exc:
            print(f"Skip {path}: {exc}")
            return
        block = b"\n".join((START, brief.rstrip(), END))
        if span:
            data = old[:span[0]] + block + old[span[1]:]
            padding = self.records.get(str(path), {}).get("padding", 0)
        else:
            padding = int(bool(old) and not old.endswith(b"\n"))
            data = old + b"\n" * padding + block + b"\n"
        self.write("codex", path, data, merge_file=True, padding=padding)

    def install(self):
        if self.args.unattended:
            print("Warning: --unattended lets workers edit files and run shell commands without approval. "
                  "Use a trusted worktree or container.")
        print("CLI          Available")
        for name in CLIS:
            print(f"{name:12} {'yes' if name in self.detected else 'no'}")
        for component in self.args.only:
            if component != "bin" and component not in self.detected:
                print(f"Skip {component}: CLI not found")
                continue
            getattr(self, "install_" + component)()

    def remove_codex(self, path, data, record):
        span = marker_span(data)
        if not span:
            return
        before, after = data[:span[0]], data[span[1]:]
        after = re.sub(rb"^\r?\n", b"", after)
        if record["padding"] and not after:
            before = before.removesuffix(b"\n")
        remaining = before + after
        self.change(path, remaining if remaining or "original" in record else None)

    def uninstall(self):
        for name, record in list(self.records.items()):
            path = Path(name)
            if record["component"] not in self.args.only:
                continue
            if "link" in record:
                if self.args.prefix and path.parent != self.bin:
                    continue
                if path.is_symlink() and str(path.readlink()) == record["link"]:
                    self.change(path, None)
            elif path.is_file() and not path.is_symlink():
                data = path.read_bytes()
                if digest(data) != record["sha256"]:
                    self.backup(path)
                    if record["component"] == "codex":
                        try:
                            self.remove_codex(path, data, record)
                        except ValueError as exc:
                            print(f"Skip {path}: {exc}")
                            continue
                    else:
                        print(f"Keep {path}: modified since install")
                elif "original" in record:
                    original = record["original"]
                    backup = Path(original["path"])
                    saved = backup.read_bytes() if backup.is_file() else None
                    if saved is None or digest(saved) != original["sha256"]:
                        print(f"Keep {path}: original backup missing or changed")
                        continue
                    self.change(path, saved)
                else:
                    self.change(path, None)
            del self.records[name]

    def checks(self):
        if self.args.dry_run:
            print("Dry run: no changes or checks performed.")
            return
        checks = [("ai-run", "--help"), ("ai-usage",)]
        for check in checks:
            program = ROOT / "bin" / check[0]
            if not program.is_file():
                print(f"Skip {check[0]}: missing source")
                continue
            self.run_check([str(program), *check[1:]])
        if not any((ROOT / "tests").glob("test_*.py")):
            print("Skip pytest: missing tests")
        elif not os.environ.get("AI_TEAM_INSTALL_CHECKS"):
            self.run_check(["python3", "-m", "pytest", "-q"])
        print(f"Next: add {self.bin} to PATH, review {STATE / 'config.toml'} and run ai-doctor.")

    @staticmethod
    def run_check(command):
        print("Check:", " ".join(command), flush=True)
        try:
            subprocess.run(command, cwd=ROOT, timeout=180, check=True,
                           env={**os.environ, "AI_TEAM_INSTALL_CHECKS": "1"})
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Check failed: {exc}")


def main():
    parser = argparse.ArgumentParser(description="Install or remove ai-team integrations.", allow_abbrev=False)
    parser.add_argument("--dry-run", action="store_true", help="Preview without changes or checks")
    parser.add_argument("--yes", action="store_true", help="Replace existing Claude Code files")
    parser.add_argument("--cloud", action="store_true", help="Include Colab and Kaggle providers and local models")
    parser.add_argument("--unattended", action="store_true", help="Allow workers to run without approval")
    parser.add_argument("--prefix", type=Path, help="Binary prefix (default: ~/.local)")
    parser.add_argument("--only", default=",".join(COMPONENTS), help="Comma-separated components: %(default)s")
    parser.add_argument("--uninstall", action="store_true")
    args = parser.parse_args()
    args.only = list(dict.fromkeys(args.only.split(",")))
    if set(args.only) - set(COMPONENTS):
        parser.error("Expected components from: " + ", ".join(COMPONENTS))
    installer = Installer(args)
    try:
        if args.uninstall:
            installer.uninstall()
        else:
            installer.install()
    finally:
        installer.save()
    if not args.uninstall:
        installer.checks()


if __name__ == "__main__":
    try:
        main()
    except (OSError, TypeError, ValueError) as error:
        sys.exit(f"Install error: {error}")
