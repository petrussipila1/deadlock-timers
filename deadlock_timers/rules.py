"""Timer rules = game-data NUMBERS (gamedata.json, extracted from the game files
for a specific client version) + hand-curated SEMANTICS (what the numbers mean:
fixed schedule vs. counted from a kill, labels, alert thresholds).

A balance patch that only changes numbers needs `tools/refresh_data.py`, no
code change. A patch that changes *mechanics* needs an edit to SEMANTICS below.

`verified` means the semantics were confirmed by >=2 independent sources or
in-game; unverified rules show a "?" in the overlay.
"""
from .routes import load_gamedata

SEMANTICS = {
    "version": "2026-11-29a",
    "warn_at": [20],
    "alert_grace_s": 3.0,
    # rule id -> how to interpret a gamedata timer. Research log: PLAN.md section 5.
    # ATTENTION BUDGET (player, 2026-11-28; revised after his first game 2026-11-29: he missed comms for
    # boxes, camp spawns, bridge buffs and Sinner's -> those call out now). Sound + pop-ups only where the
    # player acts; Rift/buff books stay quiet rows.
    #   warn_at  = when the row turns amber (visual pre-warning; 0 is implicit)
    #   audio_at = the ONLY thresholds that MAY chime + speak (and pop a toast). Empty = silent row.
    #              WHETHER one does, at that moment, is the relevance model's call (relevance.py: the
    #              reward vs your income + the walk; sound has the highest bar + a late-game budget).
    # Anything the game itself announces loudly (rift, buffs, rejuv) stays silent here.
    # LABELS = the game's own words (player feedback 2026-11-29: "if we are referring to something in game, why change
    # the design the game already uses?"), from resource/localization citadel_gc/citadel_main english:
    # Haunts (guide_neutrals_header; tiers = the game's neutral_small/medium/large icons), "Sinner's Sacrifice"
    # (neutral_sinners), "Mid Boss" (chatwheel), "Soul Urn" (ability_golden_idol), "Bridge Buff" (chatwheel),
    # "Unstable Rift" (HeroTesting_Rift), "Breakables" (HeroTesting_Breakables). Buff books + "Rift call" (the
    # predicted announcement window) have no in-game name.
    "rules": {
        # Haunt camps (renamed from neutrals 09-29). Respawn counts from the FULL clear
        # (last Haunt dead) - wiki + game data agree for build 6882. Only camps YOU marked
        # exist as timers, so their cues are always personally relevant.
        "small": {"timer": "weak", "label": "Small Haunts", "kind": "after_kill", "verified": True,
                  "audio_at": [20, 0]},
        "medium": {"timer": "medium", "label": "Medium Haunts", "kind": "after_kill", "verified": True,
                   "audio_at": [20, 0]},
        "large": {"timer": "strong", "label": "Large Haunts", "kind": "after_kill", "verified": True,
                  "audio_at": [20, 0]},
        # neutral_camp_vaults = Sinner's Sacrifice (11 sites, melee only); hybrid sites need
        # machines AND haunts cleared before the timer starts.
        # player feedback: "sinners are a really important objective" -> pinned, first spawn + respawns call out
        "sinner": {"timer": "vault", "label": "Sinner's Sacrifice", "kind": "after_kill", "verified": True,
                   "audio_at": [20, 0], "pinned": True, "warn_at": [20]},
        # Up from 0:00 since 05-22 (data first=0). 7:00 from data; 6:00/5:00 escalation is
        # wiki-only -> rule stays unverified until observed in matches. One cue: time to rotate.
        "mid": {"timer": "midboss", "label": "Mid Boss", "kind": "after_kill", "verified": False,
                "respawn_override": [420, 360, 300], "warn_at": [45], "audio_at": [45], "pinned": True},
        # Fixed 5:00 grid (field is spawn_interval, not respawn_time). Recurs all match -> row only.
        # verified=False: whether an UNCLAIMED buff blocks the next spawn is still unknown.
        "powerup": {"timer": "powerup", "label": "Bridge Buffs", "kind": "schedule", "verified": False,
                    "pinned": True, "audio_at": [20]},          # every 5:00 all match: heads-up only
        # 10:00 then every 5:00 (06-30 patch notes); first York, then alternates. Not in data.
        # A spawn can be skipped while the previous urn is still carried. One cue: get there.
        "urn": {"label": "Soul Urn", "labels": ["Soul Urn York", "Soul Urn Greenwich"], "kind": "schedule",
                "first": 600, "interval": 300, "verified": True, "warn_at": [30], "audio_at": [30],
                "pinned": True},
        # Unstable Rift: first ~11:00 +-1, then 7:00 +-1 after the previous; announced
        # globally 60s after it starts (the game's own callout), capture opens 20s later.
        "rift": {"label": "Unstable Rift", "window_label": "Rift call", "kind": "window", "first_window": [600, 720],
                 "next_window": [360, 480], "announce_lead": 60, "open_delay": 20, "open_verb": "OPENS",
                 "verified": False, "pinned": True, "audio_at": []},
        # Fixed one-shot milestones.
        "boxes": {"label": "Breakables", "kind": "once", "at": 180, "verb": "UP", "verified": True,
                  "warn_at": [20], "audio_at": [20, 0]},
        "buff2": {"label": "Buff books lvl 2", "kind": "once", "at": 600, "verb": "NOW", "verified": True,
                  "warn_at": [], "audio_at": []},
        "buff3": {"label": "Buff books lvl 3", "kind": "once", "at": 1800, "verb": "NOW", "verified": True,
                  "warn_at": [], "audio_at": []},
    },
}


def build_policy(gamedata=None, sem=SEMANTICS):
    gd = gamedata or load_gamedata()
    T = gd["timers"]
    rules = {}
    for rid, s in sem["rules"].items():
        r = {k: v for k, v in s.items() if k not in ("timer", "chain", "note", "respawn_override")}
        if "timer" in s:
            t = T[s["timer"]]
            r["first"] = t["first"]
            r["respawn" if s["kind"] == "after_kill" else "interval"] = t["respawn"]
            r["source"] = f"{t['source']} @v{gd['client_version']}"
            if "respawn_override" in s:
                ov = list(s["respawn_override"])
                if ov[0] != t["respawn"]:   # data moved -> trust data, drop the wiki escalation
                    ov = [t["respawn"]]
                r["respawn"] = ov
        else:
            r["source"] = s.get("note", "curated")
        if "chain" in s:
            r["chain"] = [(label, T[key]["duration"], verb) for label, key, verb in s["chain"]]
        rules[rid] = r
    return {"version": f"{sem['version']}+data{gd['client_version']}",
            "client_version": gd["client_version"],
            "warn_at": list(sem["warn_at"]), "alert_grace_s": sem["alert_grace_s"], "rules": rules}


def _safe_policy():
    try:
        return build_policy()
    except Exception:   # missing/corrupt gamedata must never stop the overlay
        return {"version": "fallback", "client_version": None, "warn_at": [20], "alert_grace_s": 3.0,
                "rules": {
                    "small": {"label": "Small Haunts", "kind": "after_kill", "first": 120, "respawn": 85},
                    "medium": {"label": "Medium Haunts", "kind": "after_kill", "first": 300, "respawn": 290},
                    "large": {"label": "Large Haunts", "kind": "after_kill", "first": 480, "respawn": 335},
                    "mid": {"label": "Mid Boss", "kind": "after_kill", "first": 0, "respawn": 420, "pinned": True},
                    "urn": {"label": "Soul Urn", "kind": "schedule", "first": 600, "interval": 300, "pinned": True},
                }}


POLICY = _safe_policy()
