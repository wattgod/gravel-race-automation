"""XC Ski Labs nurture — prep-kit leads.

Variant A (Nov 2026): one check-in on the kit, day 2 (kept at weight 0 for
in-flight enrollments).
Variant B (Dec 2026): full Endure Labs XC Ski diagnostic track now that Endure
supports Classic/Skate onboarding and the 14-day full-access trial
(wattgod/endurelabs#6672). Steps 2–4 require a server-derived {endure_plan_url}
and an upcoming published race date.
"""

_STEPS = [
    {"delay_days": 2, "template": "xc_prep_checkin", "subject": "did the prep kit cover it?"},
]

_STEPS_DIAGNOSTIC = [
    {"delay_days": 2, "template": "xc_prep_checkin", "subject": "did the prep kit cover it?"},
    {"delay_days": 4, "template": "xc_diag_system", "subject": "why {race_name} gets decided in December",
     "race_premise": "upcoming", "requires": "endure_plan_url"},
    {"delay_days": 7, "template": "xc_diag_fueling", "subject": "klister will not save an empty tank at km 44",
     "race_premise": "upcoming", "requires": "endure_plan_url"},
    {"delay_days": 10, "template": "xc_diag_boundaries", "subject": "what Endure Labs does not do",
     "race_premise": "upcoming", "requires": "endure_plan_url"},
    {"delay_days": 12, "template": "xc_kit_worry", "subject": "the part that worries you"},
]

SEQUENCE = {
    "id": "xc_nurture_v1",
    "name": "XC Lead Nurture",
    "brand": "xcskilabs",
    "description": "XC prep-kit leads — check-in, connected-system Endure XC diagnostic track, closing question (B 100%; A in flight).",
    "trigger": "prep_kit_download",
    "active": True,
    "variants": {
        "A": {"weight": 0, "name": "Friend register (retired, in-flight only)", "steps": _STEPS},
        "B": {"weight": 100, "name": "Diagnostic Endure XC track", "steps": _STEPS_DIAGNOSTIC},
    },
}
