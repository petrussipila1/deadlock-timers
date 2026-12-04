"""Regenerate research/expert_counters.json (and the packaged copy) from the game files.

Run after every patch, once data/raw is fresh (python3 -m deadlock_timers.datarefresh):

    python3 tools/expert_counters.py            # write both copies, print the review summary
    python3 tools/expert_counters.py --check    # exit 1 when the files on disk are stale or have problems
    python3 tools/expert_counters.py --show Haze Abrams

The curated threat table lives in deadlock_timers/expertcounters.py (EXPERT_POLICY). Every number in
the output is read from data/raw; entries whose ability / property / item is gone are listed under
"problems", and threat properties the curated table does not cover under "unreviewed".
"""
import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from deadlock_timers.expertcounters import PACKAGED_OUT, RAW, RESEARCH_OUT, generate  # noqa: E402


def dumps(table):
    return json.dumps(table, indent=1, ensure_ascii=False, sort_keys=True) + "\n"


def show(table, names):
    for n in names:
        h = table["heroes"].get(n)
        if not h:
            print(f"{n}: not in the table")
            continue
        print(f"== {n}")
        for t in h["tags"]:
            print(f"  [{t['tag']}] " + "; ".join(e["text"] for e in t["evidence"]))
        for c in h["counters"]:
            print(f"    p{c['prio']} {c['item']} ({c['slot'][0].upper()}{c['tier']}, {c['main'] or 'any'}"
                  f"{'' if c['confidence'] == 'H' else ', unverified'}) <- {c['vs']}: {c['why']}")
        for a in h["advice"]:
            print(f"    advice: {a}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--raw", default=str(RAW))
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--show", nargs="*")
    a = ap.parse_args(argv)
    table = generate(a.raw, generated=dt.date.today().isoformat())
    heroes = table["heroes"]
    print(f"build {table['game_build']}  {table['version']}: {len(heroes)} heroes, "
          f"{sum(len(h['tags']) for h in heroes.values())} threat tags, "
          f"{sum(len(h['counters']) for h in heroes.values())} hero-item answers, "
          f"{len(table['problems'])} problems, {len(table['unreviewed'])} unreviewed scan hits")
    for p in table["problems"]:
        print(f"  PROBLEM {p['where']}: {p['problem']}")
    for u in table["unreviewed"]:
        print(f"  unreviewed {u['hero']} [{u['tag']}] {u['evidence']}")
    if a.show is not None:
        show(table, a.show or sorted(heroes))
    if a.check:
        stale = []
        for p in (RESEARCH_OUT, PACKAGED_OUT):
            try:
                old = json.loads(p.read_text())
            except (OSError, ValueError):
                stale.append(f"{p}: missing")
                continue
            if dict(old, generated=None) != dict(table, generated=None):
                stale.append(f"{p}: differs from the game files")
        for s in stale:
            print("  STALE " + s)
        return 1 if stale or table["problems"] else 0
    for p in (RESEARCH_OUT, PACKAGED_OUT):
        p.write_text(dumps(table), encoding="utf-8")
        print(f"wrote {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
