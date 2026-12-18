import importlib.util
from pathlib import Path

import pytest


SCRIPT = Path(__file__).parents[1] / "cloud-llm" / "keycheck.py"
SPEC = importlib.util.spec_from_file_location("cloud_keycheck", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def write_key(tmp_path, value, mode=0o600):
    path = tmp_path / "cloud-llm.key"
    path.write_text(value, encoding="utf-8")
    path.chmod(mode)
    return path


def test_rejects_key_shorter_than_32_characters(tmp_path):
    path = write_key(tmp_path, "x" * 31)
    with pytest.raises(ValueError, match="Create it with:"):
        MODULE.load_key(path)


def test_accepts_32_character_key(tmp_path):
    path = write_key(tmp_path, " \n" + "x" * 32 + "\n")
    assert MODULE.load_key(path) == "x" * 32


def test_rejects_group_or_world_readable_key(tmp_path):
    path = write_key(tmp_path, "x" * 32, 0o644)
    with pytest.raises(ValueError, match="Create it with:"):
        MODULE.load_key(path)
