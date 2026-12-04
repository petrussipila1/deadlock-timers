"""Per-metric scoring over a Recorder trace. Pure functions: (recorder, now) -> metric dict.

A metric dict: {key, name, score (0-100 or None = not judged), summary, evidence {...}, findings [...],
timeline [(t, text)]}. A finding: {key, kind 'lacking'|'keep', title, evidence [str], souls, pp, basis,
fix, metric}. pp = estimated win-rate points; basis says where that number comes from.
"""
import math

from .recorder import CAMP_RULES

_CAMP_NAME = {"small": "Small Haunts", "medium": "Medium Haunts", "large": "Large Haunts",   # the game's words
              "sinner": "Sinner's Sacrifice"}


def fmt_t(s):
    if s is None:
        return "?"
    s = int(round(s))
    sign = "-" if s < 0 else ""
    s = abs(s)
    return f"{sign}{s // 60}:{s % 60:02d}"


def k(souls):
    return f"{souls:+,.0f}"


def finding(metric, key, kind, title, evidence, fix="", souls=None, pp=None, basis="heuristic"):
    return {"key": key, "kind": kind, "title": title, "evidence": list(evidence), "souls": souls,
            "pp": None if pp is None else round(pp, 2), "basis": basis, "fix": fix, "metric": metric}


def souls_pp(rec, souls):
    return max(0.0, souls) / 1000.0 * rec.pol["value"]["pp_per_1k_souls"]


def _arrival(rec, t0, t1, pts, r):
    """First sample in [t0, t1] within r of any point -> (t, known_frac)."""
    w = rec.window(t0, t1)
    known = sum(1 for s in w if s.pos is not None)
    span = max(1.0, t1 - t0)
    r2 = r * r
    for s in w:
        if s.pos is not None and any((s.pos[0] - p[0]) ** 2 + (s.pos[1] - p[1]) ** 2 <= r2 for p in pts):
            return s.t, min(1.0, known / span)
    return None, min(1.0, known / span)


# ------------------------------------------------------------------------------------------------
def objectives(rec, now):
    po, val = rec.pol["objectives"], rec.pol["value"]
    events, timeline, arrivals = [], [], []

    def judge(kind, label, S, pts, r, lead, reach, w, on_time, value, extra_arrival=None):
        if not pts:
            return
        p0 = rec.at(S - lead)
        if reach is not None:
            if p0 is None:
                events.append({"kind": kind, "label": label, "at": S, "status": "unknown"})
                return
            travel = min(rec.geo.walk_s(p0, p) for p in pts)
            if travel > reach:
                events.append({"kind": kind, "label": label, "at": S, "status": "far",
                               "travel_s": round(travel)})
                return
        else:
            travel = None
        t1 = min(S + w[1], now)
        arr, known = _arrival(rec, S + w[0], t1, pts, r)
        if extra_arrival is not None and (arr is None or extra_arrival < arr):
            arr = extra_arrival
        if arr is None and known < po["min_known_frac"]:
            events.append({"kind": kind, "label": label, "at": S, "status": "unknown"})
            return
        if arr is None:
            status, delay, loss = "missed", None, value * 0.5
        else:
            delay = arr - S
            status = "on_time" if delay <= on_time else "late"
            loss = 0.0 if status == "on_time" else value * 0.5 * min(1.0, (delay - on_time) / 60.0)
            arrivals.append((arr, kind))
        events.append({"kind": kind, "label": label, "at": S, "status": status, "arrived": arr,
                       "delay_s": None if delay is None else round(delay),
                       "travel_s": None if travel is None else round(travel), "loss_souls": round(loss)})
        if status != "on_time":
            timeline.append((S, f"{label} {fmt_t(S)}: " + ("not reached" if arr is None
                                                           else f"arrived {round(delay)} s after spawn")))

    for key, (S, label) in sorted(rec.spawns["urn"].items(), key=lambda kv: kv[1][0]):
        if S + po["urn_on_time_s"] > now:
            continue
        lane = "York" if "york" in label.lower() else "Greenwich" if "greenwich" in label.lower() else None
        judge("urn", label, S, rec.geo.urn_points.get(lane), po["urn_arrive_r"], po["urn_lead_s"],
              po["urn_far_s"], po["urn_window_s"], po["urn_on_time_s"], val["urn_souls"] * val["contest_p"] * 2)
    lane_end = rec.pol["laning"]["end_s"]
    for key, (S, label) in sorted(rec.spawns["powerup"].items(), key=lambda kv: kv[1][0]):
        if S + po["bridge_on_time_s"] > now or S > lane_end:
            continue
        judge("bridge", label, S, rec.geo.powerups, po["bridge_arrive_r"], po["bridge_lead_s"],
              po["bridge_reach_s"], po["bridge_window_s"], po["bridge_on_time_s"], val["bridge_buff_souls"])
    for rid in CAMP_RULES:
        ms = sorted(rec.marks.get(rid) or [], key=lambda m: m[0])
        resp = rec.geo.camp_respawn(rid)
        for i, (mt, name, raw) in enumerate(ms):
            camp = rec.geo.camps.get(raw)
            if camp is None or resp is None:
                continue
            R = mt + resp
            if R + po["camp_on_time_s"] > now:
                continue
            remark = next((m[0] for m in ms[i + 1:] if m[2] == raw and R <= m[0] <= R + po["camp_window_s"][1]),
                          None)
            judge("camp", f"{_CAMP_NAME.get(rid, rid.capitalize())} {name or raw}", R, [(camp["x"], camp["y"])],
                  po["camp_arrive_r"], 0, None, po["camp_window_s"], po["camp_on_time_s"],
                  rec.geo.camp_value(rid, R / 60.0) * 2, extra_arrival=remark)

    # A miss while you were at ANOTHER objective in the same window is a choice, not a miss
    # (e.g. the 10:00 bridge buff vs the 10:00 Urn).
    for e in events:
        if e["status"] == "missed" and any(kd != e["kind"] and e["at"] - 60 <= t <= e["at"] + 90
                                           for t, kd in arrivals):
            e["status"], e["loss_souls"] = "chose_other", 0
            timeline[:] = [x for x in timeline if not (x[0] == e["at"] and x[1].startswith(e["label"]))]
    judged = [e for e in events if e["status"] in ("on_time", "late", "missed")]
    on = sum(1 for e in judged if e["status"] == "on_time")
    score = None if not judged else round(100.0 * on / len(judged))
    loss = sum(e.get("loss_souls", 0) for e in judged)
    by = {}
    for kind in ("urn", "bridge", "camp"):
        j = [e for e in judged if e["kind"] == kind]
        d = [e["delay_s"] for e in j if e["delay_s"] is not None and e["status"] == "late"]
        by[kind] = {"judged": len(j), "on_time": sum(1 for e in j if e["status"] == "on_time"),
                    "late": len(d), "missed": sum(1 for e in j if e["status"] == "missed"),
                    "avg_late_s": round(sum(d) / len(d)) if d else None,
                    "skipped_far": sum(1 for e in events if e["kind"] == kind and e["status"] == "far"),
                    "unknown": sum(1 for e in events if e["kind"] == kind and e["status"] == "unknown")}
    out = {"key": "objectives", "name": "Objective punctuality", "score": score,
           "summary": f"{on}/{len(judged)} on time" if judged else "nothing to judge",
           "evidence": {"by_kind": by, "events": events, "loss_souls_est": round(loss)},
           "findings": [], "timeline": timeline, "arrivals": arrivals}
    if judged and on < len(judged) and loss >= 50:
        worst = max(("urn", "bridge", "camp"), key=lambda kd: sum(e.get("loss_souls", 0) for e in judged
                                                                     if e["kind"] == kd))
        fixes = {"urn": "Leave lane (travel time + 20 s) before the Urn spawns; the overlay's 30 s cue is your "
                        "last call, not the first.",
                 "bridge": "Shove the wave before the 5:00 grid and walk to the bridge buff on the way back.",
                 "camp": "Be at the camps you marked when the respawn cue fires; clear them between waves."}
        ev = [f"{kd}: {b['on_time']}/{b['judged']} on time"
              + (f", late avg {b['avg_late_s']} s" if b["avg_late_s"] else "")
              + (f", {b['missed']} missed" if b["missed"] else "")
              for kd, b in by.items() if b["judged"]]
        ev += [f"{e['label']} @ {fmt_t(e['at'])}: {e['status']}"
               + (f" (+{e['delay_s']} s)" if e.get("delay_s") is not None and e["status"] == "late" else "")
               for e in judged if e["status"] != "on_time"][:4]
        out["findings"].append(finding("objectives", "objectives", "lacking",
                                       f"Late to or absent from {len(judged) - on} of {len(judged)} reachable "
                                       f"objectives", ev, fixes[worst], -loss, souls_pp(rec, loss), "heuristic"))
    elif judged and len(judged) >= 2 and on == len(judged):
        out["findings"].append(finding("objectives", "objectives", "keep", f"On time at all {on} reachable "
                                       "objectives", [f"{kd}: {b['on_time']}/{b['judged']}" for kd, b in by.items()
                                                      if b["judged"]]))
    return out


# ------------------------------------------------------------------------------------------------
def _runs(rec, t0, t1):
    """Intervals [t, t_next) with the state of the earlier sample; long gaps are 'unknown'."""
    gap = rec.pol["samples"]["max_gap_s"]
    w = rec.window(t0, t1)
    out = []
    for a, b in zip(w, w[1:] + [None]):
        end = b.t if b is not None else min(t1, a.t + 1.0)
        dt = end - a.t
        if dt <= 0:
            continue
        out.append((a.t, end, a.state if dt <= gap else None, a))
    return out


def lane(rec, now, arrivals=()):
    pl, pg = rec.pol["lane"], rec.pol["geometry"]
    t0, t1 = rec.pol["laning"]["start_s"], min(rec.pol["laning"]["end_s"], now)
    if t1 <= t0:
        return {"key": "lane", "name": "Lane discipline", "score": None, "summary": "laning not reached",
                "evidence": {}, "findings": [], "timeline": []}
    tot = {"lane": 0.0, "away": 0.0, "base": 0.0, None: 0.0}
    absences, cur = [], None
    prev_pos = None
    teleports = []
    for a, b, st, s in _runs(rec, t0, t1):
        tot[st] += b - a
        if s.pos is not None and prev_pos is not None and s.t - prev_pos[0] <= 2.0:
            if math.hypot(s.pos[0] - prev_pos[1][0], s.pos[1] - prev_pos[1][1]) > pg["teleport_u"]:
                teleports.append(s.t)
        if s.pos is not None:
            prev_pos = (s.t, s.pos)
        if st in ("away", "base"):
            if cur is None:
                cur = {"start": a, "end": b, "base": st == "base"}
            else:
                cur["end"], cur["base"] = b, cur["base"] or st == "base"
        elif st == "lane":
            if cur is not None:
                absences.append(cur)
                cur = None
        # unknown: keep an open absence open (position lost briefly while away)
    if cur is not None:
        absences.append(cur)
    known = tot["lane"] + tot["away"] + tot["base"]
    waves = 0.0
    long_box, base_trips, obj_trips, plain = [], [], [], []
    for ab in absences:
        D = ab["end"] - ab["start"]
        ab["dur_s"] = round(D)
        ab["box"] = any(ab["start"] - 2 <= t <= ab["end"] + 2 for t, _, _ in rec.box_visits)
        ab["objective"] = any(ab["start"] - 2 <= t <= ab["end"] + 2 for t, _ in arrivals)
        ab["teleport"] = any(ab["start"] - 2 <= t <= ab["end"] + 2 for t in teleports)
        ab["missed_waves"] = round(max(0.0, D - pl["gap_s"]) / pl["wave_interval_s"], 2)
        if ab["objective"]:
            obj_trips.append(ab)
            continue
        waves += ab["missed_waves"]
        if ab["base"] or ab["teleport"]:
            base_trips.append(ab)
        elif ab["box"]:
            if D > pl["gap_s"]:
                long_box.append(ab)
        elif ab["missed_waves"] > 0:
            plain.append(ab)
    lost = waves * pl["wave_souls"] * pl["wave_loss_frac"]
    frac = tot["lane"] / known if known else None
    box_trips = [ab for ab in absences if ab["box"]]
    ev = {"known_s": round(known), "in_lane_s": round(tot["lane"]), "away_s": round(tot["away"]),
          "base_s": round(tot["base"]), "unknown_s": round(tot[None]),
          "in_lane_frac": None if frac is None else round(frac, 3),
          "missed_waves_est": round(waves, 2), "lost_souls_est": round(lost),
          "box_trips": len(box_trips), "box_trips_long": len(long_box),
          "avg_box_trip_s": round(sum(a["dur_s"] for a in box_trips) / len(box_trips)) if box_trips else None,
          "probable_deaths_or_recalls": len(base_trips), "objective_trips": len(obj_trips),
          "absences": [{k2: v for k2, v in ab.items()} for ab in absences]}
    tl = [(ab["start"], f"Left lane {fmt_t(ab['start'])}-{fmt_t(ab['end'])} ({ab['dur_s']} s"
           + (", box trip" if ab["box"] else "") + (", base: probable death/recall" if ab["base"] else "") + ")")
          for ab in absences if ab["missed_waves"] >= 1 and not ab["objective"]]
    score = None if frac is None else round(100 * min(1.0, frac / pl["good_in_lane_frac"]) - 10 * waves)
    out = {"key": "lane", "name": "Lane discipline", "score": None if score is None else max(0, min(100, score)),
           "summary": (f"{round(100 * frac)}% of laning in your lane, ≈{waves:.1f} waves missed"
                       if frac is not None else "position unknown"), "evidence": ev, "findings": [],
           "timeline": tl}
    if known and waves >= 1.0:
        e = [f"{round(100 * frac)}% of known laning time in lane ({fmt_t(known)} known of {fmt_t(t1 - t0)})",
             f"≈{waves:.1f} waves missed beyond the {pl['gap_s']} s free gap ≈ {lost:.0f} souls (inferred, "
             f"wave ≈ {pl['wave_souls']} souls)"]
        worst = sorted([ab for ab in absences if not ab["objective"]], key=lambda a: -a["dur_s"])[:3]
        e += [f"away {fmt_t(a['start'])}-{fmt_t(a['end'])} ({a['dur_s']} s"
              + (", box trip" if a["box"] else "") + (", base" if a["base"] else "") + ")" for a in worst]
        if long_box and len(long_box) >= max(1, len(base_trips)):
            fix = ("Keep box trips under ~20 s, right after your wave dies; be back before the next wave "
                   "(they come every 30 s).")
        elif base_trips:
            fix = ("Fewer trips to base in lane: trade only when your partner is near and leave a fight at "
                   "half HP; every base trip costs about one wave.")
        else:
            fix = "Stay on your wave during laning; roam only when the wave is shoved and come back within 25 s."
        out["findings"].append(finding("lane", "lane", "lacking", f"Away from your lane ≈{waves:.1f} waves' worth "
                                       "during laning", e, fix, -lost, souls_pp(rec, lost), "heuristic"))
    if base_trips:
        out["findings"].append(finding("lane", "deaths", "lacking",
                                       f"{len(base_trips)} probable deaths or recalls during laning (inferred)",
                                       [f"base {fmt_t(a['start'])}-{fmt_t(a['end'])}" for a in base_trips[:4]],
                                       "Respect the enemy's kill windows; back off before you are low, not after.",
                                       None, None, "heuristic"))
    if frac is not None and frac >= pl["good_in_lane_frac"] and waves < 1.0 and known >= 120:
        out["findings"].append(finding("lane", "lane", "keep", f"Disciplined laning: {round(100 * frac)}% "
                                       "in lane", [f"≈{waves:.1f} waves missed"]))
    return out


# ------------------------------------------------------------------------------------------------
def main_category(rec):
    for _, snap in reversed(rec.plans):
        if snap.get("primary"):
            return snap["primary"], "plan"
    inv = next((s.inv for s in reversed(rec.samples) if s.inv), None)
    if inv and max(inv.values()) > 0:
        return max(sorted(inv), key=lambda c: inv[c]), "most invested"
    return None, None


def economy(rec, now):
    pe, sp = rec.pol["economy"], rec.pol["spike"]
    buys = [e["t"] for e in rec.item_events if e["kind"] == "buy"]
    runs, cur = [], None
    prev = None
    for s in rec.samples:
        if s.souls is None:
            continue
        snap = rec.plan_at(s.t + 1e-6)
        thr = (snap["cheapest_now"] if snap and snap.get("buy_now") and snap.get("cheapest_now")
               else pe["float_souls_no_plan"])
        shopped = (prev is not None and prev.souls - s.souls >= pe["purchase_drop"]) or \
            any(prev is not None and prev.t < b <= s.t for b in buys)
        if cur is not None and (shopped or s.souls < thr or s.t - cur["last"] > rec.pol["samples"]["max_gap_s"]):
            runs.append(cur)
            cur = None
        if s.souls >= thr and cur is None:
            cur = {"start": s.t, "last": s.t, "peak": s.souls, "thr": thr}
        elif cur is not None:
            cur["last"], cur["peak"] = s.t, max(cur["peak"], s.souls)
        prev = s
    if cur is not None:
        runs.append(cur)
    float_s = sum(max(0.0, r["last"] - r["start"] - pe["float_grace_s"]) for r in runs)
    longest = max(runs, key=lambda r: r["last"] - r["start"], default=None)

    cat, cat_src = main_category(rec)
    reached = {}
    if cat:
        for thr in pe["thresholds"]:
            reached[thr] = next((s.t for s in rec.samples if s.inv and s.inv.get(cat, 0) >= thr), None)
    tgt4800 = sp["target_min"].get(cat, None) if cat else None
    targets = {}
    if tgt4800:
        targets = {4800: tgt4800 * 60, 3200: tgt4800 * 60 - pe["gap_3200_to_4800_s"]}

    inv12 = None
    status12 = "pending" if now < pe["invest_check_s"] else "unknown"
    if now >= pe["invest_check_s"]:
        inv12 = rec.at(pe["invest_check_s"], "inv", tol=30)
        if inv12 is not None:
            status12 = "pass" if max(inv12.values()) >= pe["invest_check_souls"] else "fail"
    ev = {"float_s_over_grace": round(float_s),
          "float_runs": [{"start": fmt_t(r["start"]), "end": fmt_t(r["last"]), "peak": r["peak"],
                          "threshold": r["thr"]} for r in runs if r["last"] - r["start"] > pe["float_grace_s"]],
          "main_category": cat, "main_category_source": cat_src,
          "reached": {str(t): fmt_t(v) if v is not None else None for t, v in reached.items()},
          "targets": {str(t): fmt_t(v) for t, v in targets.items()},
          "invested_at_12": inv12, "invest_12_status": status12,
          "souls_known_frac": round(sum(1 for s in rec.samples if s.souls is not None) / len(rec.samples), 3)
          if rec.samples else 0.0}
    parts = []
    parts.append(max(0.0, 100 - 10 * float_s / 60))
    if status12 in ("pass", "fail"):
        parts.append(100.0 if status12 == "pass" else 0.0)
    known_any = any(s.souls is not None for s in rec.samples) or status12 in ("pass", "fail")
    out = {"key": "economy", "name": "Economy (spending)", "score": round(sum(parts) / len(parts)) if known_any
           else None, "summary": f"{fmt_t(float_s)} floating souls past the {pe['float_grace_s']} s grace; "
           f"≥3200 at 12:00: {status12}", "evidence": ev, "findings": [], "timeline": []}
    if status12 == "fail":
        best = max(sorted(inv12), key=lambda c: inv12[c])
        bt = f"best: {best} {inv12[best]:,}" if inv12[best] else "nothing invested"
        out["findings"].append(finding(
            "economy", "invest12", "lacking", f"Under 3,200 in every category at 12:00 ({bt})", [f"invested at 12:00: " + ", ".join(f"{c} {v:,}" for c, v in sorted(inv12.items())),
                                  "research: ≥3,200 in one category at 12:00 = +6.7 pp at the same net worth "
                                  "(High rank, association)"],
            "Commit souls to ONE category early: buy the plan's T1/T2 pieces in your main category before 11:00.",
            None, pe["invest_check_pp"], "research"))
        out["timeline"].append((pe["invest_check_s"], f"12:00 check: {bt} (< 3,200)"))
    elif status12 == "pass":
        best = max(sorted(inv12), key=lambda c: inv12[c])
        out["findings"].append(finding("economy", "invest12", "keep", f"Had {inv12[best]:,} in {best} at 12:00",
                                       ["≥3,200 at 12:00 is worth +6.7 pp (research)"], basis="research"))
    if float_s >= 30:
        pp = min(pe["float_pp_cap"], pe["float_pp_per_min"] * float_s / 60)
        e = [f"{fmt_t(float_s)} holding spendable souls beyond {pe['float_grace_s']} s"]
        if longest:
            e.append(f"longest {fmt_t(longest['start'])}-{fmt_t(longest['last'])}, peak {longest['peak']:,} "
                     f"unspent (threshold {longest['thr']:,})")
            out["timeline"].append((longest["start"], f"Started floating {longest['peak']:,} souls "
                                                      f"until {fmt_t(longest['last'])}"))
        out["findings"].append(finding("economy", "float", "lacking", "Sat on unspent souls", e,
                                       "When the card says BUY, shop on your next back or at the lane shop "
                                       "within 45 s; unspent souls give no stats.", None, pp, "heuristic"))
    elif known_any and runs is not None and float_s < 10 and any(s.souls is not None for s in rec.samples):
        out["findings"].append(finding("economy", "float", "keep", "Spent souls promptly",
                                       ["no floating beyond the grace window"]))
    return out


def spike(rec, now):
    sp = rec.pol["spike"]
    cat, src = main_category(rec)
    if cat is None:
        return {"key": "spike", "name": "Spike timing", "score": None, "summary": "main category unknown",
                "evidence": {}, "findings": [], "timeline": []}
    T = sp["target_min"][cat] * 60
    med = sp["median_min"][cat] * 60
    t48 = next((s.t for s in rec.samples if s.inv and s.inv.get(cat, 0) >= sp["souls"]), None)
    known = any(s.inv for s in rec.samples)
    if t48 is not None:
        status = "on_time" if t48 <= T + sp["late_tol_s"] else "late"
    elif not known:
        status = "unknown"
    else:
        status = "not_reached" if now > T + sp["late_tol_s"] else "pending"
    late_s = (t48 - T) if t48 is not None else (now - T if status == "not_reached" else None)
    score = None
    if status == "on_time":
        score = 100
    elif status in ("late", "not_reached"):
        score = max(0, round(100 - 10 * max(0.0, late_s - sp["late_tol_s"]) / 60))
    ev = {"category": cat, "category_source": src, "reached_at": fmt_t(t48) if t48 is not None else None,
          "target": fmt_t(T), "high_rank_median": fmt_t(med), "status": status,
          "late_s": None if late_s is None else round(late_s)}
    out = {"key": "spike", "name": "Spike timing (4.8k)", "score": score,
           "summary": f"{cat} 4.8k " + (f"at {fmt_t(t48)}" if t48 else status) + f" (target {fmt_t(T)})",
           "evidence": ev, "findings": [], "timeline": []}
    if t48 is not None:
        out["timeline"].append((t48, f"{cat.capitalize()} 4.8k spike online"))
    if status in ("late", "not_reached"):
        missed_deadline = t48 is None or t48 > sp["pp_deadline_s"]
        pp = sp["pp"].get(cat, 1.0) if missed_deadline else 0.5
        basis = "research" if missed_deadline else "heuristic"
        e = [f"{cat} 4.8k " + (f"at {fmt_t(t48)}" if t48 else f"not reached by {fmt_t(now)}")
             + f"; fast-path target {fmt_t(T)}, High-rank median {fmt_t(med)}",
             {"spirit": "research: spirit 4.8k by 9:00 = +7.6 pp (SE 2.1, matched on net worth)",
              "weapon": "research: gun heroes reaching 4.8k = +1.3 pp (matched on net worth)",
              "vitality": "research: overall +0-2 pp for reaching 4.8k"}[cat]]
        out["findings"].append(finding("spike", "spike", "lacking", f"{cat.capitalize()} 4.8k spike late by "
                                       f"{fmt_t(late_s)}", e, "Follow the plan's T2+T2+T1+T1 path in your main "
                                       "category and buy each piece the moment it is affordable.", None, pp, basis))
    elif status == "on_time":
        out["findings"].append(finding("spike", "spike", "keep", f"{cat.capitalize()} 4.8k on time at "
                                       f"{fmt_t(t48)}", [f"target {fmt_t(T)}"], basis="research"))
    return out


def build(rec, now):
    pb = rec.pol["build"]
    buys = [e for e in rec.item_events if e["kind"] == "buy"]
    judged = [e for e in buys if e["plan_known"]]
    on = [e for e in judged if e["on_plan"]]
    off = [e for e in judged if not e["on_plan"]]
    sells = [e for e in rec.item_events if e["kind"] == "sell"]
    score = round(100 * len(on) / len(judged)) if judged else None
    ev = {"purchases": len(buys), "judged": len(judged), "on_plan": len(on),
          "off_plan": [f"{fmt_t(e['t'])} {e['name']}" for e in off],
          "sells": [f"{fmt_t(e['t'])} {e['name']}" for e in sells],
          "events": [{"t": fmt_t(e["t"]), "kind": e["kind"], "item": e["name"], "cost": e["cost"],
                      "on_plan": e["on_plan"]} for e in rec.item_events]}
    out = {"key": "build", "name": "Build adherence", "score": score,
           "summary": f"{len(on)}/{len(judged)} purchases on plan" if judged else "no plan-judged purchases",
           "evidence": ev, "findings": [], "timeline": [(e["t"], f"Bought {e['name']}") for e in buys
                                                        if (e["cost"] or 0) >= 3200]}
    if len(off) >= 2:
        out["findings"].append(finding("build", "build", "lacking", f"{len(off)} of {len(judged)} purchases were "
                                       "off the plan", ev["off_plan"][:5] + ["research: path choice itself is "
                                                                             "noise; it costs through spike timing"],
                                       "Buy what the card's BUY NOW line shows until your 4.8k spike; improvise after.",
                                       None, min(pb["off_plan_pp_cap"], pb["off_plan_pp"] * len(off)), "heuristic"))
    elif judged and len(judged) >= 3 and not off:
        out["findings"].append(finding("build", "build", "keep", f"All {len(judged)} judged purchases followed the "
                                       "plan", []))
    return out


def boxes(rec, now, bench_at=None):
    pb = rec.pol["boxes"]
    t_end = min(now, rec.pol["laning"]["end_s"])
    visits = [v for v in rec.box_visits if v[0] <= t_end]
    souls = sum(v[2] for v in visits)
    if bench_at is not None:
        bench = bench_at(t_end)
        bsrc = "your hero's average (API)"
    else:
        pts = sorted(pb["benchmark_cum"].items())
        bench = _interp(pts, t_end)
        bsrc = "all-ranks average (research)"
    have_route = bool(rec.stops_seen)
    score = None
    if have_route and t_end > 180 and bench:
        score = round(min(100.0, 100.0 * souls / bench))
    ev = {"visits_inferred": len(visits), "souls_inferred": round(souls), "benchmark": round(bench or 0),
          "benchmark_source": bsrc, "until": fmt_t(t_end), "route_stops_known": len(rec.stops_seen)}
    out = {"key": "boxes", "name": "Box efficiency (inferred)", "score": score,
           "summary": f"{len(visits)} stops ≈{souls:.0f} souls by {fmt_t(t_end)} (benchmark {bench or 0:.0f})",
           "evidence": ev, "findings": [], "timeline": []}
    if visits:
        out["timeline"].append((visits[0][0], "First box stop (inferred)"))
    if score is not None:
        deficit = (bench or 0) - souls
        if deficit >= rec.pol["souls"]["min_reason_souls"]:
            out["findings"].append(finding("boxes", "boxes", "lacking", f"Boxes ≈{deficit:.0f} souls below the "
                                           f"{bsrc} by {fmt_t(t_end)}",
                                           [f"{len(visits)} stops visited (inferred from position), ≈{souls:.0f} souls",
                                            "never leave a wave for boxes: wave ≈ 4 box trips"],
                                           "Take the card's box trip right after each wave dies (20 s, back for "
                                           "the next wave).", -deficit, souls_pp(rec, deficit), "heuristic"))
        elif souls >= (bench or 0) and visits:
            out["findings"].append(finding("boxes", "boxes", "keep", f"Box route at or above benchmark "
                                           f"(≈{souls:.0f} vs {bench:.0f})", []))
    return out


def _interp(pts, x):
    if not pts:
        return None
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0) if x1 != x0 else y1
    (x0, y0), (x1, y1) = pts[-2:] if len(pts) > 1 else (pts[0], pts[0])
    return y1 if x1 == x0 else y1 + (y1 - y0) * (x - x1) / (x1 - x0)
