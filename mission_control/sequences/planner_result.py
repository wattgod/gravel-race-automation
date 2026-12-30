"""The planner result a visitor asked for, one email per request.

Not a drip. services/planner_result.py sends it inside the web request, so the
page can say "Sent" only when it was; the 15-minute job never touches these
rows. The definitions live here so the sends, replies and dashboards resolve to
a brand and a name like every other email.

active False: the copy is waiting for Matti's read. While it is, only our own
shared mailbox can receive one (see planner_result.is_own_mailbox).
"""


def _definition(seq_id: str, name: str, brand: str, template: str) -> dict:
    return {
        "id": seq_id,
        "name": f"Planner Result ({name})",
        "brand": brand,
        "description": "The visitor's own planner result, sent the moment they ask for it.",
        "trigger": "planner_result",
        "active": False,
        "variants": {"A": {"weight": 100, "name": "Result", "steps": [
            {"delay_days": 0, "template": template, "subject": "your {race_name} time"},
        ]}},
    }


GG = _definition("gg_planner_result_v1", "Gravel God", "gravelgod", "planner_result")
ROAD = _definition("road_planner_result_v1", "Roadie Labs", "roadielabs", "road_planner_result")
XC = _definition("xc_planner_result_v1", "XC Ski Labs", "xcskilabs", "xc_planner_result")

BY_BRAND = {s["brand"]: s for s in (GG, ROAD, XC)}
