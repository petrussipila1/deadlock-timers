"""History: reviews saved as JSON, recent list, per-metric trends (last N vs previous N, 95% CI).

Location: %LOCALAPPDATA%\\deadlock-timers\\coach\\ on Windows, ~/.local/share/deadlock-timers/coach on
Linux. One file per match; nothing leaves the machine.
"""
import json
import math
import os
import time
from pathlib import Path

TREND_POLICY = {"window": 10, "min_n": 3, "z": 1.96, "min_diff": 5.0}


def default_dir():
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "deadlock-timers" / "coach"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "deadlock-timers" / "coach"


def _mean_ci(xs, z):
    n = len(xs)
    m = sum(xs) / n
    if n < 2:
        return m, None, 0.0
    var = sum((x - m) ** 2 for x in xs) / (n - 1)
    return m, z * math.sqrt(var / n), var


class History:
    def __init__(self, dir=None, pol=TREND_POLICY):
        self.dir = Path(dir) if dir else default_dir()
        self.pol = pol

    def save(self, review, when=None):
        """review: MatchReview or its dict. -> path. `when` (unix s) defaults to now."""
        d = review.to_dict() if hasattr(review, "to_dict") else dict(review)
        when = time.time() if when is None else when
        d["saved_at"] = when
        self.dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(when))
        name = f"{stamp}_{d.get('match_id') or 'nomatch'}_{str(d.get('hero') or 'hero').replace(' ', '')}.json"
        p = self.dir / name
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1, default=str))
        os.replace(tmp, p)
        return p

    def load_all(self):
        out = []
        if not self.dir.exists():
            return out
        for f in self.dir.glob("*.json"):
            try:
                out.append(json.loads(f.read_text()))
            except (OSError, ValueError):
                continue                      # a corrupt file is skipped, never fatal
        out.sort(key=lambda d: (d.get("saved_at") or 0, str(d.get("match_id"))))
        return out

    def recent(self, n=10):
        return list(reversed(self.load_all()))[:n]

    def trends(self, hero=None):
        """{metric: {last_mean, prev_mean, diff, ci95, n_last, n_prev, verdict}} - only partial=False
        reviews; optional hero filter. verdict: improving | declining | no clear change | not enough data."""
        w, z = self.pol["window"], self.pol["z"]
        rows = [d for d in self.load_all() if not d.get("partial") and (hero is None or d.get("hero") == hero)]
        keys = sorted({k for d in rows for k in (d.get("scores") or {})})
        out = {}
        for k in keys:
            vals = [d["scores"][k] for d in rows if (d.get("scores") or {}).get(k) is not None]
            if not vals:
                continue
            last, prev = vals[-w:], vals[-2 * w:-w]
            r = {"n_last": len(last), "n_prev": len(prev), "last_mean": None, "prev_mean": None,
                 "diff": None, "ci95": None, "verdict": "not enough data"}
            if len(last) >= self.pol["min_n"]:
                ml, _, vl = _mean_ci(last, z)
                r["last_mean"] = round(ml, 1)
                if len(prev) >= self.pol["min_n"]:
                    mp, _, vp = _mean_ci(prev, z)
                    diff = ml - mp
                    se = math.sqrt(vl / len(last) + vp / len(prev))
                    ci = (round(diff - z * se, 1), round(diff + z * se, 1))
                    r.update(prev_mean=round(mp, 1), diff=round(diff, 1), ci95=ci)
                    if ci[0] > 0 and diff >= self.pol["min_diff"]:
                        r["verdict"] = "improving"
                    elif ci[1] < 0 and diff <= -self.pol["min_diff"]:
                        r["verdict"] = "declining"
                    else:
                        r["verdict"] = "no clear change"
            out[k] = r
        return out

    def lacking_counts(self, n=10):
        """How often each 'lacking' key appeared in the top 3 of the last n matches (recurring weaknesses)."""
        c = {}
        for d in self.recent(n):
            for f in d.get("top3") or []:
                c[f["key"]] = c.get(f["key"], 0) + 1
        return dict(sorted(c.items(), key=lambda kv: (-kv[1], kv[0])))

    def summary(self, hero=None):
        names = {"objectives": "objective timing", "lane": "lane discipline", "economy": "spending souls",
                 "spike": "spike timing", "build": "following the build", "boxes": "box routes"}
        lines = []
        for k, r in self.trends(hero).items():
            nm = names.get(k, k)
            if r["verdict"] == "improving":
                lines.append(f"You are improving at {nm}: {r['prev_mean']:.0f} -> {r['last_mean']:.0f} "
                             f"(95% CI {r['ci95'][0]:+.0f} to {r['ci95'][1]:+.0f})")
            elif r["verdict"] == "declining":
                lines.append(f"{nm.capitalize()} slipped: {r['prev_mean']:.0f} -> {r['last_mean']:.0f} "
                             f"(95% CI {r['ci95'][0]:+.0f} to {r['ci95'][1]:+.0f})")
        rec = self.lacking_counts()
        if rec:
            k, n = next(iter(rec.items()))
            if n >= 3:
                lines.append(f"Recurring weakness: '{k}' was in your top 3 in {n} of the last "
                             f"{min(10, len(self.recent(10)))} matches")
        return lines or ["Not enough matches yet for trends (need 3+ in each window of 10)."]
