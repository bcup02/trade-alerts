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


def test_citations_into_this_repo_still_read_as_anchored():
    anchors = _json(script.ANCHORS)
    reader = script.Reader(_ROOT, _ROOT.parent, anchors["commits"])
    problems, _ = script.check(_json(script.CATALOG), anchors, reader, local_only=True)
    assert not problems, "\n".join(problems) + "\nrun: python scripts/verify_catalog_sources.py --fix"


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
