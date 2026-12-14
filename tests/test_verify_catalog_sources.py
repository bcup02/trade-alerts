"""``scripts/verify_catalog_sources.py`` must notice a citation drifting onto other code -- by 2026-12-14 most of
the catalog's ``file:line`` sources pointed at unrelated lines, and "the line exists" had said nothing.

CI cannot read the strategy repos, so what runs here is: every citation is anchored, this repo's own citations still
read as anchored, the anchored commits follow the registry's ``sources``, and the checker itself on a throwaway repo.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]


def _script():
    spec = importlib.util.spec_from_file_location("verify_catalog_sources", _ROOT / "scripts" / "verify_catalog_sources.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = _script()


def _json(path):
    return json.loads((_ROOT / path).read_text(encoding="utf-8"))


def test_every_citation_is_anchored_and_no_anchor_is_left_over():
    catalog, anchors = _json(script.CATALOG), _json(script.ANCHORS)
    anchored = {(error_id, source) for error_id, sources in anchors["anchors"].items() for source in sources}
    assert anchored == set(script.cited(catalog))
    assert not script.repeated(catalog)


def test_citations_into_this_repo_still_read_as_anchored():
    anchors = _json(script.ANCHORS)
    reader = script.Reader(_ROOT, _ROOT.parent, anchors["commits"])
    problems, _ = script.check(_json(script.CATALOG), anchors, reader, local_only=True)
    assert not problems, "\n".join(problems) + ("\nrun: python scripts/verify_catalog_sources.py --fix"
                                        "\nwhere it cannot tell: check the line numbers yourself, then --recertify ERR-NNN")


def test_anchored_commits_follow_the_registry_sources():
    """Moving a strategy's ``sources`` commit without moving the catalog is how the citations drifted."""
    commits, sources = _json(script.ANCHORS)["commits"], _json(script.REGISTRY)["sources"]
    for project in script.PINNED_BY_REGISTRY:
        assert commits[project] == sources[project]["commit"], (
            f"run: python scripts/verify_catalog_sources.py --repin {project}={sources[project]['commit']}")


OLD = """def halt():
    raise SafeHalt("A")


def other():
    log("x")
    log("x")
"""


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo, text):
    (repo / "src" / "trend_meteor").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "trend_meteor" / "a.py").write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def world(tmp_path):
    repo = tmp_path / "repos" / script.REPO_DIRS["trend-meteor"]
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    old = _commit(repo, OLD)
    root = tmp_path / "root"
    (root / script.CATALOG).parent.mkdir(parents=True)
    (root / script.ANCHORS).parent.mkdir(parents=True)
    catalog = {"entries": [{"error_id": "ERR-001", "sources": ["src/trend_meteor/a.py:2"]},
                           {"error_id": "ERR-002", "sources": ["src/trend_meteor/a.py:7"]}]}
    (root / script.CATALOG).write_text(json.dumps(catalog, indent=1), encoding="utf-8")
    (root / script.ANCHORS).write_text(json.dumps({"commits": {"trend-meteor": old}, "anchors": {}}), encoding="utf-8")
    args = ["--root", str(root), "--repos-root", str(tmp_path / "repos")]
    assert script.main(args + ["--record"]) == 0
    return repo, root, args


def _sources(root):
    return [s for e in json.loads((root / script.CATALOG).read_text(encoding="utf-8"))["entries"] for s in e["sources"]]


def test_repin_follows_lines_that_only_moved(world):
    repo, root, args = world
    new = _commit(repo, "import os\n\n\n" + OLD)
    assert script.main(args + [f"--repin", f"trend-meteor={new}"]) == 0
    assert _sources(root) == ["src/trend_meteor/a.py:5", "src/trend_meteor/a.py:10"]   # the second of two twins
    assert script.main(args) == 0


@pytest.mark.parametrize("text", [
    OLD.replace('SafeHalt("A")', 'SafeHalt("B")'),          # the line itself changed
    OLD.replace("def halt", "def renamed"),                 # same text, another function
    OLD.replace('    log("x")\n    log("x")\n', '    log("x")\n'),   # one twin gone: which one is meant?
])
def test_a_citation_that_cannot_be_identified_is_reported_not_guessed(world, capsys, text):
    repo, root, args = world
    new = _commit(repo, text)
    assert script.main(args + ["--repin", f"trend-meteor={new}"]) == 1
    assert "find it by hand" in capsys.readouterr().out


def test_record_does_not_bless_a_drifted_citation(world):
    repo, root, args = world
    anchors = json.loads((root / script.ANCHORS).read_text(encoding="utf-8"))
    anchors["commits"]["trend-meteor"] = _commit(repo, "import os\n" + OLD)
    (root / script.ANCHORS).write_text(json.dumps(anchors), encoding="utf-8")
    assert script.main(args + ["--record"]) == 1
    assert script.main(args + ["--fix"]) == 0
    assert _sources(root) == ["src/trend_meteor/a.py:3", "src/trend_meteor/a.py:8"]


def _files(root):
    return tuple((root / path).read_bytes() for path in (script.CATALOG, script.ANCHORS))


def _cite(root, sources):
    """Hand-edit the catalog: ``{error_id: [sources]}``."""
    catalog = {"entries": [{"error_id": error_id, "sources": items} for error_id, items in sources.items()]}
    (root / script.CATALOG).write_text(json.dumps(catalog, indent=1), encoding="utf-8")


BRANCHES = """def run(partial):
    if partial:
        keep_pending()
    else:
        keep_pending()
"""


@pytest.mark.parametrize("new_text", [
    BRANCHES.replace("if partial:", "if not partial:"),                       # the branches changed places
    BRANCHES + "    keep_pending()\n",                                        # one more twin
])
def test_identical_lines_are_not_told_apart_by_their_order_once_the_function_changed(world, capsys, new_text):
    repo, root, args = world
    anchors = {"commits": {"trend-meteor": _commit(repo, BRANCHES)}, "anchors": {}}
    (root / script.ANCHORS).write_text(json.dumps(anchors), encoding="utf-8")
    _cite(root, {"ERR-001": ["src/trend_meteor/a.py:3"]})                     # meant: the partial branch
    assert script.main(args + ["--record"]) == 0
    before = _files(root)
    assert script.main(args + ["--repin", f"trend-meteor={_commit(repo, new_text)}"]) == 1
    assert "find it by hand" in capsys.readouterr().out
    assert _files(root) == before


def test_record_refuses_to_replace_a_citation_with_a_hand_edited_one(world, capsys):
    repo, root, args = world
    _cite(root, {"ERR-001": ["src/trend_meteor/a.py:6"], "ERR-002": ["src/trend_meteor/a.py:7"]})   # 2 -> an unrelated line
    before = _files(root)
    assert script.main(args + ["--record"]) == 1
    assert 'raise SafeHalt("A")' in capsys.readouterr().out                   # says what the old one meant
    assert _files(root) == before
    assert script.main(args + ["--recertify", "ERR-001"]) == 0               # a person read it and said so
    assert script.main(args) == 0


def test_record_adds_and_drops_without_being_asked_twice(world):
    repo, root, args = world
    _cite(root, {"ERR-001": ["src/trend_meteor/a.py:2", "src/trend_meteor/a.py:5"]})   # one added, ERR-002 retired
    assert script.main(args + ["--record"]) == 0
    assert script.main(args) == 0


def test_two_citations_can_trade_line_numbers(world):
    repo, root, args = world
    anchors = {"commits": {"trend-meteor": _commit(repo, 'def run():\n    log("A")\n    log("B")\n')}, "anchors": {}}
    (root / script.ANCHORS).write_text(json.dumps(anchors), encoding="utf-8")
    _cite(root, {"ERR-001": ["src/trend_meteor/a.py:2", "src/trend_meteor/a.py:3"]})
    assert script.main(args + ["--record"]) == 0
    new = _commit(repo, 'def run():\n    log("B")\n    log("A")\n')
    assert script.main(args + ["--repin", f"trend-meteor={new}"]) == 0
    assert _sources(root) == ["src/trend_meteor/a.py:3", "src/trend_meteor/a.py:2"]
    anchored = json.loads((root / script.ANCHORS).read_text(encoding="utf-8"))["anchors"]["ERR-001"]
    assert {source: a["line"] for source, a in anchored.items()} == {
        "src/trend_meteor/a.py:3": 'log("A")', "src/trend_meteor/a.py:2": 'log("B")'}


def test_a_move_onto_an_unresolved_citation_writes_nothing_and_can_be_settled_by_hand(world, capsys):
    repo, root, args = world
    anchors = {"commits": {"trend-meteor": _commit(repo, 'def run():\n    log("A")\n    log("B")\n')}, "anchors": {}}
    (root / script.ANCHORS).write_text(json.dumps(anchors), encoding="utf-8")
    _cite(root, {"ERR-001": ["src/trend_meteor/a.py:2", "src/trend_meteor/a.py:3"]})
    assert script.main(args + ["--record"]) == 0
    before = _files(root)
    new = _commit(repo, 'def run():\n    prepare()\n    log("A")\n')              # "A" lands where "B" was; "B" is gone
    repin = ["--repin", f"trend-meteor={new}"]
    assert script.main(args + repin) == 1
    assert "cited twice" in capsys.readouterr().out
    assert _files(root) == before
    _cite(root, {"ERR-001": ["src/trend_meteor/a.py:3", "src/trend_meteor/a.py:2"]})
    assert script.main(args + repin + ["--recertify", "ERR-001"]) == 0
    assert script.main(args) == 0


@pytest.mark.parametrize("extra", [[], ["--fix"]])
@pytest.mark.parametrize("others", [
    ["src/trend_meteor/a.py:7", "src/trend_meteor/a.py:2"],   # a citation nobody has read
    [],                                                       # one that was dropped
])
def test_recertify_alone_touches_only_the_named_entry(world, others, extra):
    repo, root, args = world
    _cite(root, {"ERR-001": ["src/trend_meteor/a.py:2"], "ERR-002": others})
    before = _files(root)
    assert script.main(args + ["--recertify", "ERR-001"] + extra) == 1
    assert _files(root) == before
    assert script.main(args + ["--recertify", "ERR-001", "--record"] + extra) == 0   # both asked for
    assert script.main(args) == 0
