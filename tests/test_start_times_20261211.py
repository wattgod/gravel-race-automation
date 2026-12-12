"""Organizer-published start times added 2026-12-11 for races the planner build had no start time for.

The planner build (wattgod/bbs-race-dataset, races_pub/make_batch3_config.cjs) reads vitals.start_time and takes it
only when it leads with one clock time, or when every clock time carries a distance in parentheses ("8:00 AM (103 mi)").
"Morning start" gives no course file. These tests keep the researched values in a form the build can read.
"""
import json
import re
from pathlib import Path

import pytest

RACE_DATA = Path(__file__).resolve().parent.parent / "race-data"

# slug -> (vitals.start_time, where the organizer prints it)
START_TIMES = {
    "back-forty-highlander": ("9:00 AM (EPIC 115 km, 2023 schedule)",
                              "https://gravelcup.com/gravel-cup-events/back-forty-highlander"),
    "hibernator": ("8:00 AM CT (61- and 103-mile routes; the 31-mile route starts an hour later)",
                   "https://www.bikereg.com/76638"),
    "heck-of-the-north": ("8:00 AM (100-mile gun time, 2027 schedule)",
                          "https://www.heckofthenorth.com/heck-schedule"),
    "le-grand-du-nord": ("8:00 AM (110-mile gun time, 2027 schedule)",
                         "https://www.heckofthenorth.com/legrand-schedule"),
    "pickerel-buck40": ("7:00 AM (group departure June 7, 2026; or ride it any day in June)",
                        "https://www.ironbull.org/pickerel-buck40"),
    "west-coast-slugger": ("9:30 AM (mass start, 2027 schedule)",
                           "https://www.bcgravelseries.com/westcoastslugger"),
    "forbidden-gravel": ("9:30 AM (mass start, 2027 schedule)",
                         "https://www.bcgravelseries.com/forbiddengravel"),
}

CLOCK = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*([aApP]\.?[mM]\b\.?)")
PER_DISTANCE = re.compile(r"\d{1,2}(?::\d{2})?\s*[aApP]\.?[mM]\b\.?\s*\(\d+(?:\.\d+)?\s*(?:mi|miles?|km|k)\b[^)]*\)", re.I)
BANNED = re.compile(r"\b(tbd|tba|approx|approximately|pending|estimated|tentative|varies|subject to change)\b", re.I)


def race(slug):
    return json.loads((RACE_DATA / f"{slug}.json").read_text(encoding="utf-8"))["race"]


@pytest.mark.parametrize("slug", sorted(START_TIMES))
def test_start_time_is_the_researched_value(slug):
    assert race(slug)["vitals"]["start_time"] == START_TIMES[slug][0]


@pytest.mark.parametrize("slug", sorted(START_TIMES))
def test_start_time_reads_as_one_clock_time_or_a_per_distance_list(slug):
    text = re.sub(r"^\s*20\d\d:\s*", "", race(slug)["vitals"]["start_time"])
    assert not BANNED.search(text), "the build drops a start time with a qualifier"
    times = CLOCK.findall(text)
    assert times, "no clock time"
    if len(times) > 1:
        assert len(PER_DISTANCE.findall(text)) == len(times), "every clock time needs a distance"
    else:
        assert CLOCK.match(text), "the clock time must lead"
        assert len(re.findall(r"\d{1,2}:\d{2}", text)) <= 1, "a second clock-like time hides the start"


def test_le_grand_du_nord_2027_date_is_the_organizers():
    assert race("le-grand-du-nord")["vitals"]["date_specific"].startswith("2027: May 29")


def test_pickerel_date_is_the_2026_group_start():
    assert race("pickerel-buck40")["vitals"]["date_specific"] == "2026: June 7"


def test_forbidden_gravel_2026_edition_is_dated_from_results():
    ed = [e for e in race("forbidden-gravel")["editions"] if e["year"] == 2026]
    assert ed and ed[0]["date"] == "2026-09-20"
    assert ed[0]["source"] == "https://www.webscorer.com/race?raceid=448549"
