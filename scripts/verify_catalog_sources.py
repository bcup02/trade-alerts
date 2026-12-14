"""Check that every file:line in the error catalog's ``sources`` still points at the code it was meant to.

    python scripts/verify_catalog_sources.py [--repos-root ~]          # check (fetch the repos first)
    python scripts/verify_catalog_sources.py --repin trend-meteor=SHA  # a strategy moved: follow the lines
    python scripts/verify_catalog_sources.py --fix                     # follow lines moved in this repo
    python scripts/verify_catalog_sources.py --record                  # anchor new / hand-edited citations

"The line exists" says nothing: by 2026-12-14 most citations had drifted onto unrelated code.  So
``catalog_source_anchors.json`` records, for each citation, the text of the cited line and the function it sits in,
which of the identical lines there it is, plus the commit of each other repo that was read.  A citation is right
only while its number is still exactly that line at that commit.

``--fix`` / ``--repin`` move a citation only when its line can be identified again (same function, same text, same
number of identical lines there); anything else is reported and left for a person.  ``--record`` blesses whatever the
catalog's line number reads now, for citations that have no anchor -- read what it prints before committing.

The strategy and ops-notify repos are private, so their half runs by hand (like ``verify_registry_evidence.py``);
CI checks this repo's own citations and that the anchors cover the catalog and match the registry's ``sources``.
After any change to the catalog, regenerate and republish the risk register.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = Path("src/trade_alerts/catalog/fleet-error-catalog-v2.json")
REGISTRY = Path("src/trade_alerts/catalog/fleet-rollout-registry.json")
ANCHORS = Path("scripts/catalog_source_anchors.json")
LOCAL = "trade-alerts"
#: path prefix in a citation -> (repo key, prefix to drop before reading the file in that repo)
PREFIXES = (
    ("src/btc_competition/", "btc-competition", ""),
    ("src/trend_meteor/", "trend-meteor", ""),
    ("eth_dual_ema/", "eth-dual-ema", ""),
    ("ops-notify/", "ops-notify", "ops-notify/"),
    ("trade-alerts/", LOCAL, "trade-alerts/"),
    ("src/trade_alerts/", LOCAL, ""),
)
REPO_DIRS = {
    "btc-competition": "btc-bull-market-competition",
    "trend-meteor": "ed-seykota-systematic-trend-following",
    "eth-dual-ema": "my-crypto-bot",
    "ops-notify": "ops-notify",
}
#: Projects whose anchors must be read at the registry's ``sources`` commit.  eth-dual-ema is not here yet: its
#: registry commit predates ``eth_dual_ema/`` altogether, so its citations are anchored at what A1 runs.
PINNED_BY_REGISTRY = ("btc-competition", "trend-meteor")


def locate(source: str) -> tuple[str, str, int]:
    """``(repo key, path inside that repo, line)`` of one citation."""
    path, _, line = source.rpartition(":")
    for prefix, key, drop in PREFIXES:
        if path.startswith(prefix):
            return key, path[len(drop):], int(line)
    raise ValueError(f"no repo known for {source!r}")


def function_at(lines: list[str], number: int) -> str:
    """Dotted name of the innermost class / function around a line; "" at module level."""
    names: list[str] = []

    def walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                start = min([child.lineno] + [d.lineno for d in child.decorator_list])
                if not start <= number <= child.end_lineno:
                    continue
                names.append(child.name)
            walk(child)

    walk(ast.parse("\n".join(lines)))
    return ".".join(names)


class Reader:
    def __init__(self, root: Path, repos_root: Path, commits: dict[str, str]):
        self.root, self.repos_root, self.commits = root, repos_root, commits
        self._cache: dict[tuple[str, str], list[str]] = {}

    def lines(self, key: str, path: str) -> list[str]:
        if (key, path) not in self._cache:
            if key == LOCAL:
                text = (self.root / path).read_text(encoding="utf-8")
            else:
                done = subprocess.run(
                    ["git", "-C", str(self.repos_root / REPO_DIRS[key]), "show", f"{self.commits[key]}:{path}"],
                    capture_output=True, text=True, encoding="utf-8")
                if done.returncode:
                    raise OSError(done.stderr.strip())
                text = done.stdout
            self._cache[(key, path)] = text.split("\n")
        return self._cache[(key, path)]


def describe(lines: list[str], number: int) -> dict:
    """The anchor of one line.  ``nth`` of ``of``: identical lines in the same function."""
    if not 1 <= number <= len(lines) or not lines[number - 1].strip():
        raise ValueError(f"line {number} is blank or past the end")
    text, function = lines[number - 1].strip(), function_at(lines, number)
    twins = [i for i, line in enumerate(lines, 1) if line.strip() == text and function_at(lines, i) == function]
    return {"function": function, "line": text, "nth": twins.index(number) + 1, "of": len(twins)}


def find(lines: list[str], anchor: dict) -> int | None:
    """Where the anchored line is now, or None when it cannot be told."""
    twins = [i for i, line in enumerate(lines, 1)
             if line.strip() == anchor["line"] and function_at(lines, i) == anchor["function"]]
    return twins[anchor["nth"] - 1] if len(twins) == anchor["of"] else None


def cited(catalog: dict) -> list[tuple[str, str]]:
    return [(entry["error_id"], source) for entry in catalog["entries"] for source in entry["sources"]]


def check(catalog: dict, anchors: dict, reader: Reader, local_only: bool = False) -> tuple[list[str], dict]:
    """``(problems, moves)``; ``moves`` is ``{(error_id, source): new source}`` for lines that only moved."""
    problems: list[str] = []
    moves: dict[tuple[str, str], str] = {}
    wanted = set(cited(catalog))
    for error_id, sources in anchors["anchors"].items():
        problems += [f"{error_id} {s}: anchor for a citation the catalog no longer has"
                     for s in sources if (error_id, s) not in wanted]
    for error_id, source in cited(catalog):
        anchor = anchors["anchors"].get(error_id, {}).get(source)
        if anchor is None:
            problems.append(f"{error_id} {source}: not anchored (check the line, then --record)")
            continue
        try:
            key, path, number = locate(source)
            if local_only and key != LOCAL:
                continue
            lines = reader.lines(key, path)
            found = find(lines, anchor)
            if found == number:          # the same line, in the same function, and the same one of its twins
                continue
        except (OSError, ValueError, SyntaxError, KeyError) as exc:
            problems.append(f"{error_id} {source}: cannot be read: {exc}")
            continue
        if found is None:
            problems.append(f"{error_id} {source}: {anchor['function'] or '<module>'} no longer has that line "
                            f"the same number of times; find it by hand: {anchor['line']}")
        else:
            moved = f"{source.rpartition(':')[0]}:{found}"
            moves[(error_id, source)] = moved
            problems.append(f"{error_id} {source}: the cited line is now {moved}")
    return problems, moves


def move_sources(text: str, moves: dict[tuple[str, str], str]) -> str:
    """Rewrite cited line numbers in the catalog's text, leaving its formatting alone."""
    for error_id in {error_id for error_id, _ in moves}:
        start = text.index('"sources"', text.index(f'"error_id": "{error_id}"'))
        end = text.index("]", start)
        block = re.sub(r'"([^"]+:\d+)"', lambda m: f'"{moves.get((error_id, m[1]), m[1])}"', text[start:end])
        text = text[:start] + block + text[end:]
    return text


def rekey(anchors: dict, moves: dict[tuple[str, str], str]) -> dict:
    """Anchors under their new citations.  Built afresh, so one line moving onto another's old number is safe."""
    return {error_id: {moves.get((error_id, source), source): anchor for source, anchor in sources.items()}
            for error_id, sources in anchors.items()}


def record(catalog: dict, anchors: dict, reader: Reader) -> list[str]:
    """Anchor citations that have none, drop anchors nothing cites.  Returns what was newly anchored."""
    kept: dict[str, dict] = {}
    added: list[str] = []
    for error_id, source in cited(catalog):
        anchor = anchors["anchors"].get(error_id, {}).get(source)
        if anchor is None:
            key, path, number = locate(source)
            anchor = describe(reader.lines(key, path), number)
            added.append(f"{error_id} {source} [{anchor['function']}] {anchor['line']}")
        kept.setdefault(error_id, {})[source] = anchor
    anchors["anchors"] = kept
    return added


def dump(path: Path, anchors: dict) -> None:
    path.write_text(json.dumps(anchors, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repos-root", type=Path, default=Path.home())
    parser.add_argument("--root", type=Path, default=ROOT, help="trade-alerts checkout (default: this one)")
    parser.add_argument("--repin", action="append", default=[], metavar="KEY=SHA")
    parser.add_argument("--fix", action="store_true")
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args(argv)

    catalog_path, anchors_path = args.root / CATALOG, args.root / ANCHORS
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    anchors = json.loads(anchors_path.read_text(encoding="utf-8"))
    for item in args.repin:
        key, _, sha = item.partition("=")
        if key not in REPO_DIRS:
            parser.error(f"--repin: unknown repo {key!r}; one of {', '.join(REPO_DIRS)}")
        done = subprocess.run(["git", "-C", str(args.repos_root / REPO_DIRS[key]), "rev-parse", f"{sha}^{{commit}}"],
                              capture_output=True, text=True)
        if not sha or done.returncode:
            parser.error(f"--repin {item}: no such commit (fetch first?)")
        anchors["commits"][key] = done.stdout.strip()
    reader = Reader(args.root, args.repos_root, anchors["commits"])

    if args.record:
        for line in record(catalog, anchors, reader):
            print("anchored", line)
        dump(anchors_path, anchors)
    problems, moves = check(catalog, anchors, reader)
    if moves and (args.fix or args.repin):
        catalog_path.write_text(move_sources(catalog_path.read_text(encoding="utf-8"), moves), encoding="utf-8")
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        anchors["anchors"] = rekey(anchors["anchors"], moves)
        for (error_id, old), new in moves.items():
            print(f"moved {error_id} {old} -> {new}")
        problems, _ = check(catalog, anchors, reader)
    if args.repin or (args.fix and moves):
        dump(anchors_path, anchors)
    for problem in problems:
        print(problem)
    print(f"{len(cited(catalog))} citations, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
