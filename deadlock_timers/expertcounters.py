"""Expert counter layer: mechanically obvious counters for every enemy hero, grounded in the game files.

Statistics cannot isolate most per-enemy counters at the available sample size (research/builds.md 4.2),
but some answers follow from what a kit DOES: anti-heal vs a 70% lifesteal drain, bullet immunity vs a
bullet ult, a stun vs a long channel. This module is that layer.

  curated table (EXPERT_POLICY["heroes"])   which abilities make a hero a threat of which kind
  + game files (data/raw assets)            the numbers: every evidence string and every item reason is
                                            read from the current build, never typed in
  -> research/expert_counters.json          versioned table (tools/expert_counters.py regenerates it)

Nothing is invented: an entry whose ability, property, upgrade text or item no longer exists in the game
files is dropped and recorded under "problems" (failure-as-data), and an automatic scan lists threat
properties the curated table does not cover ("unreviewed") so a patch or a new hero surfaces. A hero
missing from the curated table falls back to the automatic scan (basis "auto").

Runtime (teamintel): proposals(...) turns the table into per-enemy proposals with source "expert".
Per-enemy data still wins: an item the data gate or the research avoid list marks harmful vs that enemy
is dropped with the reason; teamintel.decide_counters then boosts / vetoes as for every other proposal.
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
RESEARCH_OUT = ROOT / "research" / "expert_counters.json"
PACKAGED_OUT = Path(__file__).resolve().parent / "data" / "expert_counters.json"   # dist ships deadlock_timers/ only
SCHEMA = 1
ABILITY_SLOTS = ("signature1", "signature2", "signature3", "signature4")

# Evidence spec: "Ability|Prop"      labelled property of that ability (value read from the game files)
#                "Ability|T2:regex"  tier-2 upgrade text must match (evidence = the upgrade text)
#                "Ability|~regex"    description must match (evidence = the matched text)
# Answer: (item, priority 1-3, main category it needs or None, reason template over the ITEM's properties;
#          {Prop} = value, {Prop|abs} = magnitude). Optional 5th element: {"min": x} = only when the first
#          evidence value of the hero's tag is >= x; {"conf": "M"} = mechanism not verifiable from the files.
# Hero table key "tag@2" caps the priority of that tag's answers at 2 for this hero (a minor version of
# the threat: Yamato's 55 heal is not Abrams' 70% lifesteal).
EXPERT_POLICY = {
    "version": "2026-11-29a",
    "per_laner": 3,              # expert picks kept per lane opponent
    "per_enemy": 2,              # ... per other enemy
    "laner_weight": 3.0,         # lane opponents first
    "threat_weight": 1.5,        # enemy your hero has a below-average WR against
    "clear_threat_weight": 2.0,  # ... reliably below average (teamintel rank_threats)
    "tags": {
        "sustain": {
            "desc": "heavy self-healing / lifesteal",
            "answers": [
                ("Healbane", 3, "spirit", "your spirit damage cuts their incoming healing {HealAmpReceivePenaltyPercent|abs}% for {AbilityDuration}s"),
                ("Toxic Bullets", 3, "weapon", "your bullets build a bleed that cuts incoming healing {HealAmpReceivePenaltyPercent|abs}%"),
                ("Decay", 2, None, "active: -{HealAmpReceivePenaltyPercent|abs}% incoming healing for {AbilityDuration}s"),
                ("Spirit Burn", 1, "spirit", "burn: -{HealAmpReceivePenaltyPercent|abs}% incoming healing for {DebuffDuration}s"),
                ("Crippling Headshot", 1, "weapon", "headshots: -{HealAmpReceivePenaltyPercent|abs}% incoming healing for {DebuffDuration}s"),
            ],
        },
        "ally_heal": {"desc": "heals their team", "same_as": "sustain", "prio_cap": 2},
        "gun_carry": {
            "desc": "sustained weapon damage",
            "answers": [
                ("Bullet Resilience", 2, None, "+{BulletResist}% bullet resist, +{BulletResistBelowThreshold}% more below {HealthThreshold}% health"),
                ("Metal Skin", 2, None, "active: immune to bullets for {AbilityDuration}s"),
                ("Weapon Shielding", 2, None, "{CombatBarrier} barrier after {DamageThreshold} weapon damage in {DamageWindow}s, +{BulletResist}% bullet resist"),
                ("Suppressor", 2, "spirit", "your spirit damage slows their fire rate {FireRateSlow}% for {AbilityDuration}s"),
                ("Return Fire", 1, None, "active: returns {BulletDamageReflectedPct}% of bullet damage for {AbilityDuration}s"),
                ("Disarming Hex", 1, None, "active: disarms the target for {AbilityDuration}s"),
                ("Juggernaut", 1, None, "enemies that shoot you lose {FireRateSlow}% fire rate for {FireRateSlowDuration}s"),
                ("Plated Armor", 1, None, "{DeflectionPercent}% chance to deflect a bullet"),
            ],
        },
        "bullet_abilities": {
            "desc": "abilities that deal bullet (weapon) damage, so bullet resist works on them",
            "answers": [
                ("Bullet Resilience", 2, None, "+{BulletResist}% bullet resist also applies to these abilities"),
                ("Metal Skin", 2, None, "active: immune to bullets for {AbilityDuration}s", {"conf": "M"}),
                ("Weapon Shielding", 1, None, "{CombatBarrier} barrier after {DamageThreshold} weapon damage in {DamageWindow}s"),
            ],
        },
        "bullet_procs": {
            "desc": "spirit damage that rides on their bullets",
            "answers": [
                ("Plated Armor", 2, None, "{BulletProcDeflectionPercent}% chance to block a bullet's on-hit effects, {DeflectionPercent}% to deflect the bullet", {"conf": "M"}),
                ("Suppressor", 1, "spirit", "your spirit damage slows their fire rate {FireRateSlow}%"),
            ],
        },
        "spirit_burst": {
            "desc": "large single hits of spirit damage",
            "answers": [
                ("Spirit Shielding", 2, None, "{CombatBarrier} barrier after {DamageThreshold} spirit damage in {DamageWindow}s, +{TechResist}% spirit resist"),
                ("Spellbreaker", 2, None, "the next spirit hit of {DamageThreshold}+ is cut by {SpiritDamageReductionProc}% ({AbilityCooldown}s cooldown)"),
                ("Spirit Resilience", 2, None, "+{TechResist}% spirit resist, +{TechResistBelowThreshold}% more below {HealthThreshold}% health"),
                ("Enchanter's Emblem", 1, "spirit", "+{TechResist}% spirit resist on a spirit item"),
                ("Silencer", 1, "weapon", "your bullets cut their spirit damage {TechDamageReduction|abs}% and build a {SilenceDuration}s silence"),
            ],
        },
        "spirit_dot": {
            "desc": "sustained spirit damage",
            "answers": [
                ("Spirit Resilience", 2, None, "+{TechResist}% spirit resist, +{TechResistBelowThreshold}% more below {HealthThreshold}% health"),
                ("Spirit Shielding", 1, None, "+{TechResist}% spirit resist and a {CombatBarrier} barrier after {DamageThreshold} spirit damage in {DamageWindow}s"),
                ("Enchanter's Emblem", 1, "spirit", "+{TechResist}% spirit resist on a spirit item"),
                ("Silencer", 1, "weapon", "your bullets cut their spirit damage {TechDamageReduction|abs}% and build a {SilenceDuration}s silence"),
            ],
        },
        "dot_debuff": {
            "desc": "non-ultimate damage-over-time / debuff that a purge removes",
            "answers": [
                ("Dispel Magic", 2, None, "active: purges all non-ultimate debuffs and heals {HealOnActivate}"),
                ("Debuff Reducer", 1, None, "-{StatusResistancePercent}% duration of negative effects"),
            ],
        },
        "hard_cc": {
            "desc": "stun / sleep / immobilize outside a long ultimate",
            "answers": [
                ("Reactive Barrier", 2, None, "{VexBarrierCombatBarrier} barrier when Stunned, Chained, Immobilized, Slept or Silenced"),
                ("Debuff Reducer", 2, None, "-{StatusResistancePercent}% duration of negative effects"),
                ("Indomitable", 1, None, "auto-cleanses the next Stun, Chain, Immobilize, Sleep, Silence or Fear ({AbilityCooldown}s cooldown)"),
            ],
        },
        "lockdown_ult": {
            "desc": "ultimate that stuns / sleeps a hero",
            "answers": [
                ("Unstoppable", 2, None, "active: immune to Stun, Silence, Sleep, Root and Disarm for {AbilityDuration}s (press before it lands)"),
                ("Indomitable", 1, None, "auto-cleanses the next Stun, Chain, Immobilize, Sleep, Silence or Fear ({AbilityCooldown}s cooldown)"),
                ("Reactive Barrier", 1, None, "{VexBarrierCombatBarrier} barrier when Stunned, Chained, Immobilized, Slept or Silenced"),
            ],
        },
        "fear_ult": {
            "desc": "ultimate that fears",
            "answers": [
                ("Indomitable", 2, None, "auto-cleanses the next Stun, Chain, Immobilize, Sleep, Silence or Fear ({AbilityCooldown}s cooldown)"),
                ("Debuff Reducer", 1, None, "-{StatusResistancePercent}% duration of negative effects"),
            ],
        },
        "unlisted_cc": {
            "desc": "crowd control no immunity item names (hex / petrify / lift / grab / slow motion)",
            "answers": [
                ("Debuff Reducer", 1, None, "-{StatusResistancePercent}% duration of negative effects", {"conf": "M"}),
            ],
            "advice": "Unstoppable / Indomitable / Reactive Barrier do not list this effect: play around its range and cooldown",
        },
        "channel": {
            "desc": "channelled ability that a stun or curse interrupts",
            "answers": [
                ("Knockdown", 3, None, "active ({AbilityCastRange} range): stuns after {StunDelay}s, ending the channel", {"min": 3.0}),
                ("Cursed Relic", 2, None, "active ({AbilityCastRange} range): curse interrupts at once and silences for {AbilityDuration}s"),
            ],
        },
        "silence": {
            "desc": "silences",
            "answers": [
                ("Debuff Reducer", 2, None, "-{StatusResistancePercent}% duration of negative effects"),
                ("Reactive Barrier", 1, None, "{VexBarrierCombatBarrier} barrier when Silenced"),
                ("Indomitable", 1, None, "auto-cleanses the next Silence ({AbilityCooldown}s cooldown)"),
            ],
        },
        "anti_gun_debuff": {
            "desc": "disarms you or cuts your weapon damage / fire rate (matters to a gun hero)",
            "answers": [
                ("Dispel Magic", 2, "weapon", "active: purges the debuff (non-ultimate) and heals {HealOnActivate}"),
                ("Debuff Reducer", 2, "weapon", "-{StatusResistancePercent}% duration of negative effects"),
            ],
        },
        "flight": {
            "desc": "fights from the air",
            "answers": [
                ("Knockdown", 3, None, "active ({AbilityCastRange} range): stun lasts up to {MaxBonusDuration}s longer on airborne targets and drops them"),
                ("Slowing Hex", 2, None, "active ({AbilityCastRange} range): raises the target's gravity and silences movement abilities for {AbilityDuration}s"),
                ("Phantom Strike", 1, None, "active ({AbilityCastRange} range): teleport to the target and pull them to the ground, disarmed"),
            ],
        },
        "mobility": {
            "desc": "relies on a movement ability to engage or escape",
            "answers": [
                ("Slowing Hex", 1, None, "active: silences movement-based items and abilities for {AbilityDuration}s", {"conf": "M"}),
                ("Capacitor", 1, "weapon", "active: strong slow, no stamina, movement abilities silenced for {SlowDuration}s", {"conf": "M"}),
            ],
        },
        "displacement": {
            "desc": "pulls / hooks / swaps you out of position",
            "answers": [
                ("Counterspell", 1, None, "a parry ({SpellParryDuration}s window) negates the ability and heals {HealOnSuccess}", {"conf": "M"}),
            ],
        },
        "invisibility": {
            "desc": "goes invisible",
            "answers": [
                ("Stalker", 1, "weapon", "close-range weapon damage reveals them through walls for {DebuffDuration}s"),
            ],
        },
        "melee": {
            "desc": "melee damage you can parry",
            "answers": [
                ("Rebuttal", 2, None, "a successful parry heals {ParrySuccessHealPercentage}% of the damage parried and returns it; +{MeleeResistPercent}% melee resist"),
            ],
        },
        "slow": {
            "desc": "heavy movement slows",
            "answers": [
                ("Enduring Speed", 2, None, "+{SlowResistancePercent}% slow resist"),
                ("Fleetfoot", 1, "weapon", "active: +{SlowResistancePercent}% slow resist for {AbilityDuration}s"),
            ],
        },
        # no item in the current build answers these: the tag is recorded with advice, never an invented item
        "summons": {"desc": "summons / turrets", "answers": [], "advice": "no dedicated item: clear the summons, do not fight inside them"},
        "range_poke": {"desc": "very long range poke", "answers": [], "advice": "no dedicated item: use cover and close the distance"},
        "cc_immune": {"desc": "immune to crowd control for a window", "answers": [], "advice": "hold stuns and silences until it ends"},
        "bullet_reflect": {"desc": "reflects bullets", "answers": [], "advice": "stop shooting while the barrier holds"},
    },
    # hero-specific "obvious" cases: (item, evidence spec, priority, main, reason template; {a.Prop} = the
    # ability's property, {Prop} = the item's property, optional {"conf": ...})
    "specific": {
        "Haze": [("Metal Skin", "Bullet Dance|AbilityDuration", 3, None,
                  "bullet immunity ({AbilityDuration}s) outlasts Bullet Dance ({a.AbilityDuration}s)")],
        "Seven": [("Dispel Magic", "Static Charge|ShockDelay", 2, None,
                   "purge Static Charge during the {a.ShockDelay}s before it stuns", {"conf": "M"})],
        "Bebop": [("Dispel Magic", "Sticky Bomb|FuseTime", 1, None,
                   "purge the bomb during its {a.FuseTime}s fuse", {"conf": "M"})],
    },
    # tag order per hero = importance order (first = the main reason this hero kills you); the first
    # spec of a tag is its lead evidence
    "heroes": {
        "Abrams": {"sustain": ["Siphon Life|HealingFactor", "Infernal Resilience|RegenIncomingDamagePercent"],
                   "melee": ["Shoulder Charge|~Charge forward, pulling enemies you hit"],
                   "lockdown_ult": ["Seismic Impact|StunDuration"],
                   "hard_cc": ["Shoulder Charge|StunDuration"]},
        "Apollo": {"unlisted_cc": ["Itani Lo Sahn|DebuffDuration", "Itani Lo Sahn|~cannot take action or heal"],
                   "spirit_burst": ["Itani Lo Sahn|DelayedDamage", "Riposte|Damage"],
                   "mobility": ["Flawless Advance|MaxStabs"]},
        "Baba": {"channel": ["Feed The Birds|AbilityChannelTime"],
                 "unlisted_cc": ["Feed The Birds|HexDuration", "Feed The Birds|~hexing each target into a pigeon"],
                 "silence": ["Baba's Brew|SilenceDuration"],
                 "spirit_burst": ["Feed The Birds|BarrageMaxDamage"],
                 "melee": ["Granny Long Legs|HeavyMeleeSpiritDamage"],
                 "bullet_procs": ["Threadsap|MagicDamagePerBullet"]},
        "Bebop": {"channel": ["Hyper Beam|AbilityChannelTime"],
                  "spirit_burst": ["Sticky Bomb|Damage", "Hyper Beam|DPS"],
                  "displacement": ["Grapple Arm|AbilityCastRange", "Grapple Arm|~pulls the first character it hits"]},
        "Billy": {"melee": ["Bashdown|~dealing melee damage", "Blasted|MaxHealthMelee"],
                  "displacement": ["Chain Gang|AbilityDuration", "Chain Gang|~yank everyone towards Billy"],
                  "gun_carry": ["Blasted|BulletDamageAmp"]},
        "Calico": {"spirit_burst": ["Return to Shadows|Damage", "Gloom Bombs|Damage"],
                   "melee": ["Leaping Slash|~dealing melee damage"],
                   "mobility": ["Ava|MaxBonusMoveSpeedPercent", "Return to Shadows|~becoming untargetable"]},
        "Celeste": {"spirit_burst": ["Shining Wonder|Damage", "Radiant Daggers|ImpactDamage"],
                    "silence": ["Dazzling Trick|DebuffDuration", "Dazzling Trick|~it silences nearby enemies"]},
        "Deadman Danny": {"bullet_abilities": ["Jettison Fuel|DPS", "Jettison Fuel|BulletResistReduction",
                                               "Chimera Mk1|ExplosionBulletDamage"],
                          "flight": ["Chimera Mk1|~to fly, building up heat"],
                          "unlisted_cc": ["Close The Deal|~Grab an enemy", "Close The Deal|StunDuration"]},
        "Drifter": {"gun_carry": ["Bloodscent|AmpDamagePercent", "Bloodscent|WeaponDmgPerIsolationKill"],
                    "dot_debuff": ["Stalker's Mark|DotHealthPercent"],
                    "mobility": ["Stalker's Mark|~instantly appear behind their back"]},
        "Dynamo": {"lockdown_ult": ["Singularity|~applying stun, and pulling in nearby enemies",
                                    "Singularity|VacuumRadius"],
                   "channel": ["Singularity|AbilityChannelTime", "Rejuvenating Aurora|AbilityChannelTime"],
                   "ally_heal": ["Rejuvenating Aurora|HealingPerSecond"],
                   "spirit_burst": ["Kinetic Pulse|Damage"]},
        "Graves": {"spirit_dot": ["Borrowed Decree|Damage", "Jar of Dead|Damage"],
                   "hard_cc": ["Grasping Hands|ImmobilizeDuration"],
                   "anti_gun_debuff": ["Essence Theft|MaxStolenAttackDamage"],
                   "summons": ["Jar of Dead|SkullCount", "Borrowed Decree|SummonHealth"]},
        "Grey Talon": {"spirit_burst": ["Guided Owl|Damage", "Charged Shot|Damage"],
                       "flight": ["Rain of Arrows|~Launches you high in the air", "Rain of Arrows|AbilityDuration"],
                       "silence": ["Spirit Snare|TetherDuration", "Spirit Snare|~Silences, Disarms, and prevents item usage"],
                       "channel": ["Guided Owl|AbilityChannelTime"],
                       "hard_cc": ["Guided Owl|StunDuration"],
                       "anti_gun_debuff": ["Spirit Snare|~Disarms"],
                       "gun_carry": ["Rain of Arrows|BulletSplitShot", "Rain of Arrows|WeaponDamageBonus"]},
        "Haze": {"gun_carry": ["Fixation|DamageBonusFixedPerStack", "Fixation|MaxStacks", "Bullet Dance|WeaponDamageBonus"],
                 "hard_cc": ["Sleep Dagger|SleepDuration"],
                 "invisibility": ["Smoke Bomb|InvisFadeToDuration", "Smoke Bomb|SpottedRadius"]},
        "Holliday": {"lockdown_ult": ["Spirit Lasso|AbilityDuration", "Spirit Lasso|~pulling, and applying stun"],
                     "gun_carry": ["Crackshot|Damage"]},
        "Infernus": {"spirit_dot": ["Afterburn|DPS", "Flame Dash|DPS"],
                     "bullet_procs": ["Afterburn|BuildUpBulletPercentPerHit"],
                     "lockdown_ult": ["Concussive Combustion|StunDuration", "Concussive Combustion|ExplodeDelay"],
                     "sustain@1": ["Napalm|T2:Lifesteal", "Concussive Combustion|T2:Explosion Lifesteal"],
                     "dot_debuff": ["Afterburn|BurnDurationBase"]},
        "Ivy": {"ally_heal": ["Kudzu Connection|TetherSharedHealPct", "Kudzu Connection|BulletLifestealPercent",
                              "Stone Form|MaxHealthRegen"],
                "gun_carry": ["Kudzu Connection|BonusFireRate"],
                "flight": ["Air Drop|~take flight", "Air Drop|AbilityDuration"],
                "hard_cc": ["Stone Form|StunDuration"],
                "slow": ["Entangling Thorns|SlowPercent"]},
        "Kelvin": {"ally_heal": ["Frozen Shelter|BonusHealthRegen", "Frost Grenade|HealAmount"],
                   "slow": ["Frost Grenade|SlowPercent", "Arctic Beam|MaxSlowPercent"],
                   "spirit_dot": ["Arctic Beam|DPS"],
                   "anti_gun_debuff": ["Arctic Beam|MaxFireRateSlowPercent"]},
        "Lady Geist": {"sustain": ["Life Drain|LifeDrainHealthMult", "Soul Exchange|MinHealthTakenPct"],
                       "spirit_burst": ["Essence Bomb|Damage"],
                       "slow": ["Malice|MoveSpeedPenaltyPerStack"]},
        "Lash": {"lockdown_ult": ["Death Slam|~lifted and stunned", "Death Slam|AbilityChannelTime"],
                 "flight": ["Ground Strike|~while airborne, you quickly dive towards the ground", "Grapple|JumpVelocity"],
                 "spirit_burst": ["Death Slam|ImpactDamage", "Ground Strike|StompDamagePerMeterPrimary"],
                 "channel": ["Death Slam|AbilityChannelTime"],
                 "mobility": ["Grapple|AbilityCastRange"]},
        "McGinnis": {"spirit_dot": ["Heavy Barrage|DamagePerRocket", "Heavy Barrage|GrenadesPerSecond", "Mini Turret|TurretDPS"],
                     "ally_heal": ["Medicinal Specter|ExternalBonusHealthRegen"],
                     "summons": ["Mini Turret|TurretDPS", "Mini Turret|TurretBaseHealth"]},
        "Mina": {"spirit_dot": ["Nox Nostra|BatCount", "Nox Nostra|Damage", "Love Bites|BonusDamage"],
                 "silence": ["Nox Nostra|DebuffDuration", "Nox Nostra|~applying Silence"],
                 "bullet_procs": ["Love Bites|MagicDamagePerBullet"],
                 "mobility": ["Sanguine Retreat|~becoming untargetable and flying to a target location"]},
        "Mirage": {"bullet_procs": ["Djinn's Mark|ProcDamageBase", "Djinn's Mark|DMarkMultiplierPerStack"],
                   "dot_debuff": ["Fire Scarabs|OutgoingDamagePenaltyPercent", "Fire Scarabs|DPS"]},
        "Mo & Krill": {"lockdown_ult": ["Combo|AbilityChannelTime", "Combo|~stunning them"],
                       "sustain": ["Scorn|DamageHealMult"],
                       "anti_gun_debuff": ["Sand Blast|AbilityDuration", "Sand Blast|~disarms enemies"],
                       "channel": ["Combo|AbilityChannelTime"]},
        "Nurse Harrow": {"channel": ["Lurking Terrors|AbilityChannelTime"],
                         "ally_heal": ["Healing Needles|HealRegen", "Leech Therapy|~healing her for the health drained"],
                         "fear_ult": ["Lurking Terrors|DebuffDuration", "Lurking Terrors|~they flee in fear"],
                         "spirit_dot": ["Lurking Terrors|DPS", "Leech Therapy|DPS"]},
        "Paige": {"ally_heal": ["Rallying Charge|HealAmount"],
                  "spirit_burst": ["Rallying Charge|Damage", "Captivating Read|Damage"],
                  "hard_cc": ["Captivating Read|ImmobilizeDuration", "Rallying Charge|StunDuration"]},
        "Paradox": {"spirit_burst": ["Paradoxical Swap|SwapDamage", "Pulse Grenade|PulseDamage"],
                    "displacement": ["Paradoxical Swap|AbilityCastRange", "Paradoxical Swap|~swaps your position"]},
        "Pocket": {"spirit_burst": ["Enchanter's Satchel|Damage", "Flying Cloak|Damage", "Barrage|DamagePerProjectile",
                                    "Barrage|ProjectileAmount"],
                   "spirit_dot": ["Affliction|DPS", "Affliction|DebuffDuration"],
                   "mobility": ["Flying Cloak|~teleport to its location", "Enchanter's Satchel|~Escape into your suitcase"]},
        "Rat King": {"bullet_abilities": ["Rule, Ratannia!|Damage", "Scrap Grenade|DamagePerShrapnel",
                                          "Rat Swarm|~reducing their bullet resist"],
                     "slow": ["Scrap Grenade|BigExplosionSlowPercent"],
                     "bullet_reflect": ["Royal Pestments|ReturnFireChance"]},
        "Rem": {"lockdown_ult": ["Naptime|SleepDuration"],
                "ally_heal": ["Tag Along|HealingPerSecond", "Tag Along|MissingHealthBurstPct"]},
        "Seven": {"spirit_dot": ["Storm Cloud|DPS", "Lightning Ball|DPS"],
                  "channel": ["Storm Cloud|AbilityChannelTime"],
                  "hard_cc": ["Static Charge|StunDuration", "Static Charge|ShockDelay"],
                  "bullet_procs": ["Power Surge|DamagePerChain"]},
        "Shiv": {"spirit_burst": ["Killing Blow|Damage", "Killing Blow|EnemyHealthPercent"],
                 "dot_debuff": ["Serrated Knives|BleedDPSPerStack"],
                 "mobility": ["Slice and Dice|DashRange"]},
        "Silver": {"gun_carry": ["Slam Fire|BonusFireRate", "Slam Fire|CurrentHealthDamagePercentage",
                                 "Lycan Curse|BonusFireRate"],
                   "sustain@2": ["Lycan Curse|MissingHealthPercentHeal"],
                   "melee": ["Boot Kick|~dealing melee damage"]},
        "Sinclair": {"spirit_burst": ["Vexing Bolt|MaxDamage"],
                     "unlisted_cc": ["Rabbit Hex|HexDuration"],
                     "summons": ["Spectral Assistant|Damage"]},
        "Solomon": {"spirit_burst": ["Develop Queen|Damage", "Setup Bishop|ImpactDamage"],
                    "lockdown_ult": ["Develop Queen|StunDuration"],
                    "hard_cc": ["Rook Battery|ImmobilizeDuration"]},
        "The Doorman": {"spirit_burst": ["Hotel Guest|LateCheckoutDamage", "Call Bell|ExplosionDamage"],
                        "displacement": ["Luggage Cart|~pulls enemy heroes along its path", "Hotel Guest|AbilityDuration"]},
        "Venator": {"bullet_abilities": ["Ira Domini|Damage", "Gutshot|Damage", "Consecrating Grenade|Damage"],
                    "gun_carry": ["Ira Domini|~dealing massively increased weapon damage"],
                    "hard_cc": ["Hex-Lined Snap Trap|ImmobilizeDuration", "Gutshot|StunDuration"]},
        "Victor": {"sustain@2": ["Jumpstart|TotalHealthRegen"],
                   "spirit_dot": ["Aura of Suffering|MaxDPS"],
                   "spirit_burst": ["Shocking Reanimation|Damage", "Pain Battery|Damage"],
                   "hard_cc": ["Shocking Reanimation|StunDuration"]},
        "Vindicta": {"flight": ["Flight|AbilityDuration", "Flight|~Leap into the air and fly"],
                     "spirit_burst": ["Assassinate|Damage", "Assassinate|LowHealthEnemyDamageBonus"],
                     "dot_debuff": ["Crow Familiar|DotHealthPercent", "Crow Familiar|BulletResistReduction"],
                     "bullet_procs": ["Flight|MagicDamagePerBullet"],
                     "range_poke": ["Assassinate|Range"]},
        "Violet": {"spirit_burst": ["Abstract Landscape|Damage", "Flow State|MaxDamage"],
                   "hard_cc": ["Still Life|StunDuration"],
                   "silence": ["Abstract Landscape|SilenceDuration"],
                   "channel": ["Still Life|AbilityChannelTime"]},
        "Viscous": {"melee": ["Puddle Punch|~Enemies can Parry this attack"],
                    "hard_cc": ["Goo Ball|StunDuration"],
                    "sustain@1": ["The Cube|BonusHealthRegen"],
                    "slow": ["Splatter|SlowPercent", "Puddle Punch|SlowPercent"]},
        "Vyper": {"spirit_burst": ["Petrifying Bola|PetrifyDamage", "Lethal Venom|VenomMaxDamage"],
                  "unlisted_cc": ["Petrifying Bola|PetrifyDuration"],
                  "slow": ["Screwjab Dagger|SlowPercent", "Screwjab Dagger|SlowPercentPerStack"]},
        "Warden": {"sustain": ["Last Stand|HealthStealPctHero"],
                   "hard_cc": ["Binding Word|ImmobilizeDuration", "Binding Word|EscapeTime"],
                   "spirit_burst": ["Binding Word|Damage"],
                   "anti_gun_debuff": ["Alchemical Flask|WeaponPowerDebuff"],
                   "spirit_dot": ["Last Stand|PulseDPS"],
                   "gun_carry": ["Binding Word|T1:Bullet Damage"]},
        "Wraith": {"gun_carry": ["Full Auto|BonusFireRate", "Full Auto|MagicDamagePerBullet"],
                   "unlisted_cc": ["Telekinesis|~Lift an enemy hero into the air", "Telekinesis|AbilityDuration"],
                   "mobility": ["Project Mind|AbilityCastRange"]},
        "Yamato": {"spirit_burst": ["Power Slash|FullChargeDamage"],
                   "sustain@1": ["Crimson Slash|HealFixedHealth", "Shadow Transformation|MaxHealthRegen"],
                   "melee": ["Flying Slash|~melee damage"],
                   "mobility": ["Flying Slash|AbilityCastRange"],
                   "anti_gun_debuff": ["Crimson Slash|FireRateSlow"],
                   "cc_immune": ["Shadow Transformation|~immunity to negative status effects"]},
    },
    # automatic scan (cross-check + fallback for a hero the curated table does not know):
    # ability property -> tag. Kept narrow on purpose; it only has to surface what a patch adds.
    "auto": {
        "hard_cc": ["StunDuration", "SleepDuration", "ImmobilizeDuration", "HexDuration", "PetrifyDuration"],
        "silence": ["SilenceDuration"],
        "sustain": ["HealingFactor", "HealthStealPctHero", "LifeDrainHealthMult", "DamageHealMult", "HealPctVsHeroes",
                    "BulletLifestealPercent", "MaxHealthRegen", "HealingPerSecond", "TotalHealthRegen",
                    "ExternalBonusHealthRegen", "MissingHealthPercentHeal", "HealFixedHealth"],
        "invisibility": ["InvisFadeToDuration"],
        "bullet_procs": ["MagicDamagePerBullet"],
        "summons": ["SummonHealth", "TurretBaseHealth"],
        "channel": ["AbilityChannelTime"],
    },
    "auto_channel_min_s": 2.0,
    # scan hits reviewed and deliberately not tagged (hero, ability, property): reason
    "auto_ignored": {
        ("Calico", "Return to Shadows", "AbilityChannelTime"): "untargetable while it runs: nothing to interrupt",
        ("Pocket", "Barrage", "AbilityChannelTime"): "2s self-cast, too short to answer with an item",
        ("Mo & Krill", "Burrow", "AbilityChannelTime"): "underground, cannot be targeted",
        ("Victor", "Shocking Reanimation", "AbilityChannelTime"): "revive wind-up, not an interruptible channel in the data",
        ("Grey Talon", "Charged Shot", "AbilityChannelTime"): "hold-to-charge marker (9999), not a channel",
        ("Apollo", "Itani Lo Sahn", "AbilityChannelTime"): "hold-to-delay marker (9999), not a channel",
        ("Celeste", "Shining Wonder", "AbilityChannelTime"): "hold-to-delay marker (9999), not a channel",
        ("Deadman Danny", "Chimera Mk1", "AbilityChannelTime"): "jetpack flight time, tagged as flight",
        ("Rem", "Naptime", "AbilityChannelTime"): "1.9s, and its T3 makes Rem unstoppable while channelling",
        ("Drifter", "Bloodscent", "InvisFadeToDuration"): "property present but the ability describes no invisibility",
        ("Apollo", "Flawless Advance", "HealingFactor"): "not a heal in the base kit",
        ("Calico", "Return to Shadows", "MaxHealthRegen"): "upgrade-only",
        ("Haze", "Smoke Bomb", "BulletLifestealPercent"): "T3 upgrade only; research: anti-heal is not a Haze answer",
        ("Lash", "Flog", "HealPctVsHeroes"): "one 65-damage hit every 26s: not heavy sustain",
        ("Abrams", "Infernal Resilience", "HealthStealPctHero"): "covered by Siphon Life / Infernal Resilience regen",
        ("Graves", "Borrowed Decree", "SummonHealth"): "curated under summons",
        ("Solomon", "Rook Battery", "SummonHealth"): "the rooks are a projectile, not a lasting summon",
        ("Viscous", "The Cube", "BonusHealthRegen"): "curated under sustain",
        ("Paradox", "Kinetic Carbine", "MaxSlowDuration"): "0.4s time-stop",
        ("Deadman Danny", "Close The Deal", "StunDuration"): "0.5s after the grab: curated under unlisted_cc",
        ("Wraith", "Full Auto", "MagicDamagePerBullet"): "2 per bullet: evidence for gun_carry, not a proc threat",
    },
}


# ---------------------------------------------------------------------------------------------
# game-file access
def _clean(s):
    s = re.sub(r"<svg.*?</svg>", "", str(s or ""), flags=re.S)
    s = re.sub(r"<[^>]+>", " ", s).replace("&amp;", "&")
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s+([,.;:])", r"\1", s)
    return re.sub(r"([+-])\s+(\d)", r"\1\2", s)


_NUM = re.compile(r"^\s*(-?\d+(?:\.\d+)?)")


def _num(v):
    m = _NUM.match(str(v if v is not None else ""))
    return float(m.group(1)) if m else None


def _fmt_value(prop):
    """'8m' + postfix 'm' -> '8m'; 70 + '%' -> '70%'; 42.0 + 's' -> '42s'."""
    raw = str(prop.get("value")).strip()
    n = _num(raw)
    tail = raw[len(_NUM.match(raw).group(0)):].strip() if n is not None else ""
    txt = (f"{n:g}" if n is not None else raw) + tail
    post = (prop.get("postfix") or "").strip()
    if post and not tail and not txt.endswith(post):
        txt += post
    return txt


def _desc(ability):
    secs = [_clean(s.get("loc_string")) for s in (ability.get("tooltip_details") or {}).get("info_sections") or []
            if s.get("loc_string")]
    return " ".join(x for x in secs if x) or _clean((ability.get("description") or {}).get("desc"))


def hero_kits(raw_items, raw_heroes):
    """-> {hero name: {"id", "abilities": {ability name: raw ability}}} for selectable heroes."""
    by_class = {i.get("class_name"): i for i in raw_items}
    out = {}
    for h in raw_heroes:
        if not (h.get("player_selectable") and not h.get("disabled")):
            continue
        abil = {}
        for slot in ABILITY_SLOTS:
            a = by_class.get((h.get("items") or {}).get(slot))
            if a:
                abil[a["name"]] = a
        out[h["name"]] = {"id": h["id"], "abilities": abil}
    return out


def resolve_evidence(spec, kit):
    """One evidence spec against a hero kit -> (evidence dict, None) or (None, problem)."""
    ab_name, _, ref = spec.partition("|")
    a = kit["abilities"].get(ab_name)
    if a is None:
        return None, f"ability '{ab_name}' not in the kit"
    base = {"ability": ab_name, "ult": a.get("ability_type") == "ultimate"}
    if ref.startswith("~"):
        m = re.search(ref[1:], _desc(a), re.I)
        if not m:
            return None, f"'{ab_name}' description no longer says /{ref[1:]}/"
        return dict(base, text=f"{ab_name}: \"{m.group(0).strip()}\"", short=ab_name), None
    m = re.match(r"T([123]):(.*)", ref)
    if m:
        up = _clean((a.get("description") or {}).get(f"t{m.group(1)}_desc"))
        if not re.search(m.group(2), up, re.I):
            return None, f"'{ab_name}' T{m.group(1)} upgrade no longer says /{m.group(2)}/"
        return dict(base, text=f"{ab_name} T{m.group(1)} upgrade: {up}", short=f"{ab_name} T{m.group(1)}", upgrade=True), None
    p = (a.get("properties") or {}).get(ref)
    if not p or _num(p.get("value")) in (None, 0.0):
        return None, f"'{ab_name}' has no value for {ref}"
    label = p.get("label") or ref
    val = _fmt_value(p)
    return dict(base, text=f"{ab_name}: {label} {val}", short=f"{ab_name} {val}", prop=ref, value=_num(p.get("value"))), None


def _fill(template, item, ability=None):
    """Reason template over raw properties -> (text, None) or (None, problem)."""
    bad = []

    def sub(m):
        key, _, mod = m.group(1).partition("|")
        src = item
        if key.startswith("a."):
            src, key = ability, key[2:]
        p = ((src or {}).get("properties") or {}).get(key)
        if not p or _num(p.get("value")) is None:
            bad.append(key)
            return "?"
        if mod == "abs":
            return f"{abs(_num(p.get('value'))):g}"
        return _fmt_value(dict(p, postfix=""))
    txt = re.sub(r"\{([^{}]+)\}", sub, template)
    return (None, f"missing property {', '.join(bad)}") if bad else (txt, None)


def auto_scan(kit, pol=EXPERT_POLICY):
    """Property-driven threat candidates for one kit -> [(tag, ability, prop, evidence dict)]."""
    out = []
    for name, a in kit["abilities"].items():
        for tag, props in pol["auto"].items():
            for pk in props:
                p = (a.get("properties") or {}).get(pk)
                v = _num((p or {}).get("value"))
                if not v or v <= 0:
                    continue
                if pk == "AbilityChannelTime" and v < pol["auto_channel_min_s"]:
                    continue
                ev, _ = resolve_evidence(f"{name}|{pk}", kit)
                if ev:
                    out.append((tag, name, pk, ev))
    return out


# ---------------------------------------------------------------------------------------------
# table generation (pure)
def build_table(raw_items, raw_heroes, game_build=None, pol=EXPERT_POLICY, is_shop_item=None, generated=None):
    """Raw assets -> the expert table (dict, JSON-serialisable, deterministic)."""
    if is_shop_item is None:
        from .buildplan import is_normal_item as is_shop_item
    shop = {i["name"]: i for i in raw_items if is_shop_item(i)}
    kits = hero_kits(raw_items, raw_heroes)
    problems, unreviewed = [], []

    def item_row(name):
        i = shop[name]
        return {"item": name, "item_id": i["id"], "slot": i["item_slot_type"], "tier": i["item_tier"], "cost": i["cost"]}

    def answers_for(tag):
        t = pol["tags"][tag]
        return pol["tags"][t["same_as"]]["answers"] if t.get("same_as") else t["answers"]

    tags_out = {}
    for tag, t in sorted(pol["tags"].items()):
        rows = []
        for ans in answers_for(tag):
            name, prio, main, tmpl = ans[:4]
            opt = ans[4] if len(ans) > 4 else {}
            if name not in shop:
                problems.append({"where": f"tag {tag}", "problem": f"item '{name}' is not in the shop of this build"})
                continue
            why, bad = _fill(tmpl, shop[name])
            if bad:
                problems.append({"where": f"tag {tag} / {name}", "problem": bad})
                continue
            rows.append(dict(item_row(name), prio=prio, main=main, why=why, confidence=opt.get("conf", "H"),
                             **({"min": opt["min"]} if "min" in opt else {})))
        tags_out[tag] = {"desc": t["desc"], "answers": rows, **({"advice": t["advice"]} if t.get("advice") else {})}

    heroes_out = {}
    for hero in sorted(kits):
        kit = kits[hero]
        curated = pol["heroes"].get(hero)
        tag_rows = []
        if curated is None:
            grouped = {}
            for tag, _ab, _pk, ev in auto_scan(kit, pol):
                grouped.setdefault(tag, []).append(ev)
            for tag in sorted(grouped):
                tag_rows.append({"tag": tag, "basis": "auto", "evidence": grouped[tag]})
            problems.append({"where": hero, "problem": "hero not in the curated table: automatic tags only"})
        else:
            for key, specs in curated.items():
                tag, _, cap = key.partition("@")
                evs = []
                for spec in specs:
                    ev, bad = resolve_evidence(spec, kit)
                    if bad:
                        problems.append({"where": f"{hero} / {tag}", "problem": bad})
                    else:
                        evs.append(ev)
                if evs:
                    tag_rows.append({"tag": tag, "basis": "curated", "evidence": evs,
                                     **({"prio_cap": int(cap)} if cap else {})})
                else:
                    problems.append({"where": f"{hero} / {tag}", "problem": "no evidence left in this build: tag dropped"})
            have = {(r["tag"], e["ability"], e.get("prop")) for r in tag_rows for e in r["evidence"]}
            have_ab = {(r["tag"], e["ability"]) for r in tag_rows for e in r["evidence"]}
            for tag, ab, pk, ev in auto_scan(kit, pol):
                near = {tag} | ({"lockdown_ult", "unlisted_cc", "fear_ult", "silence"} if tag == "hard_cc" else set()) \
                | ({"ally_heal"} if tag == "sustain" else set())
                if (tag, ab, pk) in have or any((t2, ab) in have_ab for t2 in near):
                    continue
                if (hero, ab, pk) in pol["auto_ignored"]:
                    continue
                unreviewed.append({"hero": hero, "tag": tag, "evidence": ev["text"]})
        counters = []
        for rank, row in enumerate(tag_rows):
            first = row["evidence"][0]
            lead_val = next((e["value"] for e in row["evidence"] if e.get("value") is not None), None)
            cap = min(row.get("prio_cap", 3), pol["tags"][row["tag"]].get("prio_cap", 3))
            for ans in tags_out[row["tag"]]["answers"]:
                if "min" in ans and (lead_val is None or lead_val < ans["min"]):
                    continue
                counters.append({**{k: ans[k] for k in ("item", "item_id", "slot", "tier", "cost", "main", "confidence")},
                                 "prio": min(ans["prio"], cap),
                                 "tag": row["tag"], "rank": rank, "vs": first["short"], "evidence": first["text"],
                                 "why": ans["why"], "ult": first["ult"]})
        for sp in pol["specific"].get(hero, []):
            name, spec, prio, main, tmpl = sp[:5]
            opt = sp[5] if len(sp) > 5 else {}
            ev, bad = resolve_evidence(spec, kit)
            if name not in shop:
                bad = f"item '{name}' is not in the shop of this build"
            why = None
            if not bad:
                why, bad = _fill(tmpl, shop[name], kit["abilities"][ev["ability"]])
            if bad:
                problems.append({"where": f"{hero} / specific {name}", "problem": bad})
                continue
            counters.append(dict(item_row(name), prio=prio, main=main, confidence=opt.get("conf", "H"),
                                 tag="specific", rank=-1, vs=ev["short"], evidence=ev["text"], why=why, ult=ev["ult"]))
        counters.sort(key=lambda c: (-c["prio"], c["rank"], c["cost"], c["item"]))
        heroes_out[hero] = {"id": kit["id"], "tags": tag_rows, "counters": counters,
                            "advice": [f"{tags_out[r['tag']]['desc']} ({r['evidence'][0]['text']}): {tags_out[r['tag']]['advice']}"
                                       for r in tag_rows if tags_out[r["tag"]].get("advice")]}
    for hero in sorted(set(pol["heroes"]) - set(kits)):
        problems.append({"where": hero, "problem": "curated hero is not a selectable hero in this build"})
    return {"schema": SCHEMA, "version": "expert-" + pol["version"], "game_build": game_build,
            "generated": generated, "source": "data/raw assets_heroes.json + assets_items.json (game files via api.deadlock-api.com)",
            "basis": "curated threat tags per hero; every number is read from the game files of this build",
            "tags": tags_out, "heroes": heroes_out, "problems": problems, "unreviewed": unreviewed}


def generate(raw_dir=RAW, pol=EXPERT_POLICY, generated=None):
    raw_dir = Path(raw_dir)
    items = json.loads((raw_dir / "assets_items.json").read_text())
    heroes = json.loads((raw_dir / "assets_heroes.json").read_text())
    build = None
    try:
        vs = json.loads((raw_dir / "client_versions.json").read_text())
        build = max(int(v) for v in vs) if vs else None
    except (OSError, ValueError, TypeError):
        pass
    return build_table(items, heroes, build, pol, generated=generated)


_CACHE = {}


def load_table(paths=(RESEARCH_OUT, PACKAGED_OUT)):
    """The generated table, or None when no copy is readable (teamintel then runs without the layer)."""
    key = tuple(str(p) for p in paths)
    if key not in _CACHE:
        tab = None
        for p in paths:
            try:
                tab = json.loads(Path(p).read_text())
                if tab.get("schema") == SCHEMA:
                    break
                tab = None
            except (OSError, ValueError):
                continue
        _CACHE[key] = tab
    return _CACHE[key]


# ---------------------------------------------------------------------------------------------
# runtime: table -> proposals (pure)
def proposals(table, facts, enemies, main_cat, laners=(), threat=None, harmful=None, pol=EXPERT_POLICY):
    """enemies: [(enemy_id, name)] in display order. threat: {enemy_id: 0 | 1 (below-average matchup) |
    2 (reliably)}. harmful: {(item_id, enemy_id): reason} from the data gate / research avoid list.
    -> (props {item_id: [("expert", detail, 0.0)]}, meta {item_id: {"score", "short", "targets"}},
        per_enemy [dict], notes [str]). score = sum over enemies of weight x priority; short = label of the
        heaviest reason; targets = enemy names the item answers (harmful ones already removed)."""
    props, meta, per_enemy, notes = {}, {}, [], []
    if not table:
        return props, meta, per_enemy, ["expert counter table missing: run tools/expert_counters.py"]
    items = facts.get("items") or {}
    build = facts.get("client_version")
    if build is not None and table.get("game_build") not in (None, build):
        notes.append(f"expert counters are from build {table.get('game_build')} (game data is {build}): "
                     "regenerate with tools/expert_counters.py")
    laners, threat, harmful = set(laners or ()), threat or {}, harmful or {}
    for eid, name in enemies:
        row = (table.get("heroes") or {}).get(name)
        entry = {"enemy": name, "enemy_id": eid, "laner": eid in laners, "tags": [], "picks": [], "dropped": [],
                 "advice": list((row or {}).get("advice", []))}
        per_enemy.append(entry)
        if not row:
            entry["note"] = "no expert entry for this hero"
            continue
        entry["tags"] = [(t["tag"], t["evidence"][0]["text"]) for t in row["tags"]]
        w = pol["laner_weight"] if eid in laners else {1: pol["threat_weight"], 2: pol["clear_threat_weight"]}.get(threat.get(eid), 1.0)
        best = {}
        for c in row["counters"]:
            it = items.get(str(c["item_id"]))
            if not it or it["name"] != c["item"]:
                entry["dropped"].append((c["item"], "not in the current item data", "", c["item_id"]))
                continue
            if c["main"] and c["main"] != main_cat:
                continue                                    # needs the other damage type to work
            cur = best.get(c["item_id"])
            if cur is None or c["prio"] > cur["prio"]:
                best[c["item_id"]] = c
        ranked = sorted(best.values(), key=lambda c: (-c["prio"], c["rank"], c["slot"] not in (main_cat, "vitality"),
                                                      c["cost"], c["item"]))
        usable, seen_ah = [], False
        for c in ranked:
            why = harmful.get((c["item_id"], eid))
            if why:
                entry["dropped"].append((c["item"], why, f"vs {name}: {c['evidence']} -> {c['why']}", c["item_id"]))
                continue
            ah = "anti_heal" in (items[str(c["item_id"])].get("counter") or {})
            if ah and seen_ah:
                continue                                    # one anti-heal per team: one candidate per enemy
            seen_ah = seen_ah or ah
            usable.append(c)
        limit = pol["per_laner"] if eid in laners else pol["per_enemy"]
        keep = []
        for c in usable:                                    # first one answer per threat ...
            if len(keep) < limit and c["tag"] not in {k["tag"] for k in keep}:
                keep.append(c)
        for c in usable:                                    # ... then fill what is left
            if len(keep) < limit and c not in keep:
                keep.append(c)
        for c in keep:
            conf = "" if c["confidence"] == "H" else " [unverified mechanism]"
            detail = f"vs {name}: {c['evidence']} -> {c['why']}{conf}"
            props.setdefault(c["item_id"], []).append(("expert", detail, 0.0))
            m = meta.setdefault(c["item_id"], {"score": 0.0, "short": None, "best": -1.0, "targets": set()})
            m["score"] += w * c["prio"]
            m["targets"].add(name)
            if w * c["prio"] > m["best"]:
                m["best"], m["short"] = w * c["prio"], f"{name} {c['vs']}"
            entry["picks"].append({"item": c["item"], "item_id": c["item_id"], "tag": c["tag"], "vs": c["vs"],
                                   "short": f"{name} {c['vs']}", "detail": detail, "prio": c["prio"],
                                   "confidence": c["confidence"]})
    return props, meta, per_enemy, notes
