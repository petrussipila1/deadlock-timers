"""OCR clock bench + live calibration (Windows Python).

    py.exe -u tools/ocr_bench.py                 # synthetic bench (both paths)
    py.exe -u tools/ocr_bench.py --n 60 --quick  # smaller run
    py.exe -u tools/ocr_bench.py --calibrate     # grab live screen, save crops, OCR it

Synthetic set: the real HUD font (VALVE Pulp bold, read from the game install)
+ Windows fonts, at 1080p/1440p/1600p/2160p HUD scale, cream text on a blurred
dark pill over noisy coloured scenes, 50% JPEG'd, 20% shifted +8 px (dead),
times 0:00..75:59. Reports exact-match accuracy + latency for
(a) Windows OCR after preprocessing and (b) digit templates after
self-calibration, plus real screenshots in data/ocr_samples/ if present
(filename must contain the true time as m-ss or mm-ss, e.g. clock_12-34.png).
"""
import argparse
import os
import random
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np                                              # noqa: E402
from PIL import Image, ImageDraw, ImageFilter, ImageFont        # noqa: E402

from deadlock_timers.clock_ocr import capture                   # noqa: E402
from deadlock_timers.clock_ocr.parse import fmt_clock, parse_clock_text  # noqa: E402
from deadlock_timers.clock_ocr.templates import DigitTemplates  # noqa: E402
from deadlock_timers.clock_ocr.source import ocr_read           # noqa: E402
from deadlock_timers.clock_ocr.winocr import WinOcr             # noqa: E402

def _game_font():
    from deadlock_timers.config import _deadlock_dir
    d = _deadlock_dir()
    return str(d / "panorama" / "fonts" / "valvepulp-bold.ttf") if d else "bahnschrift.ttf"


GAME_FONT = _game_font()                     # the HUD clock font, read in place from this PC's install
FONTS = [GAME_FONT, "bahnschrift.ttf", "arialbd.ttf", "segoeuib.ttf", "verdanab.ttf", "consola.ttf"]
SCALES = [1.0, 4 / 3, 1600 / 1080, 2.0]   # 1080p, 1440p, 1600p (16:10), 2160p
ROI = (-60, 4, 60, 52)                    # capture.CAPTURE_POLICY["roi_1080"]


def background(rng, size):
    w, h = size
    base = rng.randint(10, 120)
    y = np.linspace(0, 1, h)[:, None]
    g = base + rng.uniform(-25, 35) * y + np.zeros((h, w))
    img = np.stack([g * rng.uniform(0.6, 1.4) for _ in range(3)], axis=2)
    for _ in range(rng.randint(0, 5)):                 # team-coloured HUD blobs / scene
        cx, cy, r = rng.randint(0, w), rng.randint(0, h), rng.randint(5, 30)
        col = rng.choice([(200, 120, 40), (60, 110, 210), (120, 40, 40), (90, 160, 140),
                          (170, 170, 170)])
        yy, xx = np.ogrid[:h, :w]
        m = (xx - cx) ** 2 + (yy - cy) ** 2 < r * r
        img[m] = img[m] * 0.4 + np.array(col) * 0.6
    img += np.random.default_rng(rng.randint(0, 2**31)).normal(0, rng.uniform(2, 10), img.shape)
    return Image.fromarray(np.clip(img, 0, 255).astype(np.uint8), "RGB")


def render(rng, text, font_name, s):
    """Game-like ROI crop at scale s = H/1080: blurred dark pill (#00000090),
    cream text (#FFEFD7 @90%) 14*s px, text top ~16*s px into the ROI."""
    w, h = round(120 * s), round(48 * s)
    img = background(rng, (w, h)).filter(ImageFilter.GaussianBlur(rng.uniform(0, 2)))
    pill = Image.new("L", (w, h), 0)
    ImageDraw.Draw(pill).rounded_rectangle(
        (w / 2 - 45 * s, 4 * s, w / 2 + 45 * s, 35 * s), radius=5 * s, fill=144)
    img = Image.composite(Image.new("RGB", (w, h), (0, 0, 0)), img, pill)
    font = ImageFont.truetype(font_name, round(14 * s))
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    l, t, r, b = d.textbbox((0, 0), "0", font=font)
    tw = d.textlength(text, font=font)
    x = w / 2 - tw / 2 + rng.uniform(-0.5, 0.5)
    y = 16 * s - t + rng.uniform(-1, 1) + (8 * s if rng.random() < 0.2 else 0)  # dead: +8px
    d.text((x, y), text, font=font, fill=(255, 239, 215, 230))
    img = Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")
    if rng.random() < 0.5:                             # JPEG like the Steam samples
        import io
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=rng.randint(80, 95))
        img = Image.open(io.BytesIO(buf.getvalue())).convert("RGB")
    return img


def rand_time(rng):
    return rng.randint(0, 75 * 60 + 59)


def bench_ocr(ocr, rng, n_per):
    print("\n== (a) Windows OCR after preprocessing (localize + OCR chain) ==")
    tot = ok = wrong = 0
    lat, fails = [], []
    for f in FONTS:
        for px in SCALES:
            good = 0
            for _ in range(n_per):
                s = rand_time(rng)
                img = render(rng, fmt_clock(s), f, px)
                t0 = time.perf_counter()
                got, texts = ocr_read(ocr, img)
                lat.append((time.perf_counter() - t0) * 1000)
                good += got == s
                wrong += got is not None and got != s
                if got != s and len(fails) < 400:
                    fails.append((f, px, fmt_clock(s), texts))
            tot += n_per
            ok += good
            print(f"  {Path(f).name:20s} s={px:.2f}  {good:3d}/{n_per}")
    print(f"  WINOCR exact: {ok}/{tot} = {100 * ok / tot:.2f}%  wrong {wrong} "
          f"({100 * wrong / tot:.2f}%)  none {tot - ok - wrong}   latency ms "
          f"median {statistics.median(lat):.1f}  p95 {sorted(lat)[int(.95 * len(lat))]:.1f}")
    by = {}
    for f, px, want, got in fails:
        by.setdefault(px, []).append(f"{want}->{got!r}")
    for px in sorted(by):
        print(f"   fails@s={px:.2f} ({len(by[px])}): {', '.join(by[px][:6])}")
    return ok / tot


def bench_templates(ocr, rng, n_test):
    print("\n== (b) digit templates after self-calibration ==")
    tot_acc = tot_wrong = tot = 0
    lat, cal_secs = [], []
    for f in FONTS:
        for px in SCALES:
            tpl = DigitTemplates(path=None)
            s0 = rand_time(rng) % 3000
            key = "{}x{}".format(*render(rng, "0:00", f, px).size)
            k = 0
            while not tpl.ready(key) and k < 240:       # 2 Hz -> 2 frames per second
                tpl.learn(render(rng, fmt_clock(s0 + k // 2), f, px), s0 + k // 2)
                tpl.commit()                            # calibration labels are true
                k += 1
            cal_secs.append(k / 2)
            acc = wrong = 0
            for _ in range(n_test):
                s = rand_time(rng)
                img = render(rng, fmt_clock(s), f, px)
                t0 = time.perf_counter()
                got, conf = tpl.classify(img)
                lat.append((time.perf_counter() - t0) * 1000)
                if got is not None:
                    acc += 1
                    wrong += got != s
            tot += n_test
            tot_acc += acc
            tot_wrong += wrong
            ready = "ready" if tpl.ready(key) else "NOT READY"
            print(f"  {Path(f).name:20s} s={px:.2f}  calib {k / 2:5.1f}s {ready:9s} "
                  f"accepted {acc:3d}/{n_test} wrong {wrong}")
    good = tot_acc - tot_wrong
    print(f"  TEMPLATES exact on accepted: {good}/{tot_acc} = {100 * good / max(tot_acc, 1):.2f}%"
          f"   coverage {100 * tot_acc / tot:.1f}%   overall exact {100 * good / tot:.2f}%")
    print(f"  latency ms median {statistics.median(lat):.2f}  p95 "
          f"{sorted(lat)[int(.95 * len(lat))]:.2f};  calib time median "
          f"{statistics.median(cal_secs):.0f}s (simulated 2 Hz)")


def bench_pipeline(ocr, rng, n_frames):
    """Live-like: consecutive seconds at 2 Hz. Templates first, OCR fallback;
    an OCR read equal to the truth (what the fusion lock confirms) is learned."""
    print("\n== (c) pipeline: templates + OCR fallback, learning online ==")
    tot = ok = wrong = tpl_used = 0
    for f in FONTS:
        for px in SCALES:
            tpl, s0 = DigitTemplates(path=None), rand_time(rng) % 3000
            c_ok = c_tpl = 0
            for k in range(n_frames):
                s = s0 + k // 2
                img = render(rng, fmt_clock(s), f, px)
                got, _ = tpl.classify(img)
                if got is not None:
                    c_tpl += 1
                else:
                    got, _ = ocr_read(ocr, img)
                    if got == s:
                        tpl.learn(img, s)
                if (s0 + k // 2) % 60 == 0 and k % 2 == 1:   # minute rollover = checkpoint
                    tpl.commit()
                c_ok += got == s
                wrong += got is not None and got != s
            tot += n_frames
            ok += c_ok
            tpl_used += c_tpl
            print(f"  {Path(f).name:20s} s={px:.2f}  exact {c_ok}/{n_frames}  "
                  f"template-served {c_tpl}")
    print(f"  PIPELINE exact {100 * ok / tot:.2f}%  wrong {wrong}  "
          f"template-served {100 * tpl_used / tot:.1f}%")


def bench_samples(ocr):
    d = ROOT / "data" / "ocr_samples"
    files = sorted(p for p in d.glob("*") if p.suffix.lower() in (".png", ".jpg", ".bmp")) \
        if d.exists() else []
    if not files:
        print("\n(no real samples in data/ocr_samples)")
        return
    print(f"\n== real samples ({len(files)}) ==")
    truth = {}
    md = d / "SAMPLES.md"
    if md.exists():   # | sample_1.jpg | url | res | `40:43` | ...
        for name, t in re.findall(r"\| (\S+\.(?:jpg|png)) \|[^|]*\|[^|]*\| `(\d+:\d\d)`",
                                  md.read_text(encoding="utf-8")):
            truth[name] = parse_clock_text(t)
    for p in files:
        img = Image.open(p).convert("RGB")
        m = re.search(r"(\d{1,2})[-_](\d{2})(?!\d)", p.stem)
        want = truth.get(p.name, int(m.group(1)) * 60 + int(m.group(2)) if m else None)
        crops = {"as-is": img}
        if img.width >= 640:          # full screenshot: use the default ROI
            crops = {"roi": img.crop(capture.resolve_region(None, size=img.size))}
        for name, c in crops.items():
            got, texts = ocr_read(ocr, c)
            mark = "" if want is None else ("OK" if got == want else "MISS")
            print(f"  {p.name:14s} {name:4s} {c.size} ocr={texts!r} "
                  f"-> {got} want={want} {mark}")


def calibrate(ocr, region):
    out = Path(os.environ.get("LOCALAPPDATA", ".")) / "deadlock-timers" / "calib"
    out.mkdir(parents=True, exist_ok=True)
    full = capture.grab_full()                 # whole virtual desktop
    box = capture.resolve_region(region) if region is None else capture.resolve_region(region, size=full.size)
    crop = capture.grab(box)
    print(f"desktop {capture.virtual_screen()}  ROI on screen: {capture.onscreen(box)}  "
          f"street-brawl hint: {capture.unsupported_hint(crop)}")
    pre = capture.preprocess(crop, mode="gray")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    full.save(out / f"{stamp}_full.png")
    crop.save(out / f"{stamp}_crop.png")
    pre.save(out / f"{stamp}_pre.png")
    got, texts = ocr_read(ocr, crop)
    print(f"screen {full.size}  game window {capture.game_rect()}  region px {box}")
    print(f"saved {out}\\{stamp}_{{full,crop,pre}}.png")
    print(f"clock located in crop: {capture.locate(crop)}")
    print(f"OCR texts: {texts!r}  -> {got} s = {fmt_clock(got) if got is not None else None}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=25, help="samples per font x size")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--quick", action="store_true", help="3 fonts x 3 sizes")
    ap.add_argument("--calibrate", action="store_true")
    ap.add_argument("--region", help="l,t,r,b as fractions (0.46,0,0.54,0.055) or pixels")
    ap.add_argument("--only", choices=["ocr", "tpl", "pipe", "samples"])
    a = ap.parse_args()
    region = None
    if a.region:
        vals = [float(v) for v in a.region.split(",")]
        region = tuple(vals) if all(v <= 1 for v in vals) else tuple(int(v) for v in vals)
    ocr = WinOcr()
    try:
        if a.calibrate:
            return calibrate(ocr, region)
        if not os.path.exists(GAME_FONT):
            print("(game font not found - synthetic set uses Windows fonts only)")
            FONTS.remove(GAME_FONT)
        if a.quick:
            del FONTS[2:]
            SCALES[:] = [1.0, 2.0]
        rng = random.Random(a.seed)
        if a.only in (None, "ocr"):
            bench_ocr(ocr, rng, a.n)
        if a.only in (None, "tpl"):
            bench_templates(ocr, rng, a.n)
        if a.only in (None, "pipe"):
            bench_pipeline(ocr, rng, 4 * a.n)
        if a.only in (None, "samples"):
            bench_samples(ocr)
    finally:
        ocr.close()


if __name__ == "__main__":
    main()
