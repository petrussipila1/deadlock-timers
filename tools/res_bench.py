"""Resolution / layout bench: does every screen-geometric piece survive other screens?

    py.exe -u tools/res_bench.py            # all resolutions, clock OCR + detector + placement
    py.exe -u tools/res_bench.py --quick    # fewer detector ticks

Fixtures are the REAL 1080p screenshots (data/ocr_samples, plus calib/ shots in
%LOCALAPPDATA% when present) re-laid-out the way Deadlock's Panorama HUD would draw
them on another screen (hud.vcss rules, build 6882):
  * every element scales by s = H/1080 (16:9 targets: plain resize);
  * 21:9 + 'Inset HUD for 21x9' (default): the whole 16:9 HUD is centred, scene padding
    left/right;
  * 21:9 corners (inset off): top bar centred, lower-left HUD pinned left, minimap
    pinned right;
  * a game window placed on a second monitor = the same pixels at an offset rect.
The real 2560x1600 (16:10) screenshot sample_4 is used as is.
Windows DPI scaling (125/150%) changes no game pixels: the process is per-monitor
DPI aware, so all rects are physical px (checked separately, see the README).
"""
import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SAMPLES = ROOT / "data" / "ocr_samples"
CALIB = Path(os.environ.get("LOCALAPPDATA", "")) / "deadlock-timers" / "calib"

# (name, W, H, inset) - inset only matters on 21:9
RESOLUTIONS = [
    ("1920x1080", 1920, 1080, True),
    ("1600x900", 1600, 900, True),
    ("2560x1440", 2560, 1440, True),
    ("3840x2160", 3840, 2160, True),
    ("2560x1080 inset", 2560, 1080, True),
    ("2560x1080 corners", 2560, 1080, False),
    ("3440x1440 inset", 3440, 1440, True),
    ("3440x1440 corners", 3440, 1440, False),
]

# clock truth (data/ocr_samples/SAMPLES.md); sample_6 = Street Brawl round timer (skip)
CLOCKS = {"sample_1.jpg": 40 * 60 + 43, "sample_2.jpg": 5 * 60 + 27, "sample_3.jpg": 30 * 60 + 7,
          "sample_4.jpg": 21 * 60 + 39, "sample_5.jpg": 47 * 60 + 2}


def relayout(img, W, H, inset=True):
    """A 1920x1080 screenshot -> how Deadlock would draw that frame at W x H."""
    from PIL import Image, ImageFilter
    s = H / 1080.0
    base = img.convert("RGB").resize((round(img.width * s), H), Image.LANCZOS) if s != 1 else img.convert("RGB")
    bw = base.width
    if W == bw:
        return base
    if W < bw:                       # narrower than 16:9: not synthesised (sample_4 is real 16:10)
        raise ValueError("narrower than 16:9")
    # scene filler: the frame stretched + blurred (detectors never look there)
    canvas = base.resize((W, H), Image.BILINEAR).filter(ImageFilter.GaussianBlur(12))
    pad = (W - bw) // 2
    if inset:
        canvas.paste(base, (pad, 0))
        return canvas
    half = bw // 2
    canvas.paste(base.crop((0, 0, half, H)), (0, 0))                    # lower-left HUD: pinned left
    canvas.paste(base.crop((half, 0, bw, H)), (W - (bw - half), 0))      # minimap: pinned right
    top_h = round(160 * s)                                               # top bar + clock: centred
    canvas.paste(base.crop((0, 0, bw, top_h)), (pad, 0))
    return canvas


def clock_crop(full, rect=None):
    from deadlock_timers.clock_ocr import capture
    rect = rect or (0, 0, full.width, full.height)
    return full.crop(capture.clock_roi(rect))


def read_clock(ocr, full):
    from deadlock_timers.clock_ocr.source import ocr_read
    got, _texts = ocr_read(ocr, clock_crop(full))
    return got


class _Clk:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def run_detector(full, clock_s=None, inset=True, ticks=40, ocr=None):
    from deadlock_timers.detect import ImageSource, MatchDetector
    clk = _Clk()
    det = MatchDetector(source=ImageSource(full), clock=clk, hud_inset=inset, ocr=ocr)
    st = None
    for k in range(ticks):
        if clock_s is not None:
            det.set_match_time(clock_s + k)
        st = det.tick()
        clk.t += 1.0
    det.stop()
    return st


def placement_report(W, H, inset):
    from deadlock_timers.placement import CARD_BOX, card_layout, hud_obstacles, overlaps
    lay = card_layout((0, 0, W, H), 6, 24, inset)
    body = (lay["x"], lay["y"], lay["x"] + CARD_BOX["width"] * lay["s"], lay["y"] + min(lay["max_h"], 520 * lay["s"]))
    obs = hud_obstacles((0, 0, W, H), inset)
    hit = [k for k, b in obs.items() if overlaps(body, b)]
    return lay, hit


def fixtures():
    out = []
    for f in sorted(SAMPLES.glob("sample_*.jpg")):
        out.append({"file": f, "clock": CLOCKS.get(f.name)})
    for name, clock in (("20261128-190205_detect.png", 119), ("20261128-163734_full.png", 375)):
        if (CALIB / name).exists():
            out.append({"file": CALIB / name, "clock": clock})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    from PIL import Image
    from deadlock_timers.clock_ocr.winocr import WinOcr
    ocr = WinOcr()
    ticks = 20 if a.quick else 40
    try:
        fx = fixtures()
        # baseline at native 1080p, then every target resolution vs that baseline
        base = {}
        for f in fx:
            im = Image.open(f["file"]).convert("RGB")
            if im.size != (1920, 1080):
                continue
            base[f["file"].name] = run_detector(im, f["clock"], True, ticks, ocr)
        print(f"{'resolution':20s} {'clock':>7s} {'heroes':>8s} {'team':>5s} {'self':>5s} {'lane':>5s} "
              f"{'souls':>6s} {'items':>6s}  card")
        for name, W, H, inset in RESOLUTIONS:
            n_clock = ok_clock = 0
            agree = total = team_ok = self_ok = lane_ok = lane_n = souls_ok = souls_n = items_ok = items_n = 0
            wrong = 0
            issues = []
            t0 = time.time()
            for f in fx:
                im = Image.open(f["file"]).convert("RGB")
                if im.size != (1920, 1080):
                    continue
                full = relayout(im, W, H, inset)
                if f["clock"] is not None and f["file"].parent == SAMPLES:
                    n_clock += 1
                    got = read_clock(ocr, full)
                    ok_clock += got == f["clock"]
                    if got != f["clock"]:
                        issues.append(f"{f['file'].name}: clock {got} != {f['clock']} (single-frame OCR)")
                if f["file"].name == "sample_6.jpg":
                    continue                      # Street Brawl: no truth for the full detector
                b = base[f["file"].name]
                st = run_detector(full, f["clock"], inset, ticks, ocr)
                for sb, sr in zip(b["slots"], st["slots"]):
                    if sb["hero"]:
                        total += 1
                        agree += sr["hero"] == sb["hero"]
                        wrong += sr["hero"] is not None and sr["hero"] != sb["hero"]
                team_ok += st["team"] == b["team"]
                self_ok += st["my_hero"] == b["my_hero"]
                if b["lane"]:
                    lane_n += 1
                    lane_ok += st["lane"] == b["lane"]
                if b["my_souls"] is not None:
                    souls_n += 1
                    souls_ok += st["my_souls"] == b["my_souls"]
                    if st["my_souls"] != b["my_souls"]:
                        issues.append(f"{f['file'].name}: souls {st['my_souls']} != {b['my_souls']}")
                if b["my_items"]:
                    items_n += 1
                    items_ok += st["my_items"] == b["my_items"]
                    if st["my_items"] != b["my_items"]:
                        issues.append(f"{f['file'].name}: items {st['item_slots']} != {b['item_slots']}")
                if b["lane"] and st["lane"] != b["lane"]:
                    issues.append(f"{f['file'].name}: lane {st['lane']} != {b['lane']} marker {st['marker']}")
            nfx = sum(1 for f in fx if f["file"].name != "sample_6.jpg" and Image.open(f["file"]).size == (1920, 1080))
            lay, hit = placement_report(W, H, inset)
            print(f"{name:20s} {ok_clock}/{n_clock:<5d} {agree:3d}/{total:<4d} {team_ok}/{nfx:<3d} {self_ok}/{nfx:<3d} "
                  f"{lane_ok}/{lane_n:<3d} {souls_ok}/{souls_n:<4d} {items_ok}/{items_n:<4d} "
                  f"{lay['mode']} s={lay['s']:.2f} at ({lay['x']},{lay['y']}) max_h={lay['max_h']:.0f}"
                  f"{' OVERLAPS ' + ','.join(hit) if hit else ''}  wrong={wrong}  {time.time() - t0:.0f}s")
            for i in issues:
                print("      ", i)
        # real 16:10 screenshot
        s4 = Image.open(SAMPLES / "sample_4.jpg").convert("RGB")
        st = run_detector(s4, CLOCKS["sample_4.jpg"], True, ticks, ocr)
        lay, hit = placement_report(*s4.size, True)
        print(f"{'2560x1600 (real)':20s} clock={read_clock(ocr, s4) == CLOCKS['sample_4.jpg']} team={st['team']} "
              f"self={st['my_hero']} heroes={[s['hero'] for s in st['slots']]} souls={st['my_souls']} "
              f"marker={st['marker']} card {lay['mode']} s={lay['s']:.2f} ({lay['x']},{lay['y']}) "
              f"max_h={lay['max_h']:.0f}{' OVERLAPS ' + ','.join(hit) if hit else ''}")
    finally:
        ocr.close()


if __name__ == "__main__":
    main()
