"""Original, procedurally synthesised sound effects (no downloaded assets).

Three cues, one family (player feedback: cues needn't be distinct, they must be rare and polished):
  soon  - soft two-note mallet bell rising a fifth: "heads-up, something is coming"
  now   - brighter three-note bell arpeggio: "it's up / act now"
  click - tiny muted tick: "your key press registered"
FM bells with inharmonic partials, eased envelopes, gentle stereo width and a short
Schroeder reverb tail. Rendered once to WAV (cached, versioned) and played via winsound.
"""
import io
import math
import os
import wave
from pathlib import Path

import numpy as np

# Peak levels at 100% volume; the app default is 35% (player feedback: "not too loud" - game audio comes first).
SFX_POLICY = {"version": "sfx-2026-11-29b", "rate": 44100, "gain": {"soon": 0.36, "now": 0.42, "click": 0.14},
              "default_volume": 35}


def _bell(f, dur, rate, bright=1.0):
    t = np.arange(int(dur * rate)) / rate
    idx = (2.2 * bright) * np.exp(-t * 9.0)                       # FM index decays: bright attack, soft body
    mod = np.sin(2 * np.pi * f * 3.5 * t)
    car = np.sin(2 * np.pi * f * t + idx * mod)
    part = 0.28 * np.sin(2 * np.pi * f * 2.76 * t) * np.exp(-t * 7.0)       # inharmonic bell partial
    shimmer = 0.12 * np.sin(2 * np.pi * f * 5.4 * t) * np.exp(-t * 14.0)
    env = np.minimum(1.0, t / 0.004) * np.exp(-t * 4.2)
    return (car + part + shimmer) * env


def _reverb(x, rate, mix=0.22):
    out = np.zeros(len(x) + int(0.9 * rate))
    out[:len(x)] = x
    wet = np.zeros_like(out)
    for d_ms, g in ((29.7, 0.77), (37.1, 0.74), (41.1, 0.71), (43.7, 0.69)):      # parallel combs
        d = int(d_ms * rate / 1000)
        y = out.copy()
        for i in range(d, len(y), d):                                # vectorised per delay block
            y[i:i + d] += g * y[i - d:i][:len(y[i:i + d])]
        wet += y
    wet /= 4
    for d_ms, g in ((5.0, 0.7), (1.7, 0.7)):                        # allpass diffusion
        d = int(d_ms * rate / 1000)
        y = np.zeros_like(wet)
        y[:d] = -g * wet[:d]
        y[d:] = -g * wet[d:] + wet[:-d] + g * np.concatenate([np.zeros(d), wet[:-2 * d]])[:len(wet) - d]
        wet = y
    return (1 - mix) * out + mix * wet


def _stereo(x, rate, width=0.0006):
    d = int(width * rate)
    left, right = x, np.concatenate([np.zeros(d), x[:-d]]) if d else x
    return np.stack([left, right], axis=1)


def _seq(notes, rate, bright=1.0):
    """notes = [(freq, start_s, dur_s, amp)]"""
    total = max(s + d for _, s, d, _ in notes)
    buf = np.zeros(int((total + 0.05) * rate))
    for f, s, d, a in notes:
        b = _bell(f, d, rate, bright) * a
        i = int(s * rate)
        buf[i:i + len(b)] += b[:len(buf) - i]
    return buf


def render(kind, volume=100, pol=SFX_POLICY):
    rate = pol["rate"]
    if kind == "soon":
        x = _seq([(659.25, 0.0, 0.9, 0.9), (987.77, 0.11, 1.1, 0.75)], rate, bright=0.7)     # E5 -> B5
        x = _reverb(x, rate)
    elif kind == "now":
        x = _seq([(659.25, 0.0, 0.8, 0.8), (830.61, 0.075, 0.8, 0.75), (987.77, 0.15, 1.3, 0.9)], rate, bright=1.1)
        x = _reverb(x, rate, mix=0.26)
    elif kind == "click":
        t = np.arange(int(0.028 * rate)) / rate
        x = np.sin(2 * np.pi * 1900 * t) * np.exp(-t * 180) + 0.3 * np.sin(2 * np.pi * 3100 * t) * np.exp(-t * 260)
    else:
        raise ValueError(kind)
    x = x / (np.max(np.abs(x)) + 1e-9) * pol["gain"][kind] * max(0, min(100, volume)) / 100.0
    st = _stereo(x, rate) if kind != "click" else np.stack([x, x], axis=1)
    pcm = (np.clip(st, -1, 1) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def sfx_dir():
    base = Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" else Path.home() / ".cache"
    d = base / "deadlock-timers" / "sfx" / SFX_POLICY["version"]
    d.mkdir(parents=True, exist_ok=True)
    return d


def ensure(kind, volume=None):
    """Path to the cached WAV for a cue at a volume (0-100, rounded to 5; rendered on first use)."""
    v = SFX_POLICY["default_volume"] if volume is None else int(round(max(0, min(100, volume)) / 5.0) * 5)
    p = sfx_dir() / f"{kind}-{v}.wav"
    if not p.exists():
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(render(kind, v))
        tmp.replace(p)
    return p
