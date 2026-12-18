import io
import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path
import subprocess


SCRIPT = Path(__file__).parents[1] / "bin" / "ai-review"
SPEC = importlib.util.spec_from_loader("ai_review", SourceFileLoader("ai_review", str(SCRIPT)))
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_alias_maps_to_configured_claude_model(tmp_path, monkeypatch, capsys):
    question = tmp_path / "question.txt"
    question.write_text("Review this change", encoding="utf-8")
    config = tmp_path / "config.toml"
    config.write_text('[review]\nclaude_model = "sonnet"\n', encoding="utf-8")
    monkeypatch.setenv("AI_TEAM_CONFIG", str(config))
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "Looks good\n", "")

    monkeypatch.setattr(MODULE.subprocess, "run", fake_run)
    assert MODULE.main(["opus", str(question)]) == 0
    assert calls[0][0][:5] == ["claude", "--print", "--model", "sonnet", "--tools"]
    assert calls[0][1]["input"] == "Review this change"
    assert capsys.readouterr().out == "Looks good\n"


def test_gpt_uses_configured_model_and_reads_stdin(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text('[review]\ngpt_model = "gpt-custom"\n', encoding="utf-8")
    monkeypatch.setenv("AI_TEAM_CONFIG", str(config))
    monkeypatch.setattr(MODULE.sys, "stdin", io.StringIO("Review from stdin"))
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        output = Path(command[command.index("--output-last-message") + 1])
        output.write_text("Second opinion", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(MODULE.subprocess, "run", fake_run)
    assert MODULE.main(["gpt"]) == 0
    command, kwargs = calls[0]
    assert command[command.index("-m") + 1] == "gpt-custom"
    assert kwargs["input"] == "Review from stdin"


def test_astra_alias_uses_codex_and_output_tempfile(tmp_path, monkeypatch):
    question = tmp_path / "question.txt"
    question.write_text("Check this", encoding="utf-8")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        output = Path(command[command.index("--output-last-message") + 1])
        output.write_text("Second opinion", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(MODULE.subprocess, "run", fake_run)
    assert MODULE.main(["astra", str(question)]) == 0
    assert calls[0][:5] == ["codex", "exec", "--sandbox", "read-only", "--output-last-message"]


def test_review_timeout_is_bounded_and_reported(tmp_path, monkeypatch, capsys):
    question = tmp_path / "question.txt"
    question.write_text("Check this", encoding="utf-8")

    def timeout(command, **kwargs):
        assert kwargs["timeout"] == 120
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(MODULE.subprocess, "run", timeout)
    assert MODULE.main(["claude", str(question)]) == 124
    assert "timed out after 120 seconds" in capsys.readouterr().err
