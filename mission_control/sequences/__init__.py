"""Sequence registry — loads all sequence definitions and exports SEQUENCES dict.

Sequences are brand-scoped: each definition may carry a "brand" key
("gravelgod" | "roadielabs" | "xcskilabs"); absent means "gravelgod" (back-compat with
pre-multi-brand definitions). Enrollment filters on (trigger, brand) so a
Roadie Labs lead never receives Gravel God copy and vice versa.
"""
from __future__ import annotations

from mission_control.sequences.welcome import SEQUENCE as welcome
from mission_control.sequences.nurture import SEQUENCE as nurture
from mission_control.sequences.race_specific import SEQUENCE as race_specific
from mission_control.sequences.post_purchase import SEQUENCE as post_purchase
from mission_control.sequences.win_back import SEQUENCE as win_back
from mission_control.sequences.road_welcome import SEQUENCE as road_welcome
from mission_control.sequences.road_nurture import SEQUENCE as road_nurture
from mission_control.sequences.road_race_specific import SEQUENCE as road_race_specific
from mission_control.sequences.road_post_purchase import SEQUENCE as road_post_purchase
from mission_control.sequences.race_countdown import GG_8, GG_16, RL_8, RL_16, XC_8, XC_16
from mission_control.sequences.race_debrief import GG_DEBRIEF, RL_DEBRIEF, XC_DEBRIEF
from mission_control.sequences.xc_welcome import SEQUENCE as xc_welcome
from mission_control.sequences.xc_win_back import SEQUENCE as xc_win_back
from mission_control.sequences.kit_delivery import (
    GG as kit_delivery,
    ROAD as road_kit_delivery,
    XC as xc_kit_delivery,
)
from mission_control.sequences.xc_nurture import SEQUENCE as xc_nurture
from mission_control.sequences.race_watch import SEQUENCE as race_watch
from mission_control.sequences.athlete_exit import (
    GG as athlete_exit,
    ROAD as road_athlete_exit,
    XC as xc_athlete_exit,
)
from mission_control.sequences.plan_debrief import GG as plan_debrief, ROAD as road_plan_debrief
from mission_control.sequences.planner_result import (
    GG as planner_result,
    ROAD as road_planner_result,
    XC as xc_planner_result,
)
from mission_control.sequences.goal_2027 import (
    GG as goal_2027,
    ROAD as road_goal_2027,
    XC as xc_goal_2027,
    ATHLETE_REVIEW as athlete_review,
)

DEFAULT_BRAND = "gravelgod"

SEQUENCES: dict[str, dict] = {
    welcome["id"]: welcome,
    nurture["id"]: nurture,
    race_specific["id"]: race_specific,
    post_purchase["id"]: post_purchase,
    win_back["id"]: win_back,
    road_welcome["id"]: road_welcome,
    road_nurture["id"]: road_nurture,
    road_race_specific["id"]: road_race_specific,
    road_post_purchase["id"]: road_post_purchase,
    GG_16["id"]: GG_16,
    GG_8["id"]: GG_8,
    RL_16["id"]: RL_16,
    RL_8["id"]: RL_8,
    GG_DEBRIEF["id"]: GG_DEBRIEF,
    RL_DEBRIEF["id"]: RL_DEBRIEF,
    xc_welcome["id"]: xc_welcome,
    xc_win_back["id"]: xc_win_back,
    kit_delivery["id"]: kit_delivery,
    goal_2027["id"]: goal_2027,
    road_goal_2027["id"]: road_goal_2027,
    xc_goal_2027["id"]: xc_goal_2027,
    athlete_review["id"]: athlete_review,
    road_kit_delivery["id"]: road_kit_delivery,
    xc_kit_delivery["id"]: xc_kit_delivery,
    xc_nurture["id"]: xc_nurture,
    XC_16["id"]: XC_16,
    XC_8["id"]: XC_8,
    XC_DEBRIEF["id"]: XC_DEBRIEF,
    race_watch["id"]: race_watch,
    athlete_exit["id"]: athlete_exit,
    road_athlete_exit["id"]: road_athlete_exit,
    xc_athlete_exit["id"]: xc_athlete_exit,
    plan_debrief["id"]: plan_debrief,
    road_plan_debrief["id"]: road_plan_debrief,
    planner_result["id"]: planner_result,
    road_planner_result["id"]: road_planner_result,
    xc_planner_result["id"]: xc_planner_result,
}


def sequence_brand(seq: dict) -> str:
    """Brand a sequence belongs to (absent key = gravelgod)."""
    return seq.get("brand", DEFAULT_BRAND)


def get_sequence(sequence_id: str) -> dict | None:
    """Get a sequence definition by ID."""
    return SEQUENCES.get(sequence_id)


def get_active_sequences() -> list[dict]:
    """Get all active sequence definitions."""
    return [s for s in SEQUENCES.values() if s.get("active")]


def get_sequences_for_trigger(trigger: str, brand: str = DEFAULT_BRAND) -> list[dict]:
    """Get all active sequences matching a trigger for one brand."""
    return [
        s for s in SEQUENCES.values()
        if s.get("active") and s.get("trigger") == trigger and sequence_brand(s) == brand
    ]
