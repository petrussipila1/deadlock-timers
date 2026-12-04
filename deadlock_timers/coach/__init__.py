"""Coach mode: silent in-match recording -> post-match 'what was lacking' review + trends.

    rec = coach.Recorder(gamedata)            # at match start (new Recorder per match)
    rec.set_target(coach.fetch_target_curve(api, hero_id))   # pre-match, optional
    rec.observe({...})                          # ~1 Hz
    review = rec.review(final=True)             # at match end (mid-match: partial review)
    coach.History().save(review)
"""
from .history import History, default_dir
from .matchid import MatchIdReader, parse_match_id
from .policy import COACH_POLICY, RATIONALE
from .recorder import Recorder
from .review import MatchReview
from .souls import (TargetCurve, decompose_exact, explain, fetch_benchmark_sample, fetch_match_record,
                    fetch_target_curve, find_match_by_prefix, identify_player, pick_candidate)

__all__ = ["COACH_POLICY", "RATIONALE", "Recorder", "MatchReview", "History", "default_dir", "TargetCurve",
           "fetch_target_curve", "fetch_benchmark_sample", "fetch_match_record", "identify_player",
           "decompose_exact", "explain", "find_match_by_prefix", "pick_candidate", "MatchIdReader", "parse_match_id", "finish_match"]


def finish_match(rec, api=None, match_id=None, history=None, pol=None, prefix=None, allies=(), enemies=()):
    """Convenience for the app at match end (call it off the UI thread: network). Optional match-record
    fetch (gated by use_match_record): by the voted full id, else by the voted id prefix + detected
    heroes; identify the player by hero+team (validated by duration); final review; save.
    allies / enemies: detected hero NAMES (detect state 'allies' / 'enemies'). -> (review, reason)."""
    pol = pol or rec.pol
    reason = "match record off"
    ids = {h["name"].lower(): h["id"] for h in rec.gd.get("heroes", [])}
    hid = ids.get(str(rec.hero).lower()) if rec.hero else None
    if api is not None and match_id is None and prefix and pol.get("use_match_record") and hid is not None:
        match_id, reason = find_match_by_prefix(api, prefix, hid, rec.team,
                                                [ids.get(str(a).lower()) for a in allies if a],
                                                [ids.get(str(e).lower()) for e in enemies if e], rec.now, pol)
    if api is not None and match_id is not None and pol.get("use_match_record"):
        meta = fetch_match_record(api, match_id, pol)
        player, reason = identify_player(meta, hid, rec.team, rec.now, pol) if meta else (None, "record unavailable")
        if player is not None:
            mi = meta.get("match_info", meta)
            rec.attach_match_record(player, match_id, mi.get("duration_s"))
        else:
            rec.match_id = match_id
            rec.log.record("coach", "match_record_unused", match_id=match_id, reason=reason)
    review = rec.review(final=True)
    if reason != "ok":
        review.notes.append(f"match record: {reason}")
    if history is not None:
        history.save(review)
    return review, reason
