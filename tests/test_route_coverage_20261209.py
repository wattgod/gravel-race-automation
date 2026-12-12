"""Organizer routes added for the finish-time simulator (Dec 9 2026).

Each route is linked from the organizer's page (or the official UCI Gravel
World Series race page) or owned by the organizer's own RideWithGPS account,
and is within 10% of the profile distance. Each must stay cited, and its
cached geometry must describe the same route id the profile carries.
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RACE_DATA = ROOT / "race-data"
GEOMETRY_DIR = ROOT / "data" / "route-geometry"

VERIFIED_ROUTES = {
    "back-forty-highlander": "47998042",
    "pickerel-buck40": "41796259",
    "total-tomahawk-terrain": "14841115",
    "graean-cymru": "47075749",
    "gravel-weekend-tukums": "58010834",
    "safari-gravel-race": "51216979",
    "le-grand-du-nord": "48907248",
    "heck-of-the-north": "49182899",
    "forbidden-gravel": "56783601",
    "west-coast-slugger": "57461604",
}

# Past editions added with a dated organizer or official-results source.
DATED_EDITIONS = {
    "114-gravel-race": "2026-03-28",
    "berryman-epic": "2025-10-18",
    "hibernator": "2026-10-03",
    "kalona-horseshoe": "2026-05-09",
    "silver-city-century": "2026-05-23",
    "thunder-bay-thriller": "2026-08-29",
    "uncle-johns-gravel-race": "2026-09-13",
    "wild-horse-gravel": "2026-05-16",
    "total-tomahawk-terrain": "2026-06-20",
    "gravel-of-marathon": "2026-11-15",
    "marys-mayhem": "2026-10-30",
    "dusty-gravel-series-andenne": "2026-04-11",
    "the-insayner": "2026-06-13",
}


def _race(slug):
    return json.loads((RACE_DATA / f"{slug}.json").read_text(encoding="utf-8"))["race"]


def test_verified_routes_are_on_the_profiles():
    for slug, route_id in VERIFIED_ROUTES.items():
        course = _race(slug)["course_description"]
        assert str(course["ridewithgps_id"]) == route_id, slug
        assert course.get("ridewithgps_name"), slug


def test_every_verified_route_is_cited():
    for slug, route_id in VERIFIED_ROUTES.items():
        urls = {c.get("url") for c in _race(slug)["citations"] if isinstance(c, dict)}
        assert f"https://ridewithgps.com/routes/{route_id}" in urls, slug


def test_every_verified_route_has_matching_geometry():
    for slug, route_id in VERIFIED_ROUTES.items():
        geo = json.loads((GEOMETRY_DIR / f"{slug}.json").read_text(encoding="utf-8"))
        assert str(geo["ridewithgps_id"]) == route_id, slug
        assert geo["path_d"].startswith("M"), slug


def test_dated_editions_carry_their_source():
    for slug, day in DATED_EDITIONS.items():
        entry = next(e for e in _race(slug)["editions"] if e.get("date") == day)
        assert entry["source"].startswith("https://"), slug
