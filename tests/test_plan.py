import pathlib

import pytest

from aiorch.plan import PlanError, depends_on, load_plan, owns, topo_order, validate


def write_plan(tmp_path, text, repo=None):
    repo = repo or tmp_path
    path = tmp_path / "plan.toml"
    path.write_text(f'repo = "{repo}"\n' + text)
    return path


def test_load_plan_defaults(tmp_path):
    path = write_plan(
        tmp_path,
        """
[[task]]
id = "one"
files = ["src/**"]
prompt = "do it"
""",
    )
    plan = load_plan(path)
    task = plan.tasks[0]
    assert plan.repo == pathlib.Path(tmp_path).resolve()
    assert plan.max_parallel == 4
    assert plan.limits == {"agy": 2, "copilot": 2, "opencode": 3, "codex": 2, "auto": 2, "local": 1}
    assert plan.rules == ""
    assert plan.context == []
    assert plan.final_verify is None
    assert (task.worker, task.level, task.after, task.verify, task.retries, task.timeout) == (
        "auto", "medium", [], None, 3, 900
    )


@pytest.mark.parametrize("review", ["sol", "astra", "cross"])
def test_validate_local_worker_and_new_review_modes(tmp_path, review):
    path = write_plan(
        tmp_path,
        f"""
review = "{review}"

[[task]]
id = "one"
worker = "local"
files = ["src/**"]
prompt = "do it"
verify = "true"
review = "{review}"
""",
    )
    plan = load_plan(path)
    assert validate(plan) == []
    assert plan.tasks[0].worker == "local"
    assert plan.limits["local"] == 1


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("not = [valid", "load plan"),
        ('[[task]]\nid = "one"\nfiles = ["a"]\n', "prompt"),
        ('[[task]]\nid = "one"\nprompt = "x"\n', "files"),
    ],
)
def test_load_plan_errors(tmp_path, text, message):
    with pytest.raises(PlanError, match=message):
        load_plan(write_plan(tmp_path, text))


def test_validate_cycles_and_unknown_dependencies(tmp_path):
    path = write_plan(
        tmp_path,
        """
[[task]]
id = "one"
files = ["one"]
prompt = "one"
after = ["two"]

[[task]]
id = "two"
files = ["two"]
prompt = "two"
after = ["one"]
""",
    )
    plan = load_plan(path)
    with pytest.raises(PlanError, match="one|two"):
        validate(plan)

    path.write_text(
        f'repo = "{tmp_path}"\n[[task]]\nid = "one"\nfiles = ["one"]\nprompt = "x"\nafter = ["missing"]\n'
    )
    with pytest.raises(PlanError, match="missing"):
        validate(load_plan(path))


def test_validate_rejects_parallel_file_overlap_and_allows_dependency(tmp_path):
    parallel = write_plan(
        tmp_path,
        """
[[task]]
id = "one"
files = ["src/*.py"]
prompt = "one"

[[task]]
id = "two"
files = ["src/main.py"]
prompt = "two"
""",
    )
    with pytest.raises(PlanError, match="one|two"):
        validate(load_plan(parallel))

    dependent = tmp_path / "dependent.toml"
    dependent.write_text(
        f'''repo = "{tmp_path}"
[[task]]
id = "one"
files = ["src/*.py"]
prompt = "one"

[[task]]
id = "two"
files = ["src/main.py"]
prompt = "two"
after = ["one"]
'''
    )
    assert not any("overlap" in w.lower() for w in validate(load_plan(dependent)))


def test_validate_detects_overlap_through_existing_repo_file(tmp_path):
    (tmp_path / "shared.py").write_text("x")
    path = write_plan(
        tmp_path,
        """
[[task]]
id = "one"
files = ["*.py"]
prompt = "one"

[[task]]
id = "two"
files = ["shared.*"]
prompt = "two"
""",
    )
    with pytest.raises(PlanError):
        validate(load_plan(path))


def test_topo_order_and_transitive_dependencies(tmp_path):
    path = write_plan(
        tmp_path,
        """
[[task]]
id = "first"
files = ["first"]
prompt = "first"

[[task]]
id = "parallel"
files = ["parallel"]
prompt = "parallel"

[[task]]
id = "last"
files = ["last"]
prompt = "last"
after = ["first"]

[[task]]
id = "final"
files = ["final"]
prompt = "final"
after = ["last"]
""",
    )
    plan = load_plan(path)
    assert topo_order(plan) == ["first", "parallel", "last", "final"]
    assert depends_on(plan, "final", "first")
    assert depends_on(plan, "final", "last")
    assert not depends_on(plan, "last", "final")


def test_owns_supports_recursive_patterns():
    task = type("OwnedTask", (), {"files": ["src/**", "README.md"]})()
    assert owns(task, "src/main.py")
    assert owns(task, "src/nested/module.py")
    assert owns(task, "README.md")
    assert not owns(task, "src-other/main.py")
