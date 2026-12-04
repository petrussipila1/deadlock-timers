"""Deadlock's own minimap icons, read at RUNTIME from the user's install (never shipped).

The game draws each neutral camp on its minimap with its own icon by tier (triangle,
triangle + 1 bar, triangle + 2 bars) and the Sinner's Sacrifice vault as a square with a
ring. The camp-timer markers (minimap_layer.draw_camps) reuse exactly those icons so a
cooldown reads as "that camp", at the size and spot the game uses.

Source: pak01_dir.vpk -> panorama/images/minimap/neutral_*_psd.vtex_c (64x64 RGBA,
CSS hud_minimap: .map_button.neutral_weak / _medium / _large / _vault). Decoded once and
cached as PNG under %LOCALAPPDATA%\\deadlock-timers\\cache\\minimap_icons\\<version>-<vpk stamp>\\
(a game patch changes the stamp, so new art is picked up). Like the fonts, nothing is
copied into the repo. Unavailable (no install, format change) -> None + a failure row;
the caller draws its own fallback glyph. Never raises.

New icon = one registry entry in ICON_POLICY['files'].
"""
import os
import threading
from functools import lru_cache
from pathlib import Path

ICON_POLICY = {
    "version": "gi-1",
    "vpk_dir": "panorama/images/minimap/",
    # rule id -> the game's own minimap art for that thing (hud_minimap.vcss_c class in brackets)
    "files": {
        "small": "neutral_small_psd.vtex_c",           # .neutral_weak   (triangle)
        "medium": "neutral_medium_psd.vtex_c",         # .neutral_medium (triangle + 1 bar)
        "large": "neutral_large_psd.vtex_c",           # .neutral_large  (triangle + 2 bars)
        "sinner": "neutral_vault_psd.vtex_c",          # .neutral_vault  (Sinner's Sacrifice)
        "mid": "super_neutral_marker_psd.vtex_c",      # .mid_boss       (gold winged guardian)
        "urn": "soul_jar_marker_psd.vtex_c",           # .idol_spawn     (Soul Urn)
        "powerup": "gold_crate_marker_psd.vtex_c",     # .powerup_spawn  (bridge buff spawn)
        "rift": "minimap_icon_koth_png.vtex_c",        # .capture_point  (Unstable Rift)
        "boxes": "item_crate_spawn_psd.vtex_c",        # breakable crate spawn
        "heal": "health_pad_psd.vtex_c",               # the game's minimap health cross (healing orbs)
    },
    # tight crop (texture px) for small renders (card rows): one shared box for the Haunt family so
    # the tiers keep the game's relative sizes (same triangle; bars add height). Others: alpha bbox.
    "crop": {"small": (22, 14, 42, 50), "medium": (22, 14, 42, 50), "large": (22, 14, 42, 50),
             "sinner": (22, 14, 42, 50)},
    "sharpen": (0.8, 60),   # UnsharpMask (radius px, percent) after LANCZOS downscale
    "min_px": 16,        # sanity: a decoded icon smaller than this, or fully transparent, is rejected
}

_lock = threading.Lock()
_icons = {}              # rule -> PIL RGBA (only what loaded)
_state = {"loaded": False, "generation": 0}


def cache_dir(vpk_path, root=None, policy=ICON_POLICY):
    """Where decoded PNGs live for this install + build (outside the repo on Windows)."""
    from .detect.assets import cache_root
    try:
        st = Path(vpk_path).stat()
        stamp = f"{st.st_size:x}{int(st.st_mtime):x}"
    except (OSError, TypeError):
        stamp = "x"
    return Path(root or cache_root()) / "cache" / "minimap_icons" / f"{policy['version']}-{stamp}"


def _valid(im, policy):
    return im.width >= policy["min_px"] and im.height >= policy["min_px"] and im.getchannel("A").getextrema()[1] > 0


def load_icons(vpk_path=None, root=None, log=None, policy=ICON_POLICY):
    """-> {rule: PIL RGBA} for every icon available (cache first, else decode from the VPK).
    Missing ones are simply absent (+ one failure row each). Never raises."""
    out = {}
    try:
        from PIL import Image  # noqa: F401
        from .detect.assets import Vpk, game_vpk_path, vtex_to_rgba
        vpk_path = vpk_path or game_vpk_path()
        if not vpk_path:
            if log is not None:
                log.record("overlay", "game_icons_unavailable", reason="no install")
            return out
        d = cache_dir(vpk_path, root, policy)
        vpk = None
        for rule, fn in policy["files"].items():
            png = d / (fn.replace(".vtex_c", "") + ".png")
            try:
                if png.exists():
                    im = Image.open(png).convert("RGBA")
                    im.load()
                else:
                    if vpk is None:
                        vpk = Vpk(vpk_path, prefix=policy["vpk_dir"])
                    w, h, px = vtex_to_rgba(vpk.read(policy["vpk_dir"] + fn))
                    im = Image.frombytes("RGBA", (w, h), px)
                    if _valid(im, policy):
                        d.mkdir(parents=True, exist_ok=True)
                        tmp = png.with_suffix(".tmp")
                        im.save(tmp, "PNG")
                        os.replace(tmp, png)
                if not _valid(im, policy):
                    raise ValueError(f"bad icon {im.size}")
                out[rule] = im
            except Exception as e:    # missing entry / new texture format: that kind uses the fallback
                if log is not None:
                    log.record("overlay", "game_icon_failed", rule=rule, file=fn, error=repr(e)[:200])
    except Exception as e:
        if log is not None:
            log.record("overlay", "game_icons_unavailable", error=repr(e)[:200])
    return out


def prewarm(log=None, **kw):
    """Load once (call from a worker thread: the first run decodes from the VPK, ~1 s)."""
    icons = load_icons(log=log, **kw)
    with _lock:
        _icons.clear()
        _icons.update(icons)
        _state["loaded"] = True
        _state["generation"] += 1
    return icons


def fitted(rule, px, policy=ICON_POLICY):
    """The game's icon cropped to its glyph and LANCZOS-fit (aspect kept) into a px box, slightly
    sharpened; None when unavailable. Cached per icon-set generation."""
    return _fitted(rule, max(1, int(round(px))), _state["generation"], policy["version"])


def raw_box(rule, px):
    """The whole texture (the game's own button box, glyph centred) resized to px; None if unavailable."""
    return _raw_box(rule, max(1, int(round(px))), _state["generation"])


@lru_cache(maxsize=256)
def _fitted(rule, px, _gen, _ver, policy=ICON_POLICY):
    im = _icons.get(rule)
    if im is None:
        return None
    from PIL import Image, ImageFilter
    box = policy["crop"].get(rule) or im.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    if box:
        im = im.crop(box)
    k = px / max(im.width, im.height)
    w, h = max(1, round(im.width * k)), max(1, round(im.height * k))
    out = _premul_resize(im, (w, h))
    r, pc = policy["sharpen"]
    if pc:
        out = out.filter(ImageFilter.UnsharpMask(radius=r, percent=pc, threshold=0))
    return out


@lru_cache(maxsize=64)
def _raw_box(rule, px, _gen):
    im = _icons.get(rule)
    return None if im is None else _premul_resize(im, (px, px))


def _premul_resize(im, size):
    """LANCZOS on premultiplied colour: no dark/bright fringes from transparent texels."""
    from PIL import Image
    a = im.getchannel("A")
    rgb = Image.composite(im.convert("RGB"), Image.new("RGB", im.size, 0), a)
    rgb, a2 = rgb.resize(size, Image.LANCZOS), a.resize(size, Image.LANCZOS)
    import numpy as np
    c = np.asarray(rgb).astype(np.float32)
    al = np.asarray(a2).astype(np.float32)[..., None]
    c = np.where(al > 0, np.clip(c * 255.0 / np.maximum(al, 1), 0, 255), 0).astype(np.uint8)
    out = Image.fromarray(c, "RGB").convert("RGBA")
    out.putalpha(a2)
    return out


def start(log=None):
    """Begin loading in a daemon thread (once). Until it lands, callers draw their fallback glyphs;
    generation() changes when it does, so cached renders refresh."""
    with _lock:
        if _state.get("started") or _state["loaded"]:
            return
        _state["started"] = True
    threading.Thread(target=prewarm, kwargs={"log": log}, name="game-icons", daemon=True).start()


def png_bytes(rule, px=None):
    """PNG of the game's icon (control center /icons/<rule>.png): fitted to px, or the glyph crop at
    native resolution. Loads synchronously on first use (server thread). None when unavailable."""
    if not _state["loaded"]:
        prewarm()
    im = _icons.get(rule)
    if im is None:
        return None
    import io
    if px:
        im = fitted(rule, px)
    else:
        box = ICON_POLICY["crop"].get(rule) or im.getchannel("A").getbbox()
        im = im.crop(box) if box else im
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def get(rule):
    """The game's icon for a camp rule, or None (not loaded / unavailable -> draw the fallback)."""
    return _icons.get(rule)


def generation():
    """Changes whenever the icon set changes (render caches key on it)."""
    return _state["generation"]


def set_icons(icons):
    """Tests / previews: install an icon set directly (None or {} = fallback glyphs)."""
    with _lock:
        _icons.clear()
        _icons.update(icons or {})
        _state["loaded"] = True
        _state["generation"] += 1


# ------------------------------------------------------------------ item / hero art (shop list)
# The shop list on the card draws each item with its own SHOP art and each enemy with the game's own minimap
# hero icon. Both are already decoded + cached at runtime by the detector (detect.assets.load_item_index:
# the item's `shop_image`; load_hero_index: the hero's `<stem>_sm` top-bar portrait, from the install's VPK) -
# the detector publishes the paths here when it loads them; this module never fetches anything. New kind =
# one register_art() call from where its index is loaded. Unknown name / not loaded -> None (caller draws
# the name only).
_art = {}                 # kind -> {lower-case name: png path}


def register_art(kind, paths):
    """kind: 'item' | 'hero'; paths: {name: png path}. Replaces that kind's set (bumps the generation)."""
    with _lock:
        _art[kind] = {str(k).lower(): str(v) for k, v in (paths or {}).items() if v}
        _state["generation"] += 1


def register_indexes(item_index=None, hero_index=None):
    """Publish detect.assets indexes: items -> shop art, heroes -> the top-bar portrait (`_sm`, the head the
    game shows for every enemy up there; last variant = the current art when the VPK holds a recompiled
    one). The 50 px minimap head was tried first: at card size it is a dark speck. Never raises."""
    try:
        if item_index:
            register_art("item", {e["name"]: e.get("img") for e in item_index})
        if hero_index:
            register_art("hero", {e["name"]: (e.get("sm") or e.get("mm") or [None])[-1] for e in hero_index})
    except Exception:
        pass


def has_art(kind, name):
    return str(name).lower() in _art.get(kind, {})


def art(kind, name, px):
    """The game's art for an item / hero, fit into a px box (premultiplied LANCZOS + light sharpen,
    rounded corners for item cards); None when unavailable."""
    path = _art.get(kind, {}).get(str(name).lower())
    if not path:
        return None
    return _art_fitted(kind, path, max(1, int(round(px))), _state["generation"])


@lru_cache(maxsize=256)
def _art_fitted(kind, path, px, _gen, policy=ICON_POLICY):
    try:
        from PIL import Image, ImageDraw, ImageFilter
        im = Image.open(path).convert("RGBA")
        box = im.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
        if box and kind == "hero":
            im = im.crop(box)
        k = px / max(im.width, im.height)
        out = _premul_resize(im, (max(1, round(im.width * k)), max(1, round(im.height * k))))
        r, pc = policy["sharpen"]
        if pc:
            out = out.filter(ImageFilter.UnsharpMask(radius=r, percent=pc, threshold=0))
        if kind == "item":                      # the shop draws items as cards with rounded corners
            m = Image.new("L", out.size, 0)
            ImageDraw.Draw(m).rounded_rectangle([0, 0, out.width - 1, out.height - 1], radius=max(1, px // 6),
                                                fill=255)
            out.putalpha(Image.composite(out.getchannel("A"), Image.new("L", out.size, 0), m))
        return out
    except Exception:
        return None
