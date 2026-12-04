"""Bench the match detector on screenshot fixtures (truth read by eye) or live.

    py.exe tools/detect_bench.py              # fixtures: found vs truth, per-slot scores
    py.exe tools/detect_bench.py --live 60    # live game for N seconds (read-only), prints state changes
    py.exe tools/detect_bench.py --save       # live: also save one full screenshot to calib/ (only
                                              #   while Deadlock is the foreground window)
"""
import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from deadlock_timers.detect import ImageSource, MatchDetector  # noqa: E402

def _local_appdata():
    if os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"])
    hits = sorted(Path("/mnt/c/Users").glob("*/AppData/Local/deadlock-timers"))     # WSL dev
    return hits[0].parent if hits else Path.home()


CALIB = _local_appdata() / "deadlock-timers" / "calib"
SAMPLES = ROOT / "data" / "ocr_samples"

EMPTY = ""      # no portrait in this slot: any assertion is wrong

# Truth established by looking at the screenshots (hero art + scoreboard names).
# Slots left->right; own team = left 6. None = not asserted in truth (skip).
FIXTURES = [
    {"file": CALIB / "20261128-163734_full.png", "clock": 375, "midboss_up": True, "souls": 2520,
     "team": 1, "my_hero": "Vindicta", "lane": "Broadway",
     "slots": ["Mo & Krill", "Grey Talon", "Vindicta", "Holliday", "Haze", "Rat King",
               "Shiv", "Seven", "Yamato", "Paradox", "Nurse Harrow", "Venator"]},
    {"file": CALIB / "20261128-164044_full.png", "clock": 566, "midboss_up": True, "souls": 1240,
     "team": 1, "my_hero": "Vindicta", "lane": "Broadway",
     "slots": ["Mo & Krill", "Grey Talon", "Vindicta", "Holliday", "Haze", "Rat King",
               "Shiv", "Seven", "Yamato", "Paradox", "Nurse Harrow", "Venator"]},
    # live, this PC, standard 6v6 (Infernus, Greenwich: minimap label at 1:59).
    # Laners = the heroes the game marks with the fainter in-lane backdrop.
    {"file": CALIB / "20261128-190045_detect.png", "clock": 39, "midboss_up": True, "souls": 600,
     "team": 1, "my_hero": "Infernus", "lane": None,      # 0:39: before lane voting starts
     "ally_laner": None, "enemy_laners": None,
     "slots": ["Infernus", "Kelvin", "Grey Talon", "Lash", "Paradox", "Victor",
               "Drifter", "Mo & Krill", "Baba", "The Doorman", "Vyper", "Wraith"]},
    {"file": CALIB / "20261128-190205_detect.png", "clock": 119, "midboss_up": True, "souls": 372,
     "team": 1, "my_hero": "Infernus", "lane": "Greenwich",
     "ally_laner": "Kelvin", "enemy_laners": ["Drifter", "Mo & Krill"],
     "slots": ["Infernus", "Kelvin", "Grey Talon", "Lash", "Paradox", "Victor",
               "Drifter", "Mo & Krill", "Baba", "The Doorman", "Vyper", "Wraith"]},
    # live, this PC: Street Brawl round 3 (4v4, no score boxes), own = Venator
    {"file": CALIB / "20261128-185317_detect.png", "clock": None,
     "team": 1, "my_hero": "Venator", "lane": None,
     "slots": [EMPTY, EMPTY, "Venator", "Rat King", "Nurse Harrow", "Paradox",
               "Ivy", "The Doorman", "Lady Geist", "Mirage", EMPTY, EMPTY]},
    # public Steam screenshot, scoreboard open (names under portraits, ru client);
    # own = Shiv ("The Watcher": highlighted backdrop + bright name)
    {"file": SAMPLES / "sample_1.jpg", "clock": 2443, "midboss_up": False, "souls": 7815, "team": 1, "my_hero": "Shiv", "lane": None,
     "slots": ["Solomon", "Seven", "Rat King", "Shiv", "Kelvin", "Holliday",
               "Drifter", "Venator", "Graves", "Dynamo", "Pocket", "Yamato"]},
]


class FakeClock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def run_fixture(fx, ticks=60):
    from PIL import Image
    clk = FakeClock()
    det = MatchDetector(source=ImageSource(Image.open(fx["file"])), clock=clk)
    cpu = []
    for k in range(ticks):
        if fx["clock"] is not None:
            det.set_match_time(fx["clock"] + k)
        t0 = time.perf_counter()
        st = det.tick()
        cpu.append(round((time.perf_counter() - t0) * 1000, 1))
        clk.t += 1.0
    det.stop()          # closes the OCR worker it started
    return st, cpu


def fixtures():
    tot = ok = wrong = 0
    for fx in FIXTURES:
        if not Path(fx["file"]).exists():
            print("missing", fx["file"])
            continue
        st, cpu = run_fixture(fx)
        print(f"\n== {Path(fx['file']).name}  team={st['team']} (truth {fx['team']})  "
              f"my_hero={st['my_hero']} {st['my_hero_conf']} (truth {fx['my_hero']})  "
              f"lane={st['lane']} {st['lane_conf']} (truth {fx['lane']})")
        steady = sorted(cpu[-10:])
        if fx.get("enemy_laners") is not None or fx.get("ally_laner") is not None:
            print(f"   laners: ally={st['ally_laner']} (truth {fx.get('ally_laner')}) "
                  f"enemy={st['enemy_laners']} (truth {fx.get('enemy_laners')}); in-lane slots now {st['in_lane_slots']}")
        print(f"   souls={st['my_souls']} conf={st['my_souls_conf']} (truth {fx.get('souls')})  "
              f"items={st['my_items']}  slots={st['item_slots']}")
        print(f"   scoreboard_open={st['scoreboard_open']} enemy_items={st['enemy_items']}")
        print(f"   midboss_up={st['midboss_up']} (truth {fx.get('midboss_up')}) respawn_at={st['midboss_respawn_at']} "
              f"rift={st['rift_announced_at']} camps up/down/unsure="
              f"{sum(v['up'] is True for v in st['camps'].values())}/{sum(v['up'] is False for v in st['camps'].values())}/"
              f"{sum(v['up'] is None for v in st['camps'].values())} camp_events={len(st['camp_events'])} box_events={len(st['box_events'])}")
        print(f"   ms/tick: first {cpu[0]} (template build), ID phase max {max(cpu[1:])}, "
              f"steady median {steady[len(steady)//2]}; "
              f"marker {st['marker']}; problems {st['problems']}")
        for i, (s, truth) in enumerate(zip(st["slots"], fx["slots"])):
            tag = "ok" if s["hero"] == (truth or None) else ("--" if s["hero"] is None else "WRONG")
            if truth is not None:
                tot += 1
                ok += s["hero"] == (truth or None)
                wrong += s["hero"] is not None and s["hero"] != truth
            print(f"   slot {i:2d} {tag:5s} found={s['hero']!s:14s} conf={s['conf']:.2f} "
                  f"truth={truth!s:14s} top={s['top']}")
    if tot:
        print(f"\nportraits: {ok}/{tot} correct ({100*ok/tot:.0f}%), {wrong} wrong assertions, "
              f"{tot-ok-wrong} withheld")


def live(seconds, save, clock=False, jsonl=None):
    import json
    from deadlock_timers.failures import FailureLog
    det = MatchDetector(log=FailureLog())
    ck = None
    if clock:                    # feed the HUD clock like the app does
        from deadlock_timers.clock_ocr.source import OcrClock
        ck = OcrClock()
        ck.start()
    if save:
        from deadlock_timers.clock_ocr import capture
        from deadlock_timers.detect import ScreenSource
        src = ScreenSource()
        r = src.rect()
        if r and src.foreground():
            p = CALIB / (time.strftime("%Y%m%d-%H%M%S") + "_detect.png")
            capture.grab((r[0], r[1], r[0] + r[2], r[1] + r[3])).save(p)
            print("saved", p)
        else:
            print("not saved: Deadlock is not the foreground window")
    det.start()
    out = open(jsonl, "a", encoding="utf-8") if jsonl else None
    try:
        seq, t_end = -1, time.time() + seconds
        while time.time() < t_end:
            if ck is not None:
                det.set_match_time(ck.read())
            st = det.state()
            if out:
                out.write(json.dumps({"t": time.time(), "mt": det.match_time(), "souls": st["my_souls"],
                                      "souls_conf": st["my_souls_conf"], "marker": st["marker"],
                                      "camp_events": len(st["camp_events"]), "box_events": len(st["box_events"]),
                                      "problems": st["problems"]}) + "\n")
                out.flush()
            if st["seq"] != seq:
                seq = st["seq"]
                print(time.strftime("%H:%M:%S"), {k: st[k] for k in (
                    "my_hero", "team", "lane", "lane_conf", "my_souls", "ally_laner", "enemy_laners",
                    "problems", "cpu_ms")})
                for e in st["camp_events"][-1:] + st["box_events"][-1:]:
                    print("   event:", e)
            time.sleep(1.0)
    finally:
        det.stop()
        if ck is not None:
            ck.stop()
        if out:
            out.close()
        print("episodes:")
        for row in det.income.diag:
            print("  ", row)
        print("camp events:", det.state()["camp_events"])
        print("box events:", det.state()["box_events"])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", type=int, default=0)
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--clock", action="store_true", help="live: feed the HUD clock (OcrClock)")
    ap.add_argument("--jsonl", help="live: append one state row per second to this file")
    a = ap.parse_args()
    if a.live or a.save:
        live(a.live, a.save, a.clock, a.jsonl)
    else:
        fixtures()
