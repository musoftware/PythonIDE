"""Ratchet on big source files: no file under radide/ may pass LIMIT lines, except the ones listed in
file_sizes_baseline.json, and those may not grow past their listed size (plus a little slack).

    python samples/Tests/Architecture/FileSizes/test_file_sizes.py            (exit code = failures)
    python samples/Tests/Architecture/FileSizes/test_file_sizes.py --update   (after splitting: lower the baseline)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
BASELINE = HERE / "file_sizes_baseline.json"
LIMIT = 1500
SLACK = 50
SKIP = ("radide/tutorials/",)


def sizes() -> dict[str, int]:
    out = {}
    for p in (ROOT / "radide").rglob("*.py"):
        rel = p.relative_to(ROOT).as_posix()
        if "__pycache__" in rel or "node_modules" in rel or rel.startswith(SKIP):
            continue
        n = p.read_bytes().count(b"\n")
        if n > LIMIT:
            out[rel] = n
    return out


def main(argv: list[str]) -> int:
    now = sizes()
    if "--update" in argv:
        BASELINE.write_text(json.dumps(dict(sorted(now.items())), indent=1) + "\n", encoding="utf-8")
        print(f"baseline written: {len(now)} files over {LIMIT} lines")
        return 0
    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    new = {f: n for f, n in now.items() if f not in base}
    grown = {f: (base[f], n) for f, n in now.items() if f in base and n > base[f] + SLACK}
    for f, n in sorted(new.items()):
        print(f"FAIL {f}: {n} lines (limit {LIMIT}) - split it by responsibility")
    for f, (a, b) in sorted(grown.items()):
        print(f"FAIL {f}: grew from {a} to {b} lines - put the new code in another module")
    failed = len(new) + len(grown)
    print(f"{'PASS' if not failed else 'FAIL'}: {len(now)} files over {LIMIT} lines (baseline {len(base)})")
    return failed


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
