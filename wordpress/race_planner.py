"""Public finish-time planner on race pages.

A race page gets the planner only when ``data/planner/status.json`` marks the
race ``eligible`` or ``flagged`` and its public course exists in
``data/planner/courses/``. Both come from ``scripts/import_planner_bundles.py``,
which reads the planner research workspace's eligibility check. A held race,
or one with no course, gets nothing: the page is unchanged. No race list is
hard-coded here.

The page runs the frozen planner engine (``wordpress/planner/engine7.js``,
byte-identical copy) in a Web Worker, so its globals never meet the page's
scripts. Everything visible is built with ``textContent``/``createElement``.

What the page says (LAUNCH_DECISIONS, 2026-11-12):
- an *estimate* of riding time, shown as a range, with no accuracy figure;
- weather labelled as a past race day's weather, never a forecast;
- the course edition next to the result;
- the effort default (level-and-duration curves) shown as an editable value;
- improvement rows one at a time, never summed; Fitness size chosen by the rider;
- the plan button links to the race’s training offer.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

from brand_tokens import SITE_BASE_URL, get_font_face_css, get_tokens_css
import plan_offer
from course_dossier import PRICE_RATE
from endure_offer import ENDURE_PRIMARY_RACES, ENDURE_RACE_CTA, endure_plan_url, endure_signup_url

REPO = Path(__file__).resolve().parent.parent
PLANNER_DIR = REPO / "data" / "planner"
STATUS_PATH = PLANNER_DIR / "status.json"
COURSES_DIR = PLANNER_DIR / "courses"
GEAR_PATH = PLANNER_DIR / "gear.json"
JS_DIR = Path(__file__).resolve().parent / "planner"
ENGINE_JS = JS_DIR / "engine7.js"
CORE_JS = JS_DIR / "gg-planner-core.js"
WORKER_JS = JS_DIR / "gg-planner-worker.js"
UI_JS = JS_DIR / "gg-planner.js"
OUTLOOK_JS = JS_DIR / "gg-finish-outlook.js"
OUTLOOK_CSS = JS_DIR / "gg-finish-outlook.css"
OUTLOOK_TEMPLATE = JS_DIR / "gg-finish-outlook.html"
# The finish-time simulator runs above the profile on every race whose course passes the
# checks in build_finish_outlook (published route edition, effort model not flagged).
# The embeddable copy, used off the race page, is still Unbound only.
EMBED_RACES = frozenset({"unbound-200"})

ASSET_DIR = "planner"            # under the race output's assets/
ASSET_URL = "/race/assets/planner"
SHOWN = ("eligible", "flagged")
PLAN_URL = f"{SITE_BASE_URL}/questionnaire/"
EVENT_RESULT = "planner_result_shown"
EVENT_CTA = "plan_cta_click"

# Base map for the planner's Replay panel: Leaflet (pinned to 1.9.4 with SRI)
# over keyless OpenTopoMap tiles for terrain and hill shading. Only the library
# and the tiles load from other sites; no key or token is involved.
# Emails a rider their own result (docs/specs/planner-result-email.md).
LEAD_WORKER_URL = "https://fueling-lead-intake.gravelgodcoaching.workers.dev"
PLANNER_MAP = {
    "js": "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js",
    "js_sri": "sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=",
    "css": "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css",
    "css_sri": "sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=",
    "tiles": "https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png",
    "attribution": 'Map data: &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors, <a href="http://viewfinderpanoramas.org">SRTM</a> | Map style: &copy; <a href="https://opentopomap.org">OpenTopoMap</a> (<a href="https://creativecommons.org/licenses/by-sa/3.0/">CC-BY-SA</a>)',
    "prefix": '<a href="https://leafletjs.com">Leaflet</a>',
    "credit": "Map data © OpenStreetMap contributors, SRTM | Map style © OpenTopoMap (CC-BY-SA)",
    "max_zoom": 17,
}

_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

# Research the planner's notes rest on. They are appended to the race page's
# own numbered source list, after the race's citations, so every [n] in the
# planner resolves to item n of that one list. A source with no checked link
# is listed without one.
PLANNER_SOURCES = (
    ("bands", "Allen and Coggan FTP ratings in W/kg, as printed in the Garmin Edge 530 owner's manual",
     "https://www8.garmin.com/manuals/webhelp/edge530/EN-US/GUID-1F58FA8E-09FF-4E51-B9B4-C4B83ED1D6CE.html"),
    ("group", "Broker JP, Kyle CR, Burke ER. Med Sci Sports Exerc. 1999;31:1677. PMID 10589873",
     "https://pubmed.ncbi.nlm.nih.gov/10589873/"),
    ("gut", "Smith JW, Pascoe DD, Passe DH, Ruby BC, Stewart LK, Baker LB, Zachwieja JJ. Med Sci Sports Exerc. 2013;45(2):336-41. PMID 22968309",
     "https://pubmed.ncbi.nlm.nih.gov/22968309/"),
    ("heat_gain", "Racinais S, et al. Med Sci Sports Exerc. 2015;47:601. PMC4342312",
     "https://pmc.ncbi.nlm.nih.gov/articles/PMC4342312/"),
    ("heat_loss", "Peiffer JJ, Abbiss CR. Int J Sports Physiol Perform. 2011;6:208. PMID 21725106",
     "https://pubmed.ncbi.nlm.nih.gov/21725106/"),
    ("position", "Defraeye T, Blocken B, Koninckx E, Hespel P, Carmeliet J. Aerodynamic study of different cyclist positions: CFD analysis and full-scale wind-tunnel tests. J Biomech. 2010;43(7):1262-1268",
     None),
)


def _esc(text) -> str:
    return html.escape(str(text), quote=True)


def _safe_json(obj) -> str:
    """JSON safe inside a <script> element: no </script>, no <!--."""
    return (json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


@lru_cache(maxsize=1)
def _status() -> dict:
    if not STATUS_PATH.exists():
        return {}
    return json.loads(STATUS_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _gear() -> dict | None:
    return json.loads(GEAR_PATH.read_text(encoding="utf-8")) if GEAR_PATH.exists() else None


def duration_brackets() -> list:
    """GGC's fuelling brackets, read from pipeline/nutrition.py (the one source)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("ggc_nutrition", REPO / "pipeline" / "nutrition.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return [list(b) for b in mod.DURATION_BRACKETS]


def _hashed(path: Path) -> str:
    data = path.read_bytes()
    return f"{path.stem}.{hashlib.md5(data).hexdigest()[:8]}{path.suffix}"


def course_path(slug: str) -> Path:
    return COURSES_DIR / f"{slug}.json"


def planner_status(slug: str) -> dict | None:
    """The race's imported status entry, or None when it has none."""
    if not isinstance(slug, str) or not _SLUG.fullmatch(slug):
        return None
    return (_status().get("races") or {}).get(slug)


def planner_shown(slug: str) -> bool:
    entry = planner_status(slug)
    return bool(entry and entry.get("status") in SHOWN and course_path(slug).exists() and _gear())


def asset_names() -> dict:
    """Content-hashed file names, computed without writing anything."""
    return {
        "engine": _hashed(ENGINE_JS),
        "core": _hashed(CORE_JS),
        "worker": _hashed(WORKER_JS),
        "ui": _hashed(UI_JS),
    }


def _css_name() -> str:
    css = get_race_planner_css().encode()
    return f"gg-planner.{hashlib.md5(css).hexdigest()[:8]}.css"


def planner_head_tags(inline: bool = False) -> str:
    """Planner styles, only on pages that carry the planner. Inline when the
    page is built without external assets (tests, single-file previews)."""
    if inline:
        return f"<style>{get_race_planner_css()}</style>"
    return f'<link rel="stylesheet" href="{ASSET_URL}/{_css_name()}">'


def outlook_head_tags(inline: bool = False) -> str:
    style = (f"<style>{OUTLOOK_CSS.read_text()}</style>" if inline
             else f'<link rel="stylesheet" href="{ASSET_URL}/{_hashed(OUTLOOK_CSS)}">')
    return f'{style}<script defer src="{ASSET_URL}/{_hashed(OUTLOOK_JS)}"></script>'


def build_finish_outlook(config: dict | None, *, embedded: bool = False) -> str:
    if not config or not re.fullmatch(r"\d{4} route", config["edition_short"]):
        return ""
    runtime = {key: config[key] for key in (
        "course_url", "engine_url", "core_url", "worker_url", "visitor_sets_effort", "brackets"
    )}
    runtime.update(bike_kg=next(b["kg"] for b in config["bikes"] if b["id"] == "all_round_carbon"),
                   bottle_kg=config["bottles"][config["bottle_default"]]["kg"],
                   bottles=2, hours="7-10", group="some")
    signup = ""
    if not embedded and config["offer"]:
        params = urlencode({
            "race": config["slug"],
            "race_name": config["race"],
            "utm_source": "gravel-god",
            "utm_medium": "race-page",
            "utm_campaign": "endure_plan",
        })
        href = config.get("outlook_signup") or "https://endurelabs.app/sign-up?" + params
        disc = _esc(config.get("discipline") or "gravel")
        signup = f'<a class="gg-sim-signup" href="{_esc(href)}" data-ga="endure_plan_click" data-ga-surface="race-page" data-ga-race="{_esc(config["slug"])}" data-ga-discipline="{disc}">{ENDURE_RACE_CTA}</a>'
    return OUTLOOK_TEMPLATE.read_text().format(
        config=json.dumps(runtime, separators=(",", ":")).replace("<", r"\u003c"),
        edition=_esc(config["edition_short"]), race=_esc(config["race"]),
        target=_esc(config["target_line"]), weather=_esc(config["weather_line"]), signup=signup,
        effort_field=EFFORT_FIELD if config["visitor_sets_effort"] else "",
        planner_href=f'/race/{config["slug"]}/#finish-time' if embedded else "#finish-time",
    )


def write_finish_outlook_embed(output_dir: Path, rd: dict) -> None:
    if rd["slug"] not in EMBED_RACES:
        return
    config = planner_config(rd, False)
    widget = build_finish_outlook(config, embedded=True)
    if not widget:
        return
    target = output_dir / "assets" / ASSET_DIR / f'finish-{rd["slug"]}.html'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; style-src 'self' 'unsafe-inline'; form-action 'none'; object-src 'none'; base-uri 'none'">
<title>{_esc(config["race"])} finish-time simulator</title>
<style>{get_tokens_css()}{get_font_face_css()}</style>
{outlook_head_tags()}
</head>
<body class="gg-sim-embed">{widget}</body>
</html>''', encoding="utf-8")


def write_planner_assets(output_dir: Path, slugs) -> list[str]:
    """Write the planner's files for the races being generated into
    ``<output>/assets/planner/``, content-hashed: the shared scripts and
    stylesheet plus each shown race's course. Nothing is written when none of
    ``slugs`` shows the planner, so other pages' output is unchanged. Only
    older hashes of the files written here are removed; other races' courses
    in a shared output folder are left alone. Returns the written names."""
    shown = [s for s in slugs if planner_shown(s)]
    if not shown:
        return []
    dst = Path(output_dir) / "assets" / ASSET_DIR
    dst.mkdir(parents=True, exist_ok=True)
    files = {_hashed(src): src.read_bytes() for src in (ENGINE_JS, CORE_JS, WORKER_JS, UI_JS)}
    files.update({_hashed(course_path(s)): course_path(s).read_bytes() for s in shown})
    files[_css_name()] = get_race_planner_css().encode("utf-8")
    files.update({_hashed(src): src.read_bytes() for src in (OUTLOOK_JS, OUTLOOK_CSS)})
    for name, data in files.items():
        stem, suffix = name.split(".", 1)[0], Path(name).suffix
        for old in dst.glob(f"{stem}.*{suffix}"):
            if old.name != name and re.fullmatch(re.escape(stem) + r"\.[0-9a-f]{8}" + re.escape(suffix), old.name):
                old.unlink()
        (dst / name).write_bytes(data)
    return sorted(files)


def planner_source_numbers(rd: dict) -> dict:
    """Each planner source's number on this page: after the race's own
    citations, in PLANNER_SOURCES order."""
    base = len(rd.get("citations") or [])
    return {key: base + i for i, (key, _label, _url) in enumerate(PLANNER_SOURCES, start=1)}


def planner_citation_items(rd: dict) -> list[str]:
    """The planner's sources as items for the page's numbered source list,
    or [] when this page has no planner."""
    if not planner_shown(rd.get("slug")):
        return []
    nums = planner_source_numbers(rd)
    items = []
    for key, label, url in PLANNER_SOURCES:
        n = nums[key]
        if url:
            shown = url.split("://", 1)[1]
            if len(shown) > 60:
                shown = shown[:57] + "..."
            body = (f'<a href="{_esc(url)}" target="_blank" rel="noopener noreferrer" class="gg-citation-link">{_esc(label)}</a>'
                    f'<span class="gg-citation-url">{_esc(shown)}</span>')
        else:
            body = f'<span class="gg-citation-text">{_esc(label)}</span>'
        items.append(f'<li class="gg-citation-item" id="gg-citation-{n}"><span class="gg-citation-cat">Finish-time planner</span> {body}</li>')
    return items


def _cite(n: int) -> str:
    return f'<a class="gg-planner-cite" href="#gg-citation-{n}">[{n}]</a>'


def _course_summary(slug: str) -> dict:
    """The few course facts the page prints before the course file loads."""
    course = json.loads(course_path(slug).read_text(encoding="utf-8"))
    route, target = course["route"], course["target_edition"]
    ed = course["weather"]["editions"][0]
    return {
        "route_name": route["name"],
        "route_url": route["source"],
        "edition_year": route.get("edition_year"),
        "updated_year": route.get("updated_year"),
        "distance_m": route["distance_m"],
        "target_year": target.get("year"),
        "target_date": target.get("date"),
        "weather_date": ed["date"],
        "weather_start": ed["start_local"],
    }


# The visitor_sets_effort flag, in the page's words: no default effort is
# modelled for this course, so the visitor types the one they will ride.
EFFORT_FLAG_NOTE = "no default effort for this course: type the effort you plan to ride"


# Shown in the hero only on those courses; empty until the rider types an effort, so no time is shown before then.
EFFORT_FIELD = ('<label class="gg-sim-field gg-sim-field--if"><span class="gg-sim-fl">Race effort</span>'
                '<span class="gg-sim-in"><input name="if" inputmode="decimal" autocomplete="off" '
                'aria-label="Effort you plan to ride, as intensity factor"><em>IF</em></span></label>\n')


def _is_rwgps(route_url: str) -> bool:
    """Ride with GPS route, or the organizer's own GPX file (gpx_url, 2026-12-11)."""
    return "ridewithgps.com/" in (route_url or "")


def _route_source(route_url: str) -> str:
    """Where the course came from, in the page's words."""
    return "the race's public Ride with GPS route" if _is_rwgps(route_url) else "the organizer's published GPX file"


def _edition_line(summary: dict, flags: list[dict]) -> str:
    """'2025 route (Ride with GPS)', '2025 route (organizer GPX)', or the flag text when the edition is not confirmed."""
    for flag in flags:
        if flag["kind"] == "edition":
            return flag["text"]
    return f"{summary['edition_year']} route ({'Ride with GPS' if _is_rwgps(summary['route_url']) else 'organizer GPX'})"


def _target_line(summary: dict, flags: list[dict]) -> str:
    """'The 2027 route isn't published yet.' when the shown route is older."""
    if any(f["kind"] == "edition" for f in flags):
        return ""
    year, target = summary["edition_year"], summary["target_year"]
    if isinstance(year, int) and isinstance(target, int) and target > year:
        return f"The {target} route isn't published yet."
    return ""


def _weather_line(summary: dict) -> str:
    d = date.fromisoformat(summary["weather_date"])
    return (f"Weather from the {d.year} race day ({d.strftime('%B')} {d.day}, {d.year}, "
            f"{summary['weather_start']} start), not a forecast.")


_RWGPS_ROUTE = re.compile(r"ridewithgps\.com/routes/(\d+)")


def _route_link(rd: dict, route_url: str) -> str | None:
    """The planner's route link, or None when the race no longer lists that route.

    A Ride with GPS route the race profile has dropped (for example one that
    went private) is not linked: visitors would land on a page they can't open.
    """
    m = _RWGPS_ROUTE.search(route_url or "")
    if not m:
        return route_url or None
    course = (rd.get("race") or {}).get("course_description") or {}
    rid = course.get("ridewithgps_id")
    return route_url if rid is not None and str(rid) == m.group(1) else None


def planner_config(rd: dict, show_offer: bool) -> dict | None:
    slug = rd.get("slug")
    if not planner_shown(slug):
        return None
    entry = planner_status(slug)
    flags = entry.get("flags", [])
    kinds = {f["kind"] for f in flags}
    summary = _course_summary(slug)
    names = asset_names()
    gear = _gear()
    endure_href = (
        (endure_plan_url(rd, campaign="endure_plan")
         or endure_signup_url(medium="race-page", campaign="endure_plan", race=slug))
        if show_offer else None
    )
    discipline = str(rd.get("discipline") or "gravel").strip().lower() or "gravel"
    return {
        "slug": slug,
        "discipline": discipline,
        "race": str(rd.get("name") or slug),
        "route_url": _route_link(rd, summary["route_url"]),
        "route_source": _route_source(summary["route_url"]),
        "status": entry["status"],
        "course_url": f"{ASSET_URL}/{_hashed(course_path(slug))}",
        "worker_url": f"{ASSET_URL}/{names['worker']}",
        "engine_url": f"{ASSET_URL}/{names['engine']}",
        "core_url": f"{ASSET_URL}/{names['core']}",
        "edition_line": _edition_line(summary, flags),
        "target_line": _target_line(summary, flags),
        "edition_short": (f"{summary['edition_year']} route" if summary["edition_year"]
                          and not any(f["kind"] == "edition" for f in flags) else "route edition not confirmed"),
        "weather_line": _weather_line(summary),
        "distance_m": summary["distance_m"],
        "notes": [f["text"] for f in flags if f["kind"] == "climbing"]
        + ([EFFORT_FLAG_NOTE] if "visitor_sets_effort" in kinds else []),
        "visitor_sets_effort": "visitor_sets_effort" in kinds,
        "brackets": duration_brackets(),
        "bikes": [{"id": b["id"], "label": b["label"], "kg": b["kg"]} for b in gear["bikes"]],
        "bottles": [{"label": b["model"], "ml": b["ml"], "kg": round((b["ml"] + b["g"]) / 1000, 3)} for b in gear["bottles"]],
        "bottle_default": next(i for i, b in enumerate(gear["bottles"]) if b["ml"] == 750),
        "packs": [{"label": q["model"], "litres": q["litres"], "kg": round(q["g"] / 1000 + q["litres"], 3)} for q in gear["packs"]],
        "gels": [{"id": x["id"], "label": x["model"], "g": x["g"], "url": x["url"]} for x in gear["gels"]],
        "outlook_signup": endure_href,
        "offer": ({"href": endure_href, "endure": True, "label": ENDURE_RACE_CTA} if endure_href else None),
        "events": {"result": EVENT_RESULT, "cta": EVENT_CTA},
        "map": PLANNER_MAP,
        "lead_url": LEAD_WORKER_URL,
        "cite": planner_source_numbers(rd),
    }


def _gear_sources_html() -> str:
    gear = _gear()
    parts = []
    for b in gear["bikes"]:
        models = ", ".join(
            f'<a href="{_esc(m["url"])}" rel="noopener" target="_blank">{_esc(m["model"])}</a> {m["kg"]:.2f} kg'
            for m in b["models"])
        parts.append(f"<li><b>{_esc(b['label'])}</b>, average {b['kg']:.2f} kg: {models}.</li>")
    bottles = ", ".join(f'<a href="{_esc(b["url"])}" rel="noopener" target="_blank">{_esc(b["model"])}</a> '
                        f'({b["ml"]} ml, {b["g"]} g empty)' for b in gear["bottles"])
    parts.append(f"<li><b>Bottles</b>, counted full of water: {bottles}.</li>")
    if gear["packs"]:
        packs = ", ".join(f'<a href="{_esc(q["url"])}" rel="noopener" target="_blank">{_esc(q["model"])}</a> '
                          f'({q["g"]} g with its bladder, {q["litres"]:g} L of water)' for q in gear["packs"])
        parts.append(f"<li><b>Hydration pack</b>, counted full: {packs}.</li>")
    return f'<ul class="gg-planner-sources">{"".join(parts)}</ul><p>Weights as listed on the makers\' pages, checked {_esc(gear["checked"])}.</p>'


def build_race_planner(rd: dict, show_offer: bool = True) -> str:
    """The planner section, or '' when this race has no eligible course."""
    cfg = planner_config(rd, show_offer)
    if cfg is None:
        return ""
    race = _esc(cfg["race"])
    dist_mi = cfg["distance_m"] / 1609.344
    notes = "".join(f'<p class="gg-planner-flag">{_esc(n[0].upper() + n[1:])}.</p>' for n in cfg["notes"])
    hours = "".join(
        f'<label class="gg-planner-chip"><input type="radio" name="hours" value="{h}"> {h.replace("-", "–")} h</label>'
        for h in ("3-5", "5-7", "7-10", "10-12", "12-15", "15+"))
    groups = "".join(
        f'<label class="gg-planner-chip"><input type="radio" name="group" value="{v}"> {t}</label>'
        for v, t in (("solo", "On my own"), ("some", "In a group some of the day"), ("most", "In a group most of the day")))
    bikes = "".join(
        f'<label class="gg-planner-chip"><input type="radio" name="bike" value="{_esc(b["id"])}"'
        f'{" checked" if b["id"] == "all_round_carbon" else ""}> {_esc(b["label"])}</label>'
        for b in cfg["bikes"]) + '<label class="gg-planner-chip"><input type="radio" name="bike" value="own"> My own bike weight</label>'
    bottle_opts = "".join(
        f'<option value="{i}"{" selected" if i == cfg["bottle_default"] else ""}>{b["ml"]} ml ({round(b["ml"] / 29.5735)} oz)</option>'
        for i, b in enumerate(cfg["bottles"]))
    packs = '<label class="gg-planner-chip"><input type="radio" name="pack" value="none" checked> No pack</label>' + "".join(
        f'<label class="gg-planner-chip"><input type="radio" name="pack" value="{i}"> {_esc(q["label"])} ({q["litres"]:g} L)</label>'
        for i, q in enumerate(cfg["packs"]))
    levels = "".join(
        f'<label class="gg-planner-chip"><input type="radio" name="level" value="{v}"> {t}</label>'
        for v, t in (("", "From my hours"), ("beginner", "Beginner"), ("intermediate", "Intermediate"),
                     ("advanced", "Advanced"), ("elite", "Elite")))
    effort_note = ("This course has no default effort: type the effort (IF) you held in a race of a similar length."
                   if cfg["visitor_sets_effort"] else
                   "Blank uses the default effort for your level and riding time. Type your own to override it.")
    cite = cfg["cite"]
    route_link = (f' (<a href="{_esc(cfg["route_url"])}" rel="noopener" target="_blank">route</a>)'
                  if cfg["route_url"] else "")
    return f'''<section id="finish-time" class="gg-planner" aria-labelledby="gg-planner-title">
  <div class="gg-planner-head">
    <span class="gg-planner-kicker">Free · no account</span>
    <h2 id="gg-planner-title">How long will {race} take you?</h2>
    <p class="gg-planner-course">Course: {_esc(cfg["edition_line"])}, {dist_mi:.1f} mi{route_link}.{(" " + _esc(cfg["target_line"])) if cfg["target_line"] else ""} {_esc(cfg["weather_line"])}</p>
    {notes}
  </div>
  <form class="gg-planner-form" novalidate>
    <div class="gg-planner-row">
      <label class="gg-planner-field" data-power="ftp"><span>Your FTP</span><span class="gg-planner-in"><input name="ftp" inputmode="numeric" autocomplete="off" aria-label="FTP in watts"><em>W</em></span></label>
      <label class="gg-planner-field"><span>Your weight</span><span class="gg-planner-in"><input name="kg" inputmode="decimal" autocomplete="off" aria-label="Your weight"><em data-unit="weight">lb</em></span></label>
    </div>
    <div class="gg-planner-band" hidden>
      <div class="gg-planner-chips" role="radiogroup" aria-label="Table"><label class="gg-planner-chip"><input type="radio" name="sex" value="m" checked> Men's table</label><label class="gg-planner-chip"><input type="radio" name="sex" value="f"> Women's table</label></div>
      <div class="gg-planner-chips" role="radiogroup" aria-label="Power band"><label class="gg-planner-chip"><input type="radio" name="band" value="Fair"> Fair</label><label class="gg-planner-chip"><input type="radio" name="band" value="Good"> Good</label><label class="gg-planner-chip"><input type="radio" name="band" value="Excellent"> Excellent</label></div>
      <small>Allen and Coggan FTP ratings in W/kg {_cite(cite["bands"])}. The middle of the band sets your time; its ends widen the range.</small>
    </div>
    <label class="gg-planner-toggle"><input type="checkbox" name="noftp"> I don't know my FTP</label>
    <button type="submit" class="gg-planner-go">See my finish time &rarr;</button>
    <div class="gg-planner-more" hidden>
      <fieldset class="gg-planner-field"><legend>Hours a week you can train</legend><div class="gg-planner-chips">{hours}</div><small>Sets your level, and your level sets your default effort.</small></fieldset>
      <fieldset class="gg-planner-field"><legend>Who will you ride with?</legend><div class="gg-planner-chips">{groups}</div><small>Inside a group you have about a third less drag on flat road {_cite(cite["group"])}. Climbs and descents get no shelter.</small></fieldset>
      <fieldset class="gg-planner-field"><legend>Your bike</legend><div class="gg-planner-chips">{bikes}</div>
        <label class="gg-planner-field gg-planner-ownbike" hidden><span>My bike's weight</span><span class="gg-planner-in"><input name="bikekg" inputmode="decimal" autocomplete="off" aria-label="Your bike's weight"><em data-unit="weight">lb</em></span><small>As it would be on race day, without water.</small></label>
        <div class="gg-planner-inline"><label>Bottles <input name="bottles" inputmode="numeric" value="2" aria-label="Number of full bottles" size="2"></label> <label>of <select name="bottle" aria-label="Bottle size">{bottle_opts}</select></label></div>
        <div class="gg-planner-chips" role="radiogroup" aria-label="Hydration pack">{packs}</div>
        <details class="gg-planner-info"><summary>Or type your own total for bike, water and gear</summary><label class="gg-planner-field"><span>Total</span><span class="gg-planner-in"><input name="geartot" inputmode="decimal" autocomplete="off" aria-label="Total weight of bike, water and gear"><em data-unit="weight">lb</em></span><small>Used instead of the bike and water above.</small></label></details>
        <details class="gg-planner-info"><summary>Where the weights come from</summary>{_gear_sources_html()}</details></fieldset>
      <div class="gg-planner-row">
        <label class="gg-planner-field"><span>Time stopped, all day (optional)</span><span class="gg-planner-in"><input name="stops" inputmode="numeric" autocomplete="off" aria-label="Minutes stopped"><em>min</em></span><small>Blank shows riding time only.</small></label>
        <label class="gg-planner-field"><span>Carbs an hour on long rides (optional)</span><span class="gg-planner-in"><input name="carbs" inputmode="numeric" autocomplete="off" aria-label="Carbs per hour in grams"><em>g/h</em></span><small>Sizes your gut-training row.</small></label>
      </div>
      <fieldset class="gg-planner-field"><legend>Your level (optional)</legend><div class="gg-planner-chips">{levels}</div></fieldset>
      <label class="gg-planner-field"><span>Effort (IF){" " if cfg["visitor_sets_effort"] else " (optional)"}</span><span class="gg-planner-in"><input name="if" inputmode="decimal" autocomplete="off" aria-label="Effort as intensity factor"><em>IF</em></span><small>{effort_note} IF is normalized power divided by FTP.</small></label>
      <label class="gg-planner-toggle"><input type="checkbox" name="heat"> I have trained in the heat this season</label>
      <div class="gg-planner-units" role="group" aria-label="Units"><button type="button" data-units="imp">lb · mi</button><button type="button" data-units="met">kg · km</button></div>
    </div>
    <p class="gg-planner-need" aria-live="polite"></p>
  </form>
  <div class="gg-planner-out" aria-live="polite" hidden></div>
  <noscript><p>The finish-time estimate runs in your browser and needs JavaScript.</p></noscript>
  <script type="application/json" class="gg-planner-config">{_safe_json(cfg)}</script>
</section>'''


def planner_script_tag() -> str:
    return f'<script src="{ASSET_URL}/{asset_names()["ui"]}" defer></script>'


def get_race_planner_css() -> str:
    from glyph_chamfer import chamfer_css
    p = ".gg-neo-brutalist-page .gg-planner"
    # GG×Glyph: the planner's buttons are actions, so they are chamfered.
    return chamfer_css((f'{p}-go', f'{p}-cta'), '3px', 'var(--gg-color-dark-brown)') + f'''
{p} {{ margin: var(--gg-spacing-lg) 0; padding: var(--gg-spacing-lg); border: var(--gg-border-standard); border-top: 6px solid var(--gg-color-teal); background: var(--gg-color-warm-paper); color: var(--gg-color-dark-brown); scroll-margin-top: calc(var(--gg-header-height, 80px) + var(--gg-spacing-md)); }}
{p} h2 {{ margin: var(--gg-spacing-2xs) 0 var(--gg-spacing-xs); font-family: var(--gg-font-editorial); line-height: 1.15; }}
{p} h3 {{ margin: 0 0 var(--gg-spacing-xs); font-family: var(--gg-font-data); font-size: var(--gg-font-size-sm); letter-spacing: .08em; text-transform: uppercase; }}
{p}-kicker, {p}-eyebrow {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); letter-spacing: .12em; text-transform: uppercase; }}
{p}-course, {p}-flag, {p} small, {p}-fine {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); line-height: 1.5; }}
{p}-flag {{ border-left: 3px solid var(--gg-color-gold); padding-left: var(--gg-spacing-xs); }}
{p}-form {{ display: grid; gap: var(--gg-spacing-sm); margin-top: var(--gg-spacing-md); }}
{p}-row {{ display: grid; grid-template-columns: 1fr 1fr; gap: var(--gg-spacing-sm); }}
{p}-field {{ display: grid; gap: var(--gg-spacing-2xs); min-width: 0; border: 0; padding: 0; margin: 0; font-family: var(--gg-font-data); }}
{p}-field > span:first-child, {p}-field legend {{ font-size: var(--gg-font-size-xs); font-weight: var(--gg-font-weight-bold); letter-spacing: .08em; text-transform: uppercase; }}
{p}-in {{ display: flex; align-items: center; border: var(--gg-border-standard); background: var(--gg-color-white); min-height: 44px; }}
{p}-in input {{ flex: 1; min-width: 0; border: 0; padding: var(--gg-spacing-xs); font: inherit; font-size: var(--gg-font-size-base); background: transparent; color: inherit; }}
{p}-in em {{ padding: 0 var(--gg-spacing-xs); font-style: normal; font-size: var(--gg-font-size-xs); }}
{p}-chips {{ display: flex; flex-wrap: wrap; gap: var(--gg-spacing-2xs); }}
{p}-chip {{ display: inline-flex; align-items: center; gap: 4px; min-height: 40px; padding: 0 var(--gg-spacing-xs); border: 2px solid var(--gg-color-dark-brown); font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); cursor: pointer; background: var(--gg-color-white); }}
{p}-chip:has(input:checked) {{ background: var(--gg-color-dark-brown); color: var(--gg-color-warm-paper); }}
{p}-chip input {{ accent-color: var(--gg-color-teal); }}
{p}-inline {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); }}
{p}-inline input {{ width: 3em; min-height: 36px; border: 2px solid var(--gg-color-dark-brown); font: inherit; text-align: center; }}
{p}-toggle {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); display: flex; gap: var(--gg-spacing-2xs); align-items: center; min-height: 32px; }}
{p}-go, {p}-cta {{ display: block; width: 100%; min-height: 48px; border: 3px solid var(--gg-color-dark-brown); background: var(--gg-color-gold); color: var(--gg-color-dark-brown); font-family: var(--gg-font-data); font-weight: var(--gg-font-weight-bold); letter-spacing: .1em; text-transform: uppercase; text-align: center; text-decoration: none; cursor: pointer; padding: var(--gg-spacing-sm); }}
{p}-more {{ display: grid; gap: var(--gg-spacing-md); }}
{p}-more[hidden], {p}-band[hidden], {p}-out[hidden] {{ display: none; }}
{p}-edit {{ justify-self: start; min-height: 40px; padding: 0 var(--gg-spacing-sm); border: 2px solid var(--gg-color-dark-brown); background: var(--gg-color-white); color: var(--gg-color-dark-brown); font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); text-transform: uppercase; letter-spacing: .08em; cursor: pointer; }}
{p}-units button {{ min-height: 36px; border: 2px solid var(--gg-color-dark-brown); background: var(--gg-color-white); font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); cursor: pointer; }}
{p}-units button[aria-pressed="true"] {{ background: var(--gg-color-dark-brown); color: var(--gg-color-warm-paper); }}
{p}-mail {{ display: grid; gap: var(--gg-spacing-xs); }}
{p}-trap {{ position: absolute; left: -9999px; width: 1px; height: 1px; }}
{p}-said {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); margin: 0; }}
{p}-said:empty {{ display: none; }}
{p}-need {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); margin: 0; }}
{p}-out {{ display: grid; gap: var(--gg-spacing-md); margin-top: var(--gg-spacing-md); }}
{p}-card {{ border: 3px solid var(--gg-color-dark-brown); background: var(--gg-color-white); padding: var(--gg-spacing-md); display: grid; gap: var(--gg-spacing-xs); min-width: 0; scroll-margin-top: calc(var(--gg-header-height, 80px) + var(--gg-spacing-sm)); }}
{p}-big {{ font-family: var(--gg-font-editorial); font-size: clamp(2.2rem, 9vw, 3.4rem); font-weight: 700; line-height: 1; color: var(--gg-color-gold); font-variant-numeric: tabular-nums; }}
{p}-fail {{ border-left: 6px solid var(--gg-color-gold); }}
{p}-kv {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: var(--gg-spacing-xs); font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); text-transform: uppercase; letter-spacing: .05em; }}
{p}-kv b {{ display: block; font-size: var(--gg-font-size-base); letter-spacing: 0; text-transform: none; }}
{p}-sum {{ margin: 0; font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-sm); line-height: 1.5; }}
{p}-basemap {{ position: relative; z-index: 0; isolation: isolate; width: 100%; aspect-ratio: 16 / 9; border: 2px solid var(--gg-color-dark-brown); background: var(--gg-color-sand); }}
{p}-basemap[hidden], {p}-mapnote[hidden] {{ display: none; }}
{p}-basemap.leaflet-container {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); }}
{p}-basemap .leaflet-bar, {p}-basemap .leaflet-bar a {{ border-radius: 0; box-shadow: none; }}
{p}-basemap .leaflet-bar {{ border: 2px solid var(--gg-color-dark-brown); }}
{p}-basemap .leaflet-bar a {{ color: var(--gg-color-dark-brown); }}
{p}-basemap .leaflet-control-attribution {{ font-size: 11px; }}
/* Tiles are drawn 1 px larger so neighbours overlap at fractional zoom (gg-planner.js). Leaflet 1.9's own
   plus-lighter blend on tiles would add the overlapping pixels into a bright line, so tiles blend normally. */
{p}-basemap img.leaflet-tile {{ mix-blend-mode: normal; }}
{p}-profile {{ width: 100%; height: auto; display: block; }}
{p}-route {{ fill: none; stroke: var(--gg-color-teal); stroke-width: 4; stroke-linejoin: round; }}
{p}-prof {{ fill: var(--gg-color-tan); stroke: var(--gg-color-dark-brown); stroke-width: 1; }}
{p}-dot {{ fill: var(--gg-color-gold); stroke: var(--gg-color-dark-brown); stroke-width: 2; }}
{p}-tick {{ stroke: var(--gg-color-dark-brown); stroke-width: 1; stroke-dasharray: 2 3; }}
{p}-tlabel {{ font-family: var(--gg-font-data); font-size: 11px; fill: var(--gg-color-dark-brown); }}
{p} select {{ min-height: 36px; padding: 0 var(--gg-spacing-xs); border: 2px solid var(--gg-color-dark-brown); background: var(--gg-color-white); color: var(--gg-color-dark-brown); font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); }}
{p}-gels {{ margin-top: var(--gg-spacing-xs); font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); }}
{p}-ownbike[hidden] {{ display: none; }}
{p}-ridehead {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: var(--gg-spacing-xs); }}
{p}-ridehead h3 {{ margin: 0; }}
{p}-pin {{ stroke: var(--gg-color-dark-brown); stroke-width: 3; }}
{p}-pin-fast {{ fill: var(--gg-color-dark-brown); }}
{p}-pin-slow {{ fill: var(--gg-color-white); }}
{p}-profile {{ touch-action: pan-y; cursor: crosshair; }}
{p}-p0 {{ fill: var(--gg-color-sand); }}
{p}-p1 {{ fill: var(--gg-color-light-teal); }}
{p}-p2 {{ fill: var(--gg-color-teal); }}
{p}-p3 {{ fill: var(--gg-color-warm-brown); }}
{p}-p4 {{ fill: var(--gg-color-dark-brown); }}
{p}-ahead {{ opacity: .3; }}
{p}-cursor {{ stroke: var(--gg-color-dark-brown); stroke-width: 2; }}
{p}-readout {{ margin: var(--gg-spacing-xs) 0 0; font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); font-variant-numeric: tabular-nums; font-weight: 700; min-height: 1.5em; }}
{p}-pace {{ margin: var(--gg-spacing-xs) 0 0; padding-left: 1.2em; font-size: var(--gg-font-size-sm); line-height: 1.5; }}
{p}-table {{ overflow-x: auto; }}
{p}-table table {{ border-collapse: collapse; width: 100%; font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); font-variant-numeric: tabular-nums; }}
{p}-table th, {p}-table td {{ border-bottom: 1px solid var(--gg-color-tan); padding: 6px 8px; text-align: left; white-space: nowrap; }}
{p}-rows {{ display: grid; gap: var(--gg-spacing-xs); }}
{p}-imp {{ display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 4px var(--gg-spacing-sm); padding: var(--gg-spacing-xs) 0; border-bottom: 1px solid var(--gg-color-tan); font-family: var(--gg-font-data); font-size: var(--gg-font-size-sm); }}
{p}-imp b {{ font-variant-numeric: tabular-nums; text-align: right; }}
{p}-imp small, {p}-imp {p}-chips {{ grid-column: 1 / -1; }}
{p}-tag {{ display: inline-block; margin-left: 4px; padding: 0 4px; border: 1px solid var(--gg-color-dark-brown); font-size: 10px; text-transform: uppercase; letter-spacing: .06em; }}
{p}-offer ul {{ margin: 0; padding-left: 1.2em; font-size: var(--gg-font-size-sm); }}
{p}-info summary {{ cursor: pointer; font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); text-decoration: underline; }}
{p}-sources {{ font-size: var(--gg-font-size-xs); padding-left: 1.2em; }}
{p}-cite {{ color: var(--gg-color-dark-teal); text-decoration: none; font-family: var(--gg-font-data); }}
{p}-cite:hover {{ text-decoration: underline; }}
{p} :focus-visible {{ outline: 3px solid var(--gg-color-teal); outline-offset: 2px; }}
@media (max-width: 640px) {{ {p} {{ padding: var(--gg-spacing-md); }} {p}-basemap {{ aspect-ratio: 4 / 5; }} }}
@media (max-width: 420px) {{ {p}-row {{ grid-template-columns: 1fr; }} }}
'''
