"""Soul goal: target net-worth curve vs your actual curve, and WHY (two-sided, by source).

Network happens only in the fetch_* functions, through intel.Api (disk cache), and only pre-match
(target curve) or post-match (match record, opt-in via COACH_POLICY['use_match_record']).

Net worth here = sum of held item costs + unspent souls. Ability points are not bought with souls
(research builds.md 2.4: they unlock at net-worth thresholds), so nothing is missing from the sum;
sold items make it a lower bound (half the price is refunded).
"""
import math

from .metrics import fmt_t
from .policy import COACH_POLICY


# ------------------------------------------------------------------------------------------------
class TargetCurve:
    """Per-hero benchmark: points [(t_s, avg, good, n, {group: avg souls})], interpolated per second.
    kind = 'api_mean' (mean + z sd from player-performance-curve) or 'sample_pct' (true percentiles
    from a sample of match records)."""

    def __init__(self, points, kind, source, pol=COACH_POLICY):
        self.points = sorted(points, key=lambda p: p[0])
        self.kind, self.source, self.pol = kind, source, pol

    def _lerp(self, t, idx):
        pts = self.points
        if not pts:
            return None
        if t <= pts[0][0]:
            if pts[0][0] <= 0:
                return pts[0][idx]
            s0 = self.pol["souls"]["start_nw"] if idx in (1, 2) else 0.0
            v0 = pts[0][idx]
            return s0 + (v0 - s0) * max(0.0, t) / pts[0][0]
        for a, b in zip(pts, pts[1:]):
            if a[0] <= t <= b[0]:
                f = (t - a[0]) / (b[0] - a[0]) if b[0] != a[0] else 0.0
                return a[idx] + (b[idx] - a[idx]) * f
        return None                                   # never extrapolate beyond the data

    def avg(self, t):
        return self._lerp(t, 1)

    def good(self, t):
        return self._lerp(t, 2)

    def n(self, t):
        best = min(self.points, key=lambda p: abs(p[0] - t), default=None)
        return best[3] if best else None

    def source_avg(self, t, group):
        pts = [(p[0], (p[4] or {}).get(group)) for p in self.points]
        pts = [p for p in pts if p[1] is not None]
        if not pts:
            return None
        if t <= pts[0][0]:
            return pts[0][1] * max(0.0, t) / pts[0][0] if pts[0][0] > 0 else pts[0][1]
        for a, b in zip(pts, pts[1:]):
            if a[0] <= t <= b[0]:
                return a[1] + (b[1] - a[1]) * ((t - a[0]) / (b[0] - a[0]) if b[0] != a[0] else 0.0)
        return None

    def to_dict(self):
        return {"kind": self.kind, "source": self.source,
                "points": [{"t": p[0], "avg": round(p[1]), "good": round(p[2]), "n": p[3]} for p in self.points]}

    @classmethod
    def from_perf_curve(cls, rows, pol=COACH_POLICY, source="api player-performance-curve"):
        """rows: /v1/analytics/player-performance-curve (resolution=0) response."""
        z, groups = pol["souls"]["good_z"], pol["souls"]["groups"]
        pts = []
        for r in rows or []:
            t, m, sd = r.get("game_time"), r.get("net_worth_avg"), r.get("net_worth_std")
            if t is None or m is None:
                continue
            src = {}
            for g, (fields, sign) in groups.items():
                vals = [r.get(f + "_avg") for f in fields]
                if any(v is not None for v in vals):
                    src[g] = sign * sum(v or 0.0 for v in vals)
            pts.append((float(t), float(m), float(m) + z * float(sd or 0.0), r.get("samples"), src))
        return cls(pts, "api_mean", source, pol) if pts else None

    @classmethod
    def from_match_sample(cls, matches, hero_id, pol=COACH_POLICY, minutes=None):
        """Fallback benchmark from match records (/v1/matches/metadata with player stats): true median
        and good_pct percentile of the hero's net worth per minute, plus mean souls per source."""
        minutes = minutes or [m for m in range(3, 41, 3)]
        groups = pol["souls"]["groups"]
        per_t = {m * 60: [] for m in minutes}
        per_src = {m * 60: {g: [] for g in groups} for m in minutes}
        for mt in matches or []:
            for p in players_of(mt):
                if p.get("hero_id") != hero_id:
                    continue
                stats = sorted(p.get("stats") or [], key=lambda s: s.get("time_stamp_s", 0))
                for t in per_t:
                    snap = _snap_at(stats, t)
                    if snap is None:
                        continue
                    nw = snap.get("net_worth")
                    if nw is not None:
                        per_t[t].append(float(nw))
                    for g, (fields, sign) in groups.items():
                        per_src[t][g].append(sign * sum(float(snap.get(f) or 0) for f in fields))
        pts = []
        for t, vals in sorted(per_t.items()):
            if len(vals) < 5:
                continue
            src = {g: sum(v) / len(v) for g, v in per_src[t].items() if v}
            pts.append((float(t), _pct(vals, 50), _pct(vals, pol["souls"]["good_pct"]), len(vals), src))
        return cls(pts, "sample_pct", f"{len(matches or [])} match records", pol) if pts else None


def _pct(vals, q):
    v = sorted(vals)
    if not v:
        return None
    x = (len(v) - 1) * q / 100.0
    lo, hi = math.floor(x), math.ceil(x)
    return v[lo] + (v[hi] - v[lo]) * (x - lo)


def _snap_at(stats, t, tol=45):
    """Stats snapshot at time t: linear interpolation between neighbours; None outside the data."""
    if not stats:
        return None
    prev = None
    for s in stats:
        ts = s.get("time_stamp_s")
        if ts is None:
            continue
        if ts >= t:
            if prev is None:
                return s if ts - t <= tol else None
            p_ts = prev["time_stamp_s"]
            f = (t - p_ts) / (ts - p_ts) if ts != p_ts else 0.0
            out = {}
            for kk, v in s.items():
                pv = prev.get(kk)
                out[kk] = pv + (v - pv) * f if isinstance(v, (int, float)) and isinstance(pv, (int, float)) else v
            return out
        prev = s
    return prev if prev is not None and t - prev["time_stamp_s"] <= tol else None


# ------------------------------------------------------------------------------------------------
def fetch_target_curve(api, hero_id, pol=COACH_POLICY):
    """PRE-MATCH ONLY. -> TargetCurve or None (offline / no data). Cached on disk by intel.Api."""
    ps = pol["souls"]
    rows = api.get(ps["api_path"], hero_ids=hero_id, resolution=0, min_unix_timestamp=ps["min_unix_timestamp"],
                   min_average_badge=ps["min_average_badge"])
    band = f"badge >= {ps['min_average_badge']}" if ps["min_average_badge"] else "all ranks"
    return TargetCurve.from_perf_curve(rows, pol, f"api player-performance-curve hero {hero_id}, current patch, "
                                                  f"{band}")


def fetch_benchmark_sample(api, hero_id, pol=COACH_POLICY):
    """Optional fallback/extra benchmark (true percentiles) from a modest sample of current-patch records."""
    rows = api.get(pol["match_record"]["sample_path"], hero_ids=hero_id, include_player_stats="true",
                   min_unix_timestamp=pol["souls"]["min_unix_timestamp"], limit=pol["souls"]["sample_n"],
                   min_average_badge=pol["souls"]["min_average_badge"])
    return TargetCurve.from_match_sample(rows if isinstance(rows, list) else [], hero_id, pol)


def fetch_match_record(api, match_id, pol=COACH_POLICY):
    """POST-MATCH ONLY and only when use_match_record is on: sends the match id (never an account id)."""
    if not pol.get("use_match_record") or match_id is None:
        return None
    return api.get(pol["match_record"]["api_path"].format(match_id=int(match_id)))


def find_match_by_prefix(api, prefix, hero_id, team=None, allies=(), enemies=(), observed_duration_s=None,
                         pol=COACH_POLICY):
    """POST-MATCH, opt-in. The HUD id was only partly readable: query the id RANGE behind the voted
    prefix (<= max_missing digits -> <= 1,000 ids), keep matches with your hero (on your team when known),
    score by detected ally/enemy heroes and duration. Sends the id range + your hero id, never an
    account id. -> (match_id | None, reason)."""
    mp = pol["matchid"]
    if not pol.get("use_match_record") or not prefix:
        return None, "match record off" if not pol.get("use_match_record") else "no prefix"
    missing = mp["digits"] - len(prefix)
    if missing < 0 or missing > mp["max_missing"]:
        return None, f"prefix {prefix} leaves {missing} digits unknown"
    lo = int(prefix) * 10 ** missing
    hi = lo + 10 ** missing - 1
    rows = api.get(pol["match_record"]["sample_path"], min_match_id=lo, max_match_id=hi, hero_ids=hero_id,
                   include_player_info="true", include_info="true", limit=10 ** missing)
    return pick_candidate(rows if isinstance(rows, list) else [], hero_id, team, allies, enemies,
                          observed_duration_s, pol)


def pick_candidate(matches, hero_id, team=None, allies=(), enemies=(), observed_duration_s=None, pol=COACH_POLICY):
    """Pure: choose the one match consistent with what the detector saw. -> (match_id | None, reason)."""
    tol = pol["match_record"]["duration_tol_s"]
    scored = []
    for m in matches:
        mi = m.get("match_info") if isinstance(m.get("match_info"), dict) else m
        p, _why = identify_player(m, hero_id, team, observed_duration_s, pol)
        if p is None:
            continue
        my_team = _team_of(p)
        heroes = {(q.get("hero_id"), _team_of(q)) for q in players_of(m)}
        hit = sum(1 for h in allies if (h, my_team) in heroes) + \
            sum(1 for h in enemies if my_team in (0, 1) and (h, 1 - my_team) in heroes)
        dur = mi.get("duration_s")
        dd = abs(dur - observed_duration_s) if dur is not None and observed_duration_s is not None else tol
        scored.append((-hit, dd, mi.get("match_id")))
    if not scored:
        return None, "no match in range has your hero/team/duration"
    scored.sort(key=lambda x: (x[0], x[1], x[2] or 0))
    need = min(3, len(allies) + len(enemies))
    if len(scored) > 1 and scored[0][:2] == scored[1][:2]:
        return None, f"{len(scored)} candidates tie"
    if -scored[0][0] < need:
        return None, f"best candidate matches only {-scored[0][0]} of the detected heroes"
    return scored[0][2], "ok"


def players_of(meta):
    if not isinstance(meta, dict):
        return []
    mi = meta.get("match_info") if isinstance(meta.get("match_info"), dict) else meta
    return [p for p in mi.get("players") or [] if isinstance(p, dict)]


def _team_of(p):
    t = p.get("team")
    if isinstance(t, int):
        return t
    if isinstance(t, str):
        if t.endswith("0"):
            return 0
        if t.endswith("1"):
            return 1
    return None


def identify_player(meta, hero_id, team=None, observed_duration_s=None, pol=COACH_POLICY):
    """Find YOU in a match record by hero (+ team when known), never by account id.
    -> (player dict | None, reason). Also validates the record against what we observed, so a misread
    match id fails here instead of reviewing a stranger's match."""
    ps = players_of(meta)
    if not ps:
        return None, "no players in record"
    mi = meta.get("match_info") if isinstance(meta.get("match_info"), dict) else meta
    dur = mi.get("duration_s")
    if observed_duration_s is not None and dur is not None:
        if abs(float(dur) - float(observed_duration_s)) > pol["match_record"]["duration_tol_s"]:
            return None, f"duration mismatch (record {fmt_t(dur)}, observed {fmt_t(observed_duration_s)})"
    cands = [p for p in ps if p.get("hero_id") == hero_id]
    if team in (0, 1):
        on_team = [p for p in cands if _team_of(p) == team]
        if cands and not on_team:
            return None, "hero found only on the other team"
        cands = on_team
    if len(cands) == 1:
        return cands[0], "ok"
    if not cands:
        return None, "hero not in record"
    return None, "ambiguous (hero on several slots; need team)"


# ------------------------------------------------------------------------------------------------
def actual_curve(rec, now, pol=COACH_POLICY):
    """Per minute: {'t', 'nw', 'souls', 'invested', 'missing'}; nw None where an input was unknown."""
    out = []
    tol = pol["samples"]["nearest_tol_s"]
    for m in range(1, int(now // 60) + 1):
        t = m * 60.0
        souls = rec.at(t, "souls", tol)
        inv = rec.at(t, "inv", tol)
        missing = [n for n, v in (("souls", souls), ("items", inv)) if v is None]
        invested = sum(inv.values()) if inv else None
        out.append({"t": t, "nw": None if missing else souls + invested, "souls": souls,
                    "invested": invested, "missing": missing})
    return out


def goal_table(rec, now, target, pol=COACH_POLICY):
    rows = []
    for r in actual_curve(rec, now, pol):
        t = r["t"]
        avg = target.avg(t) if target else None
        good = target.good(t) if target else None
        row = {"minute": int(t // 60), "actual": r["nw"], "avg": None if avg is None else round(avg),
               "good": None if good is None else round(good), "n": target.n(t) if target else None,
               "missing": r["missing"]}
        if r["nw"] is not None and avg is not None:
            row["vs_avg"] = round(r["nw"] - avg)
            row["vs_good"] = round(r["nw"] - good)
            row["status"] = "ahead" if r["nw"] >= good else ("on par" if r["nw"] >= avg else "behind")
        rows.append(row)
    return rows


def decompose_exact(player, target, pol=COACH_POLICY, minutes=None):
    """Two-sided per-source gap vs the benchmark at each report minute the record covers.
    -> [{'t', 'nw', 'avg', 'gap', 'sources': {group: diff}, 'actual': {group: souls}}]"""
    groups = pol["souls"]["groups"]
    stats = sorted(player.get("stats") or [], key=lambda s: s.get("time_stamp_s", 0))
    minutes = minutes or pol["souls"]["report_minutes"]
    out = []
    for m in minutes:
        t = m * 60
        snap = _snap_at(stats, t)
        if snap is None:
            continue
        act = {g: sign * sum(float(snap.get(f) or 0) for f in fields) for g, (fields, sign) in groups.items()}
        row = {"t": t, "nw": snap.get("net_worth"), "actual": {g: round(v) for g, v in act.items()}}
        if target is not None:
            avg = target.avg(t)
            row["avg"] = None if avg is None else round(avg)
            row["gap"] = None if avg is None or row["nw"] is None else round(row["nw"] - avg)
            diffs = {}
            for g in groups:
                b = target.source_avg(t, g)
                if b is not None:
                    diffs[g] = round(act[g] - b)
            row["sources"] = diffs
        out.append(row)
    return out


def explain(row, pol=COACH_POLICY):
    """'−1,450 at 15:00: −800 lane (≈4 waves), −400 deaths, −250 camps; +300 kills' (two-sided)."""
    if row.get("gap") is None or not row.get("sources"):
        return None
    mn = pol["souls"]["min_reason_souls"]
    wave = pol["lane"]["wave_souls"]
    parts_neg, parts_pos = [], []
    for g, d in sorted(row["sources"].items(), key=lambda kv: (kv[1], kv[0])):
        if abs(d) < mn:
            continue
        extra = f" (≈{abs(d) / wave:.1f} waves)" if g == "lane" and abs(d) >= wave else ""
        (parts_neg if d < 0 else parts_pos).append(f"{d:+,} {g}{extra}")
    parts_pos.reverse()
    head = f"{row['gap']:+,} vs average at {fmt_t(row['t'])}"
    body = "; ".join(x for x in (", ".join(parts_neg), ", ".join(parts_pos)) if x)
    return head + (": " + body if body else "")


def decompose_live(rec, now, target, lane_m, box_m, pol=COACH_POLICY):
    """Without the match record: what is inferable from the trace at the last known minute."""
    table = goal_table(rec, now, target, pol)
    last = next((r for r in reversed(table) if r.get("vs_avg") is not None), None)
    if last is None:
        return None
    t = last["minute"] * 60
    parts = {}
    lost = (lane_m.get("evidence") or {}).get("lost_souls_est")
    if lost:
        parts["lane (inferred absence)"] = -lost
    be = box_m.get("evidence") or {}
    if box_m.get("score") is not None and target is not None and target.source_avg(min(t, pol["laning"]["end_s"]),
                                                                                    "boxes") is not None:
        parts["boxes (inferred)"] = be.get("souls_inferred", 0) - round(
            target.source_avg(min(t, pol["laning"]["end_s"]), "boxes"))
    explained = sum(parts.values())
    parts["unexplained (needs match record)"] = last["vs_avg"] - explained
    return {"t": t, "gap": last["vs_avg"], "sources": parts, "exact": False}
