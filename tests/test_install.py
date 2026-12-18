import hashlib
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ORIGINAL = b'''{
  // Keep the existing lead and permissions.
  "agents": {"lead": {"model": "existing",},},
  "permission": {"edit": "ask"},
  "permissions": ["ask",],
  "url": "https://example.invalid/a,}//b",
  "quoted": "\\"//not a comment",
}
'''
EXAMPLE = {
    "agents": {"lead": {"model": "different"}, "helper": {"model": "new"}},
    "commands": {"route": {"template": "delegate"}},
    "providers": {"example": {"models": {"model": {"variants": {"creative": {}}}}}},
}
MARKER = b"<!-- ai-team:start -->"
END = b"<!-- ai-team:end -->"


def put(path, content, executable=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if executable:
        path.chmod(0o755)


def snapshot(root):
    return {
        p.relative_to(root): (p.lstat().st_mtime_ns, p.readlink() if p.is_symlink() else None)
        for p in root.rglob("*")
    }


@pytest.fixture
def tree(tmp_path):
    repo = tmp_path / "fake repo"
    home = tmp_path / "home"
    commands = tmp_path / "commands"
    (repo / "tools").mkdir(parents=True)
    shutil.copy2(ROOT / "install.sh", repo)
    shutil.copy2(ROOT / "tools/install.py", repo / "tools")
    for name in ("opencode", "claude", "codex"):
        put(commands / name, b"#!/bin/sh\nexit 1\n", True)
    (commands / "python3").symlink_to(sys.executable)
    (commands / "bash").symlink_to(shutil.which("bash"))
    for name in ("ai-run", "ai-usage", "ai-doctor", "ai-orch"):
        put(repo / "bin" / name, b'#!/bin/sh\necho "checked $0 $*"\n', True)
    put(repo / "config/config.example.toml", b'''[auto]
low = ["opencode", "copilot", "codex", "agy", "local"]
high = [
  "agy", "claude",
]
[workers.agy]
command = ["agy"]
''')
    unsafe = {**EXAMPLE, "permission": {"bash": "allow"}, "permissions": ["allow"]}
    put(repo / "opencode/opencode.example.jsonc", json.dumps(unsafe).encode())
    put(repo / "opencode/team.md", b"Rules\n")
    put(repo / "opencode/plugins/team-handoff/index.ts", b"export {}\n")
    put(repo / "claude-code/agents/helper.md", b"Helper\n")
    put(repo / "claude-code/skills/router/SKILL.md", b"Routing\n")
    put(repo / "codex/AGENTS.md", b"Brief\n")
    put(home / ".config/opencode/opencode.json", ORIGINAL)
    put(home / ".codex/AGENTS.md", b"User instructions")

    def run(*args):
        result = subprocess.run(
            [repo / "install.sh", *args], cwd=tmp_path, check=True, timeout=15,
            capture_output=True, text=True, env={"PATH": str(commands), "HOME": str(home)},
        )
        return result.stdout

    return repo, home, commands, run


@pytest.mark.parametrize("cloud", [False, True])
@pytest.mark.parametrize("unattended", [False, True])
def test_install_modes_in_clean_home(tree, cloud, unattended):
    repo, home, _, run = tree
    shutil.rmtree(home)
    home.mkdir()
    for name in ("config/config.example.toml", "config/config.unattended.toml", "opencode/opencode.example.jsonc"):
        shutil.copy2(ROOT / name, repo / name)
    flags = []
    if cloud:
        flags.append("--cloud")
    if unattended:
        flags.append("--unattended")
    output = run(*flags)
    assert ("without approval" in output) == unattended
    opencode = json.loads((home / ".config/opencode/opencode.json").read_bytes())
    assert "permission" not in opencode and "permissions" not in opencode
    for key in ("provider", "providers"):
        assert "lan" in opencode[key]
        for name in ("colab", "kaggle"):
            assert (name in opencode[key]) == cloud
    for name in ("opencode", "copilot", "agy", "local"):
        rules = opencode["agents"][f"{name}-worker"]["permissions"]
        assert [rule for rule in rules if rule["action"] == "shell"] == [
            {"action": "shell", "resource": f"ai-run {name} *", "effect": "allow" if unattended else "ask"}
        ]
    config = tomllib.loads((home / ".config/ai-team/config.toml").read_text())
    workers = config["workers"]
    models = ["lan/qwen3.6-35b"]
    if cloud:
        models.extend(["colab/gpt-oss-20b", "kaggle/qwen3.6-35b"])
    assert workers["local"]["models"] == models
    for name, flag in {
        "opencode": "--auto", "local": "--auto", "agy": "--dangerously-skip-permissions",
        "copilot": "--allow-all-tools", "claude": "acceptEdits", "codex": 'approval_policy="never"',
    }.items():
        assert (flag in workers[name]["command"]) == unattended
    assert ("Bash" in " ".join(workers["claude"]["command"])) == unattended
    if not unattended:
        codex = workers["codex"]["command"]
        assert "read-only" in codex
        assert not {"--full-auto", "--dangerously-bypass-approvals-and-sandbox", "workspace-write"}.intersection(codex)
    run("--uninstall")
    assert not list(home.rglob("*.bak*"))
    assert not any(p.is_file() or p.is_symlink() for p in home.rglob("*"))


def test_dry_run_changes_nothing(tree):
    repo, home, _, run = tree
    before = snapshot(repo.parent)
    output = run("--dry-run", "--yes", "--prefix", home / "other prefix")
    assert "Dry run" in output and "checked" not in output
    assert "comments" in output and "backup would be at" in output
    assert snapshot(repo.parent) == before
    run()
    before = snapshot(repo.parent)
    run("--dry-run", "--uninstall")
    assert snapshot(repo.parent) == before


def test_install_twice_then_uninstall(tree):
    repo, home, _, run = tree
    prefix = home / "other prefix"
    path = home / ".config/opencode/opencode.json"
    codex = home / ".codex/AGENTS.md"
    manifest = home / ".config/ai-team/installed.txt"
    output = run("--prefix", prefix)
    assert "checked" in output and "--help" in output
    for src in (repo / "bin").iterdir():
        assert (prefix / "bin" / src.name).readlink() == src
    assert not (home / ".local").exists()
    config = home / ".config/ai-team/config.toml"
    settings = tomllib.loads(config.read_text())
    assert settings["auto"] == {"low": ["opencode", "codex", "local"], "high": ["claude"]}
    assert settings["workers"]["agy"]["command"] == ["agy"]
    merged = json.loads(path.read_bytes())
    assert merged["permission"] == {"edit": "ask"}
    assert merged["permissions"] == ["ask"]
    assert merged["agents"] == {"lead": {"model": "existing"}, "helper": {"model": "new"}}
    assert merged["commands"] == EXAMPLE["commands"]
    assert merged["providers"] == EXAMPLE["providers"]
    assert merged["url"] == "https://example.invalid/a,}//b"
    assert merged["quoted"] == '"//not a comment'
    backup, = path.parent.glob("opencode.json.bak-*")
    assert backup.read_bytes() == ORIGINAL
    assert "comments" in output and f"will be lost; backup is at {backup}" in output
    assert codex.read_bytes() == b"User instructions\n" + MARKER + b"\nBrief\n" + END + b"\n"
    copies = [
        path.parent / "team.md", path.parent / "plugins/team-handoff/index.ts",
        home / ".claude/agents/helper.md", home / ".claude/skills/router/SKILL.md", config,
    ]
    for file in copies:
        assert hashlib.sha256(file.read_bytes()).hexdigest() in manifest.read_text()
    before = snapshot(home)
    run("--prefix", prefix)
    assert snapshot(home) == before
    run("--uninstall", "--prefix", prefix)
    assert path.read_bytes() == ORIGINAL
    assert codex.read_bytes() == b"User instructions"
    assert sorted(p.read_bytes() for p in home.rglob("*.bak*")) == sorted([ORIGINAL, b"User instructions"])
    assert all(not file.exists() for file in [*copies, manifest])
    assert not any((prefix / "bin").iterdir())
    before = snapshot(home)
    run("--uninstall")
    assert snapshot(home) == before


def test_slashes_in_strings_do_not_trigger_comment_warning(tree):
    _, home, _, run = tree
    path = home / ".config/opencode/opencode.json"
    path.write_text(json.dumps({"url": "https://example.invalid", "quoted": '"//'}))
    assert "comments" not in run("--only", "opencode")


def test_codex_replaces_only_marker_section(tree):
    repo, home, _, run = tree
    path = home / ".codex/AGENTS.md"
    path.write_bytes(b"Before\n" + MARKER + b"\nOld\n" + END + b"\nAfter\n")
    run("--only", "codex")
    put(repo / "codex/AGENTS.md", b"New brief\n")
    run("--only", "codex")
    expected = b"Before\n" + MARKER + b"\nNew brief\n" + END + b"\nAfter\n"
    assert path.read_bytes() == expected
    assert len(list(path.parent.glob("AGENTS.md.bak-*"))) == 2
    path.write_bytes(expected + b"More instructions\n")
    run("--uninstall")
    assert path.read_bytes() == b"Before\nAfter\nMore instructions\n"


def test_uninstall_preserves_user_modifications(tree):
    repo, home, _, run = tree
    run()
    paths = [
        home / ".config/ai-team/config.toml", home / ".config/opencode/opencode.json",
        home / ".config/opencode/team.md", home / ".claude/agents/helper.md",
    ]
    for path in paths:
        path.write_bytes(b"User edits")
    link = home / ".local/bin/ai-run"
    link.unlink()
    link.symlink_to(repo / "other")
    run("--uninstall")
    assert all(path.read_bytes() == b"User edits" for path in paths)
    for path in paths:
        assert b"User edits" in [p.read_bytes() for p in path.parent.glob(path.name + ".bak-*")]
    assert link.readlink() == repo / "other"


def test_existing_files_are_not_claimed_and_yes_only_replaces_claude(tree):
    _, home, _, run = tree
    agent = home / ".claude/agents/helper.md"
    others = [home / ".config/ai-team/config.toml", home / ".local/bin/ai-run",
              home / ".config/opencode/team.md"]
    for path in [agent, *others]:
        put(path, b"User content")
    run()
    assert agent.read_bytes() == b"User content"
    run("--yes")
    assert agent.read_bytes() == b"Helper\n"
    assert all(path.read_bytes() == b"User content" for path in others)
    run("--uninstall")
    assert all(path.read_bytes() == b"User content" for path in [agent, *others])


@pytest.mark.parametrize("invalid", [b'{bad: "private"}', b'{"a": 1, "a": 2}', b'{"a": [,]}', b"[]"])
def test_unparseable_json_is_left_untouched(tree, invalid):
    _, home, _, run = tree
    path = home / ".config/opencode/opencode.json"
    path.write_bytes(invalid)
    output = run("--only", "opencode")
    assert "manually" in output and '"helper"' in output and "private" not in output
    assert path.read_bytes() == invalid
    assert not list(path.parent.glob("opencode.json.bak-*"))
    assert not (home / ".config/ai-team/config.toml").exists()


def test_missing_cli_and_partial_tree(tree):
    repo, home, commands, run = tree
    (commands / "claude").unlink()
    (repo / "opencode/team.md").unlink()
    (repo / "config/config.example.toml").unlink()
    (repo / "bin/ai-usage").unlink()
    output = run()
    assert "Skip claude: CLI not found" in output
    assert "missing source" in output
    assert not (home / ".claude").exists()
    assert not (home / ".config/opencode/team.md").exists()
    assert (home / ".config/opencode/plugins/team-handoff/index.ts").is_file()
    assert (home / ".local/bin/ai-run").is_symlink()


def test_fresh_home_and_selective_removal_without_clis(tree):
    _, home, commands, run = tree
    config = home / ".config/opencode/opencode.json"
    codex = home / ".codex/AGENTS.md"
    config.unlink()
    codex.unlink()
    run("--only", "opencode,codex")
    assert json.loads(config.read_bytes()) == EXAMPLE
    assert codex.read_bytes().startswith(MARKER)
    (commands / "opencode").unlink()
    (commands / "codex").unlink()
    run("--uninstall", "--only", "opencode")
    assert not config.exists() and codex.exists()
    run("--uninstall")
    assert not codex.exists()


def test_partial_marker_and_modified_backup_are_preserved(tree):
    _, home, _, run = tree
    codex = home / ".codex/AGENTS.md"
    codex.write_bytes(MARKER + b"\nUnfinished\n")
    assert "Ambiguous" in run()
    config = home / ".config/opencode/opencode.json"
    merged = config.read_bytes()
    backup = next(config.parent.glob("opencode.json.bak-*"))
    backup.write_bytes(b"Changed")
    assert "original backup missing or changed" in run("--uninstall")
    assert config.read_bytes() == merged
    assert codex.read_bytes() == MARKER + b"\nUnfinished\n"
