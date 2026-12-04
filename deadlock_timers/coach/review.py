"""MatchReview: 'What was lacking' first (ranked by estimated win-rate cost), then 'What went well',
then the soul goal curve, then the detailed metrics. Deterministic: same trace -> same review."""
from dataclasses import dataclass, field

from . import metrics as M
from . import souls as S
from .metrics import fmt_t

GROUP_FIX = {
    "lane": "Last-hit every trooper of your wave; roam only when the wave is shoved.",
    "orbs": "Secure your orbs and shoot theirs: orbs are 40% of lane souls (research).",
    "kills": "Take fights when your spike is up or an enemy is caught alone; avoid even trades in lane.",
    "camps": "Clear camps near your lane between waves after 6:00 (camp income passes boxes after 9 min).",
    "boxes": "Take the card's short box trips right after your wave dies.",
    "objectives": "Join Mid Boss / Guardian / Walker pushes with your team when it is up.",
    "urn": "Rotate to the Urn early when it is within 55 s; deliver it with the team.",
    "denies": "Deny enemy orbs when you can do it safely.",
    "item income": "",
    "deaths": "Die less: back off before you are low; each death costs souls and a wave or two.",
}
KEY_LABEL = {"objectives_team": "team objectives (Mid Boss, Guardians, Walkers)", "item_income": "item income",
             "objectives": "the Urn", "lane": "lane (troopers + orbs)"}
GROUP_KEY = {"lane": "lane", "orbs": "lane", "boxes": "boxes", "deaths": "deaths", "urn": "objectives",
             "camps": "camps", "kills": "kills", "objectives": "objectives_team", "denies": "denies",
             "item income": "item_income"}


@dataclass
class MatchReview:
    version: str
    match_time: float
    hero: str
    team: int
    match_id: int
    lacking: list
    keep_doing: list
    soul_goal: dict
    metrics: dict
    timeline: list
    data_quality: dict
    partial: bool
    notes: list = field(default_factory=list)
    top_n: int = 3

    @property
    def top3(self):
        return self.lacking[: self.top_n]

    def scores(self):
        return {k: m.get("score") for k, m in self.metrics.items()}

    def to_dict(self):
        return {"version": self.version, "match_time": self.match_time, "match_time_text": fmt_t(self.match_time),
                "hero": self.hero, "team": self.team, "match_id": self.match_id, "partial": self.partial,
                "lacking": self.lacking, "top3": self.top3, "keep_doing": self.keep_doing,
                "soul_goal": self.soul_goal, "scores": self.scores(),
                "metrics": {k: {kk: vv for kk, vv in m.items() if kk not in ("findings", "arrivals")}
                            for k, m in self.metrics.items()},
                "timeline": [{"t": t, "at": fmt_t(t), "text": x} for t, x in self.timeline],
                "data_quality": self.data_quality, "notes": self.notes}

    def to_text(self):
        L = [f"MATCH REVIEW - {self.hero or '?'} - {fmt_t(self.match_time)}" + (" (partial)" if self.partial else "")
             + (f" - match {self.match_id}" if self.match_id else "")]
        L.append("")
        L.append("WHAT WAS LACKING")
        if not self.lacking:
            L.append("  Nothing measurable stood out.")
        for i, f in enumerate(self.lacking, 1):
            pp = "?" if f["pp"] is None else f"~{f['pp']:.1f} pp"
            if i > self.top_n:                       # the rest: one line each
                L.append(f"  {i}. {f['title']}  [{pp}, {f['basis']}]")
                continue
            L.append(f"  {i}. {f['title']}  [{pp} win rate, {f['basis']}]")
            for e in f["evidence"]:
                L.append(f"       - {e}")
            if f["fix"]:
                L.append(f"     Next game: {f['fix']}")
        L.append("")
        L.append("WHAT WENT WELL (keep doing)")
        if not self.keep_doing:
            L.append("  -")
        for f in self.keep_doing:
            L.append(f"  + {f['title']}" + (f" ({'; '.join(f['evidence'][:2])})" if f["evidence"] else ""))
        L.append("")
        sg = self.soul_goal
        L.append("SOUL GOAL (net worth = items + unspent souls)")
        if sg.get("target_source"):
            L.append(f"  target: {sg['target_source']}; good = {sg.get('good_label')}")
        for line in sg.get("explain") or []:
            L.append(f"  {line}")
        rows = [r for r in sg.get("table") or [] if r["minute"] in sg.get("report_minutes", [])]
        if rows:
            L.append("  min   actual    avg   good   vs avg  status")
            for r in rows:
                a = "  ?   " if r["actual"] is None else f"{r['actual']:6,}"
                L.append(f"  {r['minute']:>3}  {a}  {r['avg'] if r['avg'] is not None else '?':>6}  "
                         f"{r['good'] if r['good'] is not None else '?':>5}  "
                         f"{r.get('vs_avg', '?') if r.get('vs_avg') is None else format(r['vs_avg'], '+,'):>7}  "
                         f"{r.get('status') or ('unknown: ' + ','.join(r['missing']) if r['missing'] else 'no target')}")
        L.append("")
        L.append("METRICS")
        for k, m in self.metrics.items():
            sc = "-" if m.get("score") is None else f"{m['score']:3d}"
            L.append(f"  {sc}  {m['name']}: {m['summary']}")
        if self.timeline:
            L.append("")
            L.append("TIMELINE")
            for t, x in self.timeline:
                L.append(f"  {fmt_t(t):>6}  {x}")
        dq = self.data_quality
        L.append("")
        L.append(f"Data: position {dq['pos_frac']:.0%}, souls {dq['souls_frac']:.0%}, items {dq['items_frac']:.0%} "
                 f"of samples; {dq['samples']} samples.")
        for n in self.notes:
            L.append(f"Note: {n}")
        return "\n".join(L)


def _merge_exact(findings, exact_row, rec):
    """Exact per-source gaps from the match record: overwrite inferred souls for the same key and add
    source items (deaths, kills, camps...) in BOTH directions."""
    if not exact_row or not exact_row.get("sources"):
        return findings
    mn = rec.pol["souls"]["min_reason_souls"]
    t = exact_row["t"]
    by_key = {}
    for g, d in exact_row["sources"].items():
        by_key.setdefault(GROUP_KEY.get(g, g), []).append((g, d))
    out = [f for f in findings]
    for key, parts in sorted(by_key.items()):
        d = sum(x for _, x in parts)
        detail = ", ".join(f"{g} {x:+,}" for g, x in parts)
        ev = f"match record at {fmt_t(t)}: {detail} vs your hero's average"
        lack = [f for f in out if f["key"] == key and f["kind"] == "lacking"]
        keep = [f for f in out if f["key"] == key and f["kind"] == "keep"]
        label = KEY_LABEL.get(key, key)
        if d <= -mn:
            if lack:
                for f in lack:
                    f["evidence"].insert(0, ev)
                    pp = round(M.souls_pp(rec, -d), 2)
                    if key in ("lane", "boxes", "deaths"):       # the exact number for the same source
                        f["souls"] = d
                    if f["pp"] is None or (f["basis"] != "research" and pp > f["pp"]):
                        f["pp"], f["basis"] = pp, "data + heuristic rate"
            else:
                g0 = min(parts, key=lambda p: p[1])[0]
                if key == "deaths":
                    title = f"Lost {-d:,} more souls to deaths than your hero's average by {fmt_t(t)}"
                else:
                    extra = f" (≈{-d / rec.pol['lane']['wave_souls']:.1f} waves)" if key == "lane" else ""
                    title = f"{-d:,} fewer souls from {label}{extra} than your hero's average by {fmt_t(t)}"
                out.append(M.finding("souls", key, "lacking", title, [ev], GROUP_FIX.get(g0, ""), d,
                                     M.souls_pp(rec, -d), "data + heuristic rate"))
            out = [f for f in out if not (f["key"] == key and f["kind"] == "keep")]
        elif d >= mn:
            for f in keep + lack:
                f["evidence"].insert(0, ev)
            if not keep and not lack:
                out.append(M.finding("souls", key, "keep", f"{d:+,} souls from {label} vs your hero's average by "
                                     f"{fmt_t(t)}", [ev], souls=d, basis="data"))
    return out


def build_review(rec, now=None, final=False):
    pol = rec.pol
    now = rec.now if now is None else now
    if now is None:
        now = 0.0
    target = rec.target
    obj = M.objectives(rec, now)
    lane_m = M.lane(rec, now, obj.get("arrivals", ()))
    eco = M.economy(rec, now)
    spk = M.spike(rec, now)
    bld = M.build(rec, now)
    bench = (lambda t: target.source_avg(t, "boxes")) if target is not None and \
        target.source_avg(600, "boxes") is not None else None
    box = M.boxes(rec, now, bench)
    mets = {m["key"]: m for m in (obj, lane_m, eco, spk, bld, box)}
    findings = [f for m in mets.values() for f in m["findings"]]

    # ---- soul goal ----
    table = S.goal_table(rec, now, target, pol)
    exact = S.decompose_exact(rec.record, target, pol) if rec.record else []
    explain = [x for x in (S.explain(r, pol) for r in exact) if x]
    wr_t = pol["souls"]["wr_minute"] * 60
    exact_row = next((r for r in reversed(exact) if r["t"] <= max(wr_t, 0) and r.get("sources")), None) or \
        (exact[0] if exact and exact[0].get("sources") else None)
    live = None
    if not exact:
        live = S.decompose_live(rec, now, target, lane_m, box, pol)
        if live:
            explain.append(f"{live['gap']:+,} vs average at {fmt_t(live['t'])} (live estimate): " + ", ".join(
                f"{v:+,} {k}" for k, v in sorted(live["sources"].items(), key=lambda kv: kv[1])))
    findings = _merge_exact(findings, exact_row, rec)
    if live and target is not None:
        un = live["sources"].get("unexplained (needs match record)", 0)
        if un <= -pol["souls"]["min_reason_souls"] * 3:
            findings.append(M.finding("souls", "networth", "lacking", f"Net worth {-live['gap']:,} below your hero's "
                                      f"average at {fmt_t(live['t'])}",
                                      [f"{-un:,} of it is not explained by what the overlay can see (kills, deaths, "
                                       "camps); turn on the match record for the exact breakdown"],
                                      "Check the match record breakdown; most hidden losses are deaths and "
                                      "missed orbs.", un, M.souls_pp(rec, -un), "heuristic"))
    good_label = (f"{pol['souls']['good_pct']}th percentile" +
                  (" (mean + 0.52 sd, normal approx.)" if target is not None and target.kind == "api_mean" else ""))
    soul_goal = {"target_source": target.source if target else None, "target_kind": target.kind if target else None,
                 "good_label": good_label, "report_minutes": pol["souls"]["report_minutes"], "table": table,
                 "exact": exact, "live": live, "explain": explain,
                 "note": "net worth = held item costs + unspent souls; ability points are not bought with souls; "
                         "sold items make it a lower bound"}

    lacking = [f for f in findings if f["kind"] == "lacking"]
    keep = [f for f in findings if f["kind"] == "keep"]
    lacking.sort(key=lambda f: (-(f["pp"] or 0.0), f["souls"] if f["souls"] is not None else 0, f["key"]))
    keep.sort(key=lambda f: (f["basis"] != "research", -(f["souls"] or 0), f["key"]))
    keep = keep[: pol["review"]["keep_n"]]

    timeline = sorted((tl for m in mets.values() for tl in m["timeline"]), key=lambda x: (x[0], x[1]))[:20]
    n = len(rec.samples) or 1
    dq = {"samples": len(rec.samples),
          "pos_frac": sum(1 for s in rec.samples if s.pos is not None) / n,
          "souls_frac": sum(1 for s in rec.samples if s.souls is not None) / n,
          "items_frac": sum(1 for s in rec.samples if s.inv is not None) / n,
          "problems": dict(sorted(rec.problems.items())), "unknown_items": sorted(rec.unknown_items)}
    notes = []
    if target is None:
        notes.append("no target curve (offline or not fetched): soul goal shows actuals only")
    if not rec.record:
        notes.append("no match record: per-source reasons are inferred, not exact")
    if dq["pos_frac"] < 0.5:
        notes.append("position known for under half the match: lane/objective/box metrics are thin")
    partial = not final
    return MatchReview(pol["version"], now, rec.hero, rec.team, rec.match_id, lacking, keep, soul_goal, mets,
                       timeline, dq, partial, notes, pol["review"]["top_n"])
