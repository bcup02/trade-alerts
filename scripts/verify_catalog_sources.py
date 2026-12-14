"""Check that every file:line in the error catalog's ``sources`` still points at the code it was meant to.

    python scripts/verify_catalog_sources.py [--repos-root ~]          # check (fetch the repos first)
    python scripts/verify_catalog_sources.py --repin trend-meteor=SHA  # a strategy moved: follow the lines
    python scripts/verify_catalog_sources.py --fix                     # follow lines moved in this repo
    python scripts/verify_catalog_sources.py --record                  # anchor newly added citations
    python scripts/verify_catalog_sources.py --recertify ERR-024       # you re-read this entry's lines yourself

"The line exists" says nothing: by 2026-12-14 most citations had drifted onto unrelated code.  So
``catalog_source_anchors.json`` records, for each citation, the text of the cited line and the function it sits in,
which of the identical lines there it is, plus the commit of each other repo that was read.  A citation is right
only while its number is still exactly that line at that commit.

Identical lines in one function cannot be told apart by their text: swap the two branches they sit in and the
"second one" means something else.  Those anchors also record a digest of the whole function, and stop holding as
soon as anything in it changes.

``--fix`` / ``--repin`` move a citation only when its line can be identified again; anything else is left for a
person, who sets the catalog's line numbers for that entry and passes ``--recertify`` (in the same command when
repinning); only the named entries are re-read.  ``--record`` anchors citations that were added; it refuses an entry that also lost one, because that
is how a mistyped line number would be blessed.  Nothing is written unless the result passes the check.

The strategy and ops-notify repos are private, so their half runs by hand (like ``verify_registry_evidence.py``);
CI checks this repo's own citations and that the anchors cover the catalog and match the registry's ``sources``.
After any change to the catalog, regenerate and republish the risk register.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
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


class Refused(Exception):
    """An anchor would have to be blessed without anyone having said so."""


def scope_at(lines: list[str], number: int) -> tuple[str, tuple[int, int]]:
    """Dotted name of the innermost class / function around a line and its first and last line; at module level
    ``""`` and the whole file."""
    names: list[str] = []
    span = (1, len(lines))

    def walk(node: ast.AST) -> None:
        nonlocal span
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                start = min([child.lineno] + [d.lineno for d in child.decorator_list])
                if not start <= number <= child.end_lineno:
                    continue
                names.append(child.name)
                span = (start, child.end_lineno)
            walk(child)

    walk(ast.parse("\n".join(lines)))
    return ".".join(names), span


def function_at(lines: list[str], number: int) -> str:
    return scope_at(lines, number)[0]


def scope_digest(lines: list[str], number: int) -> str:
    """Of the text around a line (indentation kept, blank lines not), so that it does not depend on the Python
    version the way an ``ast.dump`` would."""
    first, last = scope_at(lines, number)[1]
    text = "\n".join(line.rstrip() for line in lines[first - 1:last] if line.strip())
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def twins_of(lines: list[str], text: str, function: str) -> list[int]:
    """Lines reading ``text`` in ``function``."""
    return [i for i, line in enumerate(lines, 1) if line.strip() == text and function_at(lines, i) == function]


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
    """The anchor of one line.  ``nth`` of ``of``: identical lines in the same function; ``scope``: only when there
    are several, what that function read when the choice among them was made."""
    if not 1 <= number <= len(lines) or not lines[number - 1].strip():
        raise ValueError(f"line {number} is blank or past the end")
    text, function = lines[number - 1].strip(), function_at(lines, number)
    twins = twins_of(lines, text, function)
    anchor = {"function": function, "line": text, "nth": twins.index(number) + 1, "of": len(twins)}
    if len(twins) > 1:
        anchor["scope"] = scope_digest(lines, number)
    return anchor


def find(lines: list[str], anchor: dict) -> int | None:
    """Where the anchored line is now, or None when it cannot be told."""
    twins = twins_of(lines, anchor["line"], anchor["function"])
    if len(twins) != anchor["of"]:
        return None
    number = twins[anchor["nth"] - 1]
    if len(twins) > 1 and scope_digest(lines, number) != anchor.get("scope"):
        return None
    return number


def cited(catalog: dict) -> list[tuple[str, str]]:
    return [(entry["error_id"], source) for entry in catalog["entries"] for source in entry["sources"]]


def repeated(catalog: dict) -> list[str]:
    """An entry citing one place twice: one of the two anchors has been lost."""
    seen: set[tuple[str, str]] = set()
    problems = []
    for item in cited(catalog):
        if item in seen:
            problems.append(f"{item[0]} {item[1]}: cited twice in one entry")
        seen.add(item)
    return problems


def check(catalog: dict, anchors: dict, reader: Reader, local_only: bool = False) -> tuple[list[str], dict]:
    """``(problems, moves)``; ``moves`` is ``{(error_id, source): new source}`` for lines that only moved."""
    problems: list[str] = repeated(catalog)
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
            problems.append(f"{error_id} {source}: cannot tell which line of {anchor['function'] or '<module>'} "
                            f"this is now; find it by hand: {anchor['line']}")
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


def record(catalog: dict, anchors: dict, reader: Reader, recertify: frozenset[str] = frozenset(),
           everything: bool = True) -> list[str]:
    """Re-read every anchor of the ``recertify`` entries; with ``everything`` (``--record``) also anchor citations
    that have none and drop anchors nothing cites, in any entry.  Without it other entries are left exactly as they
    were, for the check to report.  Returns what was anchored.  An entry that both loses and gains an anchor is
    refused unless named."""
    kept: dict[str, dict] = {} if everything else {
        error_id: dict(sources) for error_id, sources in anchors["anchors"].items() if error_id not in recertify}
    added: list[str] = []
    gained: set[str] = set()
    for error_id, source in cited(catalog):
        if not everything and error_id not in recertify:
            continue
        anchor = anchors["anchors"].get(error_id, {}).get(source)
        if anchor is None or error_id in recertify:
            if anchor is None:
                gained.add(error_id)
            key, path, number = locate(source)
            anchor = describe(reader.lines(key, path), number)
            added.append(f"{error_id} {source} [{anchor['function']}] {anchor['line']}")
        kept.setdefault(error_id, {})[source] = anchor
    replaced = [f"{error_id} {source} (was: {anchor['line']})"
                for error_id, sources in anchors["anchors"].items() if error_id in gained - recertify
                for source, anchor in sources.items() if source not in kept[error_id]]
    if replaced:
        raise Refused("these citations would be replaced, not added; read the new lines, then --recertify the entry:\n  "
                      + "\n  ".join(replaced))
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
    parser.add_argument("--recertify", action="append", default=[], metavar="ERR-NNN")
    args = parser.parse_args(argv)

    catalog_path, anchors_path = args.root / CATALOG, args.root / ANCHORS
    catalog_text = catalog_path.read_text(encoding="utf-8")
    catalog = json.loads(catalog_text)
    anchors = json.loads(anchors_path.read_text(encoding="utf-8"))
    unknown = set(args.recertify) - {error_id for error_id, _ in cited(catalog)}
    if unknown:
        parser.error(f"--recertify: no citations under {', '.join(sorted(unknown))}")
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

    # Everything is worked out in memory and written only if the result passes: a half-moved catalog would have
    # lost what the unmoved citations meant.
    report: list[str] = []
    moved_text = catalog_text
    if args.record or args.recertify:
        try:
            report += [f"anchored {line}" for line in record(catalog, anchors, reader, frozenset(args.recertify),
                                                            everything=args.record)]
        except (Refused, OSError, ValueError, SyntaxError, KeyError) as exc:
            print(exc)
            print("nothing written")
            return 1
    if args.fix or args.repin:
        _, moves = check(catalog, anchors, reader)
        if moves:
            moved_text = move_sources(catalog_text, moves)
            catalog = json.loads(moved_text)
            anchors["anchors"] = rekey(anchors["anchors"], moves)
            report += [f"moved {error_id} {old} -> {new}" for (error_id, old), new in moves.items()]
    problems, _ = check(catalog, anchors, reader)
    for line in report + problems:
        print(line)
    writing = args.record or args.recertify or args.fix or args.repin
    if writing and problems:
        print("nothing written")
    elif writing:
        if moved_text != catalog_text:
            catalog_path.write_text(moved_text, encoding="utf-8")
        dump(anchors_path, anchors)
    print(f"{len(cited(catalog))} citations, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
