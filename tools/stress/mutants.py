"""Mutation test (GEX PRO 1.0, the v1 plan's D3): do the tests notice when the math is wrong?

  python tools/stress/mutants.py [--per-file N] [--seed S] [--only engine|smile|pricing]

For engine.py, smile.py and pricing.py: every mutation site the stdlib `ast` finds (a comparison flipped, + and -
swapped, * and / swapped, a unary minus dropped, an integer constant +1, "call"/"put" or "C"/"P" swapped), a fixed-seed
sample of N per file, each written into a scratch copy of the repository and judged by that file's tests (failfast,
in a subprocess). KILLED = a test failed; SURVIVED = every test passed (the tests miss it); TIMEOUT counts as killed
(an infinite loop is noticed). Score = killed / run. Each survivor is printed with its line, to be killed by a new
test or listed as equivalent with a reason (docs/MAP.md, Proof).

Nothing in the checkout changes: the copy is in a temporary folder, removed afterwards."""
from __future__ import annotations

import argparse
import ast
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TARGETS = {
    "engine": ("gexsys/engine.py", ["tests.test_engine", "tests.test_gex_invariants", "tests.test_engine_precision"]),
    "smile": ("gexsys/smile.py", ["tests.test_smile", "tests.test_verify_smile", "tests.test_gex_invariants"]),
    "pricing": ("gexsys/pricing.py", ["tests.test_pricing", "tests.test_gex_invariants", "tests.test_engine_precision"]),
}
SWAP_CMP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq}
SWAP_BIN = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult}
SWAP_STR = {"call": "put", "put": "call", "C": "P", "P": "C"}
TIMEOUT = 300


def sites(tree: ast.AST) -> list[tuple[int, int, str]]:
    """(node index in ast.walk order, line, description) for every mutable node."""
    out = []
    for i, n in enumerate(ast.walk(tree)):
        if isinstance(n, ast.Compare) and type(n.ops[0]) in SWAP_CMP:
            out.append((i, n.lineno, f"{type(n.ops[0]).__name__} -> {SWAP_CMP[type(n.ops[0])].__name__}"))
        elif isinstance(n, ast.BinOp) and type(n.op) in SWAP_BIN:
            out.append((i, n.lineno, f"{type(n.op).__name__} -> {SWAP_BIN[type(n.op)].__name__}"))
        elif isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            out.append((i, n.lineno, "drop unary minus"))
        elif isinstance(n, ast.Constant) and type(n.value) is int and not isinstance(n.value, bool):
            out.append((i, n.lineno, f"{n.value} -> {n.value + 1}"))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in SWAP_STR:
            out.append((i, n.lineno, f"{n.value!r} -> {SWAP_STR[n.value]!r}"))
    return out


def mutate(src: str, index: int) -> str:
    tree = ast.parse(src)
    for i, n in enumerate(ast.walk(tree)):
        if i != index:
            continue
        if isinstance(n, ast.Compare):
            n.ops[0] = SWAP_CMP[type(n.ops[0])]()
        elif isinstance(n, ast.BinOp):
            n.op = SWAP_BIN[type(n.op)]()
        elif isinstance(n, ast.UnaryOp):
            n.op = ast.UAdd()
        elif isinstance(n.value, str):
            n.value = SWAP_STR[n.value]
        else:
            n.value += 1
        break
    return ast.unparse(tree)


def run_tests(copy: Path, tests: list[str]) -> str:
    try:
        r = subprocess.run([sys.executable, "-m", "unittest", "-f", *tests], cwd=copy, capture_output=True,
                           timeout=TIMEOUT, env={**__import__("os").environ, "GEX_OFF_HOSTS": "api.nasdaq.com"})
    except subprocess.TimeoutExpired:
        return "TIMEOUT"
    return "SURVIVED" if r.returncode == 0 else "KILLED"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--per-file", type=int, default=40)
    ap.add_argument("--seed", type=int, default=20261129)
    ap.add_argument("--only", choices=sorted(TARGETS))
    a = ap.parse_args(argv)
    rnd = random.Random(a.seed)
    total = killed = 0
    survivors = []
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "repo"
        shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "notes", "__pycache__", "data", ".state",
                                                                   "node_modules", "*.pyc"))
        for name, (rel, tests) in TARGETS.items():
            if a.only and name != a.only:
                continue
            src = (ROOT / rel).read_text(encoding="utf-8")
            if run_tests(copy, tests) != "SURVIVED":
                print(f"{name}: the tests fail on the unmutated code; stopping")
                return 2
            all_sites = sites(ast.parse(src))
            pick = sorted(rnd.sample(all_sites, min(a.per_file, len(all_sites))))
            k = 0
            for idx, line, what in pick:
                (copy / rel).write_text(mutate(src, idx), encoding="utf-8")
                verdict = run_tests(copy, tests)
                k += verdict != "SURVIVED"
                if verdict == "SURVIVED":
                    survivors.append(f"{rel}:{line}  {what}  | {src.splitlines()[line - 1].strip()[:90]}")
                print(f"  {verdict:8s} {rel}:{line}  {what}", flush=True)
            (copy / rel).write_text(src, encoding="utf-8")
            print(f"{name}: {k} of {len(pick)} killed ({len(all_sites)} sites, seed {a.seed})", flush=True)
            total, killed = total + len(pick), killed + k
    print(f"\nSCORE {killed}/{total} = {killed / max(total, 1):.0%}")
    if survivors:
        print("SURVIVORS (kill with a test, or list as equivalent with a reason):", *survivors, sep="\n  ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
