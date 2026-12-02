#!/usr/bin/env python3
"""Social Engine — database-driven post candidates + neo-brutalist cards.

Upgraded Phase 1+ of docs/specs/social-engine.md:
- Supports all 4 ecosystem brands: Gravel God (gravel), Roadie Labs (road),
  XC Ski Labs (xcski), and Endure Labs (endure).
- Renders 1080x1350 Instagram portrait cards using authentic bundled TTF brand
  fonts (Source Serif 4 + Sometype Mono from guide/fonts/) and documented brand
  tokens (never invented hex).
- Emits platform-specific UTMs (utm_source=x|instagram|substack_notes) and
  conversion funnel links (Prep Kit capture, annual Endure Labs ?interval=year,
  /second-opinion audit, /coaching/ with $150 consult credit bridge).
- Card formats:
    1. countdown     — 16w (or 8w) window-entry race cards (GG / RL / XCSL)
    2. score         — honest score reveal cards (GG / RL / XCSL)
    3. riders_say    — curated rider-intel quote cards from youtube_data.quotes
    4. rankings      — 2-slide IG carousel (cover + ranked 5-race breakdown)
    5. endure_stack  — Charter-compliant 5-app ~$899+/yr vs $199/yr ($16.58/mo)
    6. endure_audit  — "Know when to go." free /second-opinion readiness card
    7. receipt       — consented athlete coaching receipt (ONLY via explicit
                       GG_RECEIPTS_PATH private ledger; never from public repo)

The automation boundary: facts & database templates carry auto_publish=True.
Opinion / quips only render if status=='approved' in data/social/quip-bank.json.

Usage:
    python3 scripts/social_engine.py --countdown
    python3 scripts/social_engine.py --daily-pack
    python3 scripts/social_engine.py --card unbound-200 --brand gravel
    python3 scripts/social_engine.py --score-reveal american-birkebeiner --brand xcski
    python3 scripts/social_engine.py --riders-say unbound-200 --brand gravel
    python3 scripts/social_engine.py --rankings --brand xcski --mode top
    python3 scripts/social_engine.py --endure stack
    python3 scripts/social_engine.py --endure audit
    GG_RECEIPTS_PATH=/path/to/db/receipts.json python3 scripts/social_engine.py --receipt r-001
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

from PIL import Image, ImageDraw, ImageFont

GRAVEL_ROOT = Path(__file__).resolve().parent.parent
QUEUE_DIR = GRAVEL_ROOT / "data" / "social-queue"
CARD_DIR = GRAVEL_ROOT / "data" / "social-cards"
FONT_DIR = GRAVEL_ROOT / "guide" / "fonts"
QUIP_BANK = GRAVEL_ROOT / "data" / "social" / "quip-bank.json"
PAIN_POINT_BANK = GRAVEL_ROOT / "data" / "social" / "pain-points.json"

sys.path.insert(0, str(GRAVEL_ROOT / "scripts"))
from generate_race_dates import parse_date_specific  # noqa: E402


def _resolve_sibling_repo(env_var: str, candidates: list[Path]) -> Path:
    """Resolve sibling brand repo across main clones, worktrees, and CI."""
    override = os.environ.get(env_var, "").strip()
    if override:
        return Path(override)
    for c in candidates:
        if (c / "race-data").is_dir():
            return c
    return candidates[0]


ROAD_ROOT = _resolve_sibling_repo(
    "ROAD_RACE_REPO",
    [
        GRAVEL_ROOT.parent / "road-race-automation",
        Path.home() / "road-race-automation",
        Path.home() / "road-race-worktrees" / "conversion-sprint-1",
    ],
)

XCSKI_ROOT = _resolve_sibling_repo(
    "XCSKI_REPO",
    [
        GRAVEL_ROOT.parent / "xc-ski-labs",
        Path.home() / "xc-ski-labs",
        Path.home() / "xc-ski-labs-conversion-sprint-1",
    ],
)

# Documented brand palettes (never invent hex):
# - gravel: tokens.css (warm paper / espresso / teal)
# - road: road-race-automation tokens (newsprint mono)
# - xcski: docs/brand/sledge-stores/tokens.json (#f1e9dc paper / #1e2b3c ink / #e3876d splash)
# - endure: endurelabs/BRAND_GUIDELINES.md (#fafaf8 canvas / #111113 ink / #4a78b0 cobalt)
BRANDS: dict[str, dict] = {
    "gravel": {
        "root": GRAVEL_ROOT,
        "site": "https://gravelgodcycling.com",
        "label": "GRAVEL GOD CYCLING",
        "rating_key": "gravel_god_rating",
        "criteria_count": 14,
        "units": "imperial",
        "bg": "#f5efe6",
        "surface": "#ebe2d5",
        "ink": "#59473c",
        "accent": "#178079",
        "chip_bg": "#59473c",
        "chip_ink": "#f5efe6",
        "tier_names": {1: "TIER 1", 2: "TIER 2", 3: "TIER 3", 4: "TIER 4"},
    },
    "road": {
        "root": ROAD_ROOT,
        "site": "https://roadielabs.com",
        "label": "ROADIE LABS",
        "rating_key": "fondo_rating",
        "criteria_count": 15,
        "units": "imperial",
        "bg": "#f5f5f0",
        "surface": "#e8e8e2",
        "ink": "#1a1a1a",
        "accent": "#1a1a1a",
        "chip_bg": "#1a1a1a",
        "chip_ink": "#f5f5f0",
        "tier_names": {1: "ELITE", 2: "CONTENDER", 3: "RISING", 4: "LOCAL"},
    },
    "xcski": {
        "root": XCSKI_ROOT,
        "site": "https://xcskilabs.com",
        "label": "XC SKI LABS",
        "rating_key": "nordic_lab_rating",
        "criteria_count": 14,
        "units": "metric",
        "bg": "#f1e9dc",
        "surface": "#ddd0bc",
        "ink": "#1e2b3c",
        "accent": "#e3876d",
        "accent_on_light": "#1e2b3c",
        "chip_bg": "#1e2b3c",
        "chip_ink": "#f1e9dc",
        "tier_names": {1: "TIER 1", 2: "TIER 2", 3: "TIER 3", 4: "TIER 4"},
    },
    "endure": {
        "root": GRAVEL_ROOT,
        "site": "https://endurelabs.app",
        "label": "ENDURE LABS",
        "bg": "#fafaf8",
        "surface": "#f0f0ee",
        "ink": "#111113",
        "charcoal": "#2a2a2c",
        "accent": "#4a78b0",
        "chip_bg": "#111113",
        "chip_ink": "#fafaf8",
        "go": "#3a7248",
        "caution": "#8a6a30",
        "rest": "#a55d55",
    },
}

RACE_BRANDS = ("gravel", "road", "xcski")
W, H = 1080, 1350  # Instagram 4:5 portrait


def _font(mono: bool, size: int, *, bold: bool = True, italic: bool = False) -> ImageFont.FreeTypeFont:
    """Load authentic bundled brand TTFs (Source Serif 4 + Sometype Mono) first."""
    if mono:
        candidates = [
            FONT_DIR / ("SometypeMono-Bold.ttf" if bold else "SometypeMono-Regular.ttf"),
            FONT_DIR / "SometypeMono-Regular.ttf",
            Path("/System/Library/Fonts/Supplemental/Courier New Bold.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"),
        ]
    else:
        candidates = [
            FONT_DIR / ("SourceSerif4-Italic-Variable.ttf" if italic else "SourceSerif4-Variable.ttf"),
            FONT_DIR / "SourceSerif4-Variable.ttf",
            Path("/System/Library/Fonts/Supplemental/Georgia Bold.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"),
        ]
    for p in candidates:
        if not p.exists():
            continue
        try:
            f = ImageFont.truetype(str(p), size)
            if "Variable" in p.name:
                try:
                    # Source Serif 4 variable axes: [opsz, wght] or named instances
                    axes = f.get_variation_axes()
                    vals = []
                    for ax in axes:
                        name = ax.get("name", b"")
                        if isinstance(name, bytes):
                            name = name.decode("utf-8", "ignore")
                        if "Weight" in name:
                            vals.append(700 if bold else 450)
                        elif "Optical" in name:
                            vals.append(max(ax["minimum"], min(ax["maximum"], size)))
                        else:
                            vals.append(ax["default"])
                    if vals:
                        f.set_variation_by_axes(vals)
                except (OSError, AttributeError, ValueError):
                    pass
            return f
        except OSError:
            continue
    return ImageFont.load_default(size)


def utm_url(base_url: str, source: str, campaign: str, extra: dict[str, str] | None = None) -> str:
    """Append platform-specific UTM tags (utm_source=x|instagram|substack_notes)."""
    params = {
        "utm_source": source,
        "utm_medium": "organic",
        "utm_campaign": campaign,
    }
    if extra:
        params.update(extra)
    sep = "&" if "?" in base_url else "?"
    return f"{base_url}{sep}{urlencode(params)}"


def funnel_links(brand: str, slug: str | None = None, campaign: str = "db_posts") -> dict[str, str]:
    """Return canonical conversion funnel URLs for the given brand/race."""
    site = BRANDS[brand]["site"]
    links: dict[str, str] = {
        "endure_annual": utm_url(
            "https://endurelabs.app/sign-up",
            "x",
            campaign,
            {"interval": "year", "ref": brand},
        ),
        "second_opinion": utm_url("https://endurelabs.app/second-opinion", "x", campaign, {"ref": brand}),
    }
    if brand in RACE_BRANDS:
        links["coaching"] = utm_url(f"{site}/coaching/", "x", campaign)
        links["consulting"] = utm_url(f"{site}/consulting/", "x", campaign)
        if slug:
            links["profile"] = utm_url(f"{site}/race/{slug}/", "x", campaign)
            links["prep_kit"] = utm_url(f"{site}/race/{slug}/prep-kit/", "x", campaign)
    else:
        links["pricing"] = utm_url("https://endurelabs.app/pricing", "x", campaign)
        links["coaches"] = utm_url("https://endurelabs.app/coaches", "x", campaign)
    return links


def approved_quip(slug: str, brand: str) -> str | None:
    """Quips are opinion — only human-approved bank entries ever reach a card."""
    if not QUIP_BANK.exists():
        return None
    for q in json.loads(QUIP_BANK.read_text()).get("quips", []):
        if q["slug"] == slug and q["brand"] == brand and q.get("status") == "approved":
            return q["quip"]
    return None


def _parse_iso_date(vitals: dict) -> str | None:
    raw = vitals.get("date_specific")
    if not raw:
        return None
    return parse_date_specific(raw)


def _format_vitals_line(race: dict, brand: str, *, include_location: bool = True) -> str:
    parts = []
    if BRANDS[brand].get("units") == "metric":
        if race.get("distance_km"):
            parts.append(f"{race['distance_km']} KM")
        if race.get("elevation_m"):
            parts.append(f"{race['elevation_m']:,} M GAIN")
        if race.get("discipline"):
            parts.append(str(race["discipline"]).upper())
    else:
        if race.get("distance"):
            parts.append(f"{race['distance']} MI")
        if race.get("elevation"):
            try:
                parts.append(f"{int(race['elevation']):,} FT")
            except (TypeError, ValueError):
                parts.append(f"{race['elevation']} FT")
    if include_location and race.get("location"):
        loc = str(race["location"]).upper().strip()
        if len(loc) <= 28:
            parts.append(loc)
        else:
            # Keep first segment before comma rather than chopping mid-word
            short_loc = loc.split(",")[0].strip()
            if len(short_loc) <= 28:
                parts.append(short_loc)
    return "  ·  ".join(parts)


def _format_month_year(ym: str | None) -> str:
    """Format 'YYYY-MM' as 'JUNE 2021' (falls back to raw string if already formatted)."""
    if not ym:
        return ""
    m = re.fullmatch(r"(\d{4})-(\d{2})", str(ym).strip())
    if not m:
        return str(ym).upper()
    months = [
        "JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE",
        "JULY", "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER",
    ]
    idx = int(m.group(2))
    if 1 <= idx <= 12:
        return f"{months[idx - 1]} {m.group(1)}"
    return str(ym).upper()


def load_race(slug: str, brand: str, today: date | None = None) -> dict | None:
    """Load canonical race metadata for gravel, road, or xcski."""
    if brand not in RACE_BRANDS:
        return None
    p = BRANDS[brand]["root"] / "race-data" / f"{slug}.json"
    if not p.exists():
        return None
    raw = json.loads(p.read_text())
    d = raw.get("race", raw)
    rating = d.get(BRANDS[brand]["rating_key"]) or {}
    vitals = d.get("vitals") or {}
    iso = _parse_iso_date(vitals)
    ref_day = today or date.today()
    yt_quotes = [
        q for q in (d.get("youtube_data") or {}).get("quotes", [])
        if isinstance(q, dict) and q.get("text")
    ]
    curated_quotes = [q for q in yt_quotes if q.get("curated")] or yt_quotes
    return {
        "slug": slug,
        "brand": brand,
        "name": d.get("display_name") or d.get("name", slug),
        "score": rating.get("overall_score"),
        "tier": rating.get("tier"),
        "date_iso": iso,
        "weeks_out": round((date.fromisoformat(iso) - ref_day).days / 7, 1) if iso else None,
        "distance": vitals.get("distance_mi"),
        "elevation": vitals.get("elevation_ft"),
        "distance_km": vitals.get("distance_km"),
        "elevation_m": vitals.get("elevation_m") or vitals.get("elevation_gain_m"),
        "discipline": vitals.get("discipline"),
        "location": vitals.get("location_badge") or vitals.get("location", ""),
        "quip": approved_quip(slug, brand),
        "rider_quotes": curated_quotes,
        "one_liner": (d.get("final_verdict") or {}).get("one_liner") or d.get("tagline", ""),
    }


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_w: float) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = f"{cur} {w}".strip()
        if draw.textlength(t, font=font) <= max_w:
            cur = t
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines or [""]


def _draw_frame(d: ImageDraw.ImageDraw, b: dict, label_override: str | None = None, tag_right: str | None = None) -> int:
    """Draw the signature double-border neo-brutalist frame and header rule."""
    ink, margin = b["ink"], 56
    for off in (0, 10):
        d.rectangle(
            [margin - off if off else margin, margin - off if off else margin,
             W - margin + off if off else W - margin, H - margin + off if off else H - margin],
            outline=ink,
            width=4,
        )
    header_label = label_override or b["label"]
    d.text((margin + 40, margin + 34), header_label, font=_font(True, 30, bold=True), fill=ink)
    if tag_right:
        tf = _font(True, 26, bold=True)
        tw = d.textlength(tag_right, font=tf)
        d.text((W - margin - 40 - tw, margin + 36), tag_right, font=tf, fill=b.get("accent_on_light") or b["accent"])
    d.line([margin + 40, margin + 94, W - margin - 40, margin + 94], fill=ink, width=3)
    return margin


def _rel_card_path(path: Path) -> str:
    try:
        return str(path.relative_to(GRAVEL_ROOT))
    except ValueError:
        return str(path)


def render_card(race: dict, brand: str, kind: str = "countdown", out_dir: Path | None = None) -> Path:
    """1080x1350 neo-brutalist race card (countdown or score reveal)."""
    b = BRANDS[brand]
    img = Image.new("RGB", (W, H), b["bg"])
    d = ImageDraw.Draw(img)
    ink = b["ink"]
    margin = _draw_frame(d, b)

    # Race name (Source Serif 4 bold, wrapped around tier chip)
    name_font = _font(False, 84, bold=True)
    chip_w = 0.0
    if race.get("tier"):
        _chip = f' {b["tier_names"].get(race["tier"], "TIER " + str(race["tier"]))} '
        chip_w = d.textlength(_chip, font=_font(True, 36, bold=True)) + 28 + 36
    y = margin + 138
    lines = _wrap(d, race["name"].upper(), name_font, W - 2 * margin - 80 - chip_w)
    if len(lines) > 1:
        lines = [lines[0]] + _wrap(d, " ".join(lines[1:]), name_font, W - 2 * margin - 80)
    for line in lines[:3]:
        d.text((margin + 40, y), line, font=name_font, fill=ink)
        y += 96

    # Vitals metadata strip (distance / gain / location)
    vitals_line = _format_vitals_line(race, brand)
    if vitals_line:
        d.text((margin + 40, y + 10), vitals_line, font=_font(True, 24, bold=False), fill=ink)
        y += 52

    # Tier chip (top right under header)
    tier = race.get("tier")
    if tier:
        chip = f' {b["tier_names"].get(tier, f"TIER {tier}")} '
        cf = _font(True, 36, bold=True)
        cw = d.textlength(chip, font=cf)
        cx, cy = W - margin - 40 - cw - 24, margin + 140
        d.rectangle([cx, cy, cx + cw + 24, cy + 60], fill=b["chip_bg"])
        d.text((cx + 12, cy + 10), chip, font=cf, fill=b["chip_ink"])

    # Giant score + optional approved quip
    score = race.get("score")
    if score is not None:
        d.text((margin + 40, y + 12), str(score), font=_font(False, 320, bold=True), fill=ink)
        quip = race.get("quip")
        if quip:
            quip = re.sub(r"\s*\b\d{1,3}/100[.!]?\s*$", "", quip).rstrip()
            qf = _font(False, 42, bold=False, italic=True)
            qy = y + 366
            for line in _wrap(d, f"\u201c{quip}\u201d", qf, W - 2 * margin - 100)[:4]:
                d.text((margin + 48, qy), line, font=qf, fill=ink)
                qy += 54
        else:
            crit = b.get("criteria_count", 14)
            d.text(
                (margin + 48, y + 360),
                f"/ 100  ·  {crit} CRITERIA. SAME RULER. IN PUBLIC.",
                font=_font(True, 25, bold=True),
                fill=ink,
            )

    # Footer band
    band_y = H - margin - 235
    d.line([margin + 40, band_y, W - margin - 40, band_y], fill=ink, width=3)
    if kind == "countdown" and race.get("weeks_out") is not None and race["weeks_out"] >= 0:
        big = f"{race['weeks_out']:.0f} WEEKS OUT"
        sub = (
            "THE FULL TRAINING WINDOW IS OPEN"
            if race["weeks_out"] >= 12
            else "SHORT RUNWAY. STRUCTURE WHAT'S LEFT."
        )
    else:
        big = f"SCORED {score}/100"
        sub = "FREE PREP KIT + FULL PROFILE AT LINK IN BIO"

    if brand == "xcski":
        # Sledge-stores rule: splash fill with ink text on top for crisp contrast
        bf = _font(True, 56, bold=True)
        bw = d.textlength(big, font=bf)
        d.rectangle([margin + 40, band_y + 24, margin + 40 + bw + 32, band_y + 102], fill=b["accent"])
        d.text((margin + 56, band_y + 34), big, font=bf, fill=ink)
    else:
        d.text((margin + 40, band_y + 28), big, font=_font(True, 60, bold=True), fill=b["accent"])

    d.text((margin + 40, band_y + 122), sub, font=_font(True, 26, bold=True), fill=ink)
    d.text(
        (margin + 40, H - margin - 58),
        b["site"].replace("https://", "") + "  ·  free race profile + prep kit",
        font=_font(True, 24, bold=False),
        fill=ink,
    )

    dest_dir = out_dir or CARD_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / f"{date.today().isoformat()}-{brand}-{race['slug']}-{kind}.png"
    img.save(out)
    return out


def render_riders_say_card(race: dict, brand: str, out_dir: Path | None = None) -> Path | None:
    """Render a RIDERS SAY receipt card from real curated youtube_data.quotes."""
    quotes = race.get("rider_quotes") or []
    if not quotes:
        return None
    q = quotes[0]
    quote_text = q["text"].strip()
    channel = q.get("source_channel") or "Rider Report"

    b = BRANDS[brand]
    img = Image.new("RGB", (W, H), b["bg"])
    d = ImageDraw.Draw(img)
    ink = b["ink"]
    margin = _draw_frame(d, b, tag_right="RIDERS SAY")

    # Race header + score pill
    score = race.get("score")
    y = margin + 136
    title_f = _font(False, 72, bold=True)
    for line in _wrap(d, race["name"].upper(), title_f, W - 2 * margin - 80)[:2]:
        d.text((margin + 40, y), line, font=title_f, fill=ink)
        y += 84

    vit_full = _format_vitals_line(race, brand, include_location=True)
    vit_short = _format_vitals_line(race, brand, include_location=False)
    pf = _font(True, 24, bold=True)
    max_pill_w = W - 2 * margin - 80
    pill_text = f" SCORED {score}/100  ·  {vit_full} "
    if d.textlength(pill_text, font=pf) + 20 > max_pill_w:
        pill_text = f" SCORED {score}/100  ·  {vit_short} "
    pw = min(max_pill_w, d.textlength(pill_text, font=pf) + 20)
    d.rectangle([margin + 40, y + 12, margin + 40 + pw, y + 58], fill=b["chip_bg"])
    d.text((margin + 50, y + 22), pill_text, font=pf, fill=b["chip_ink"])
    y += 108

    # Auto-fit quote font size so full quote + closing quote mark never clip
    full_quote = f"\u201c{quote_text}\u201d"
    max_q_w = W - 2 * margin - 130
    chosen_size, q_lines = 46, []
    for sz in (48, 44, 40, 36):
        test_f = _font(False, sz, bold=False, italic=True)
        wrapped = _wrap(d, full_quote, test_f, max_q_w)
        if len(wrapped) * int(sz * 1.35) <= 520:
            chosen_size, q_lines = sz, wrapped
            break
    else:
        chosen_size = 34
        q_lines = _wrap(d, full_quote, _font(False, chosen_size, bold=False, italic=True), max_q_w)[:11]

    qf = _font(False, chosen_size, bold=False, italic=True)
    line_h = int(chosen_size * 1.35)
    bar_h = len(q_lines) * line_h + 76
    d.rectangle([margin + 40, y, margin + 54, y + bar_h], fill=b["accent"])
    qy = y + 8
    for line in q_lines:
        d.text((margin + 82, qy), line, font=qf, fill=ink)
        qy += line_h

    d.text((margin + 82, qy + 20), f"— {channel.upper()} (YOUTUBE RACE REPORT)", font=_font(True, 24, bold=True), fill=ink)

    # Footer
    band_y = H - margin - 180
    d.line([margin + 40, band_y, W - margin - 40, band_y], fill=ink, width=3)
    d.text((margin + 40, band_y + 28), "MARKETING PROMISES. RIDERS REPORT.", font=_font(True, 34, bold=True), fill=b.get("accent_on_light") or b["accent"])
    d.text(
        (margin + 40, band_y + 92),
        f"{b['site'].replace('https://', '')}/race/{race['slug']}/",
        font=_font(True, 24, bold=False),
        fill=ink,
    )

    dest_dir = out_dir or CARD_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / f"{date.today().isoformat()}-{brand}-{race['slug']}-riders-say.png"
    img.save(out)
    return out


def render_rankings_carousel(
    brand: str,
    mode: str = "top",
    limit: int = 5,
    out_dir: Path | None = None,
) -> tuple[list[Path], list[dict]]:
    """Render a 2-slide IG portrait carousel (cover + ranked 5-race table)."""
    b = BRANDS[brand]
    races = []
    race_dir = b["root"] / "race-data"
    if not race_dir.is_dir():
        return [], []
    for p in sorted(race_dir.glob("*.json")):
        if p.stem.startswith("_"):
            continue
        r = load_race(p.stem, brand)
        if r and isinstance(r.get("score"), (int, float)):
            races.append(r)

    if mode == "bottom":
        races.sort(key=lambda r: (r["score"], r["name"]))
        headline = f"LOWEST-SCORED {b['label'].split()[0]} RACES"
        sub = "A DATABASE WHERE EVERYTHING SCORES 85 IS A BROCHURE."
    else:
        races.sort(key=lambda r: (-r["score"], r["name"]))
        headline = f"TOP {limit} HIGHEST-SCORED {b['label'].split()[0]} RACES"
        sub = f"SAME {b['criteria_count']} CRITERIA. PUBLISHED IN PUBLIC."

    picks = races[:limit]
    if not picks:
        return [], []

    dest_dir = out_dir or CARD_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = date.today().isoformat()
    paths: list[Path] = []

    # Slide 1: Cover
    img1 = Image.new("RGB", (W, H), b["bg"])
    d1 = ImageDraw.Draw(img1)
    ink = b["ink"]
    margin = _draw_frame(d1, b, tag_right="SLIDE 1 / 2")

    hf = _font(False, 92, bold=True)
    y = margin + 210
    for line in _wrap(d1, headline, hf, W - 2 * margin - 80)[:4]:
        d1.text((margin + 40, y), line, font=hf, fill=ink)
        y += 108

    d1.rectangle([margin + 40, y + 36, margin + 260, y + 48], fill=b["accent"])
    sf = _font(True, 32, bold=True)
    sy = y + 84
    for line in _wrap(d1, sub, sf, W - 2 * margin - 80):
        d1.text((margin + 40, sy), line, font=sf, fill=ink)
        sy += 46

    band_y = H - margin - 165
    d1.line([margin + 40, band_y, W - margin - 40, band_y], fill=ink, width=3)
    d1.text((margin + 40, band_y + 30), "SWIPE FOR THE NUMBERS  →", font=_font(True, 40, bold=True), fill=b.get("accent_on_light") or b["accent"])
    d1.text((margin + 40, band_y + 98), f"{b['site'].replace('https://', '')}  ·  {len(races)} races scored", font=_font(True, 24, bold=False), fill=ink)

    p1 = dest_dir / f"{stamp}-{brand}-rankings-{mode}-slide1.png"
    img1.save(p1)
    paths.append(p1)

    # Slide 2: Ranked list
    img2 = Image.new("RGB", (W, H), b["bg"])
    d2 = ImageDraw.Draw(img2)
    margin = _draw_frame(d2, b, tag_right="SLIDE 2 / 2")

    d2.text((margin + 40, margin + 126), headline, font=_font(True, 30, bold=True), fill=ink)
    y = margin + 190
    for idx, r in enumerate(picks, start=1):
        d2.rectangle([margin + 40, y, W - margin - 40, y + 160], fill=b["surface"], outline=ink, width=3)
        # Rank + score block
        d2.text((margin + 64, y + 18), f"#{idx}", font=_font(True, 28, bold=True), fill=b.get("accent_on_light") or b["accent"])
        score_str = str(r["score"])
        sc_f = _font(False, 76, bold=True)
        sw = d2.textlength(score_str, font=sc_f)
        d2.text((W - margin - 68 - sw, y + 26), score_str, font=sc_f, fill=ink)
        d2.text((W - margin - 118, y + 114), "/ 100", font=_font(True, 22, bold=False), fill=ink)
        # Race name + clean vitals (no mid-word truncation)
        r_name = r["name"] if len(r["name"]) <= 28 else r["name"][:27].rstrip() + "…"
        d2.text((margin + 64, y + 54), r_name, font=_font(False, 40, bold=True), fill=ink)
        vit = _format_vitals_line(r, brand, include_location=False)
        d2.text((margin + 64, y + 112), vit, font=_font(True, 21, bold=False), fill=ink)
        y += 182

    d2.text(
        (margin + 40, H - margin - 62),
        f"Full rankings + free prep kits: {b['site'].replace('https://', '')}",
        font=_font(True, 24, bold=True),
        fill=ink,
    )
    p2 = dest_dir / f"{stamp}-{brand}-rankings-{mode}-slide2.png"
    img2.save(p2)
    paths.append(p2)
    return paths, picks


def render_endure_card(variant: str = "stack", out_dir: Path | None = None) -> Path:
    """Render Charter-compliant Endure Labs social card (zero competitor names).

    variant='stack': Five separate tools (~$899+/yr) vs Endure Labs ($199/yr = $16.58/mo)
    variant='audit': "Know when to go." free /second-opinion readiness & audit card
    variant='coaches': "$0 coach platform fee · Coach 40 athletes in the time of 10"
    """
    b = BRANDS["endure"]
    img = Image.new("RGB", (W, H), b["bg"])
    d = ImageDraw.Draw(img)
    ink = b["ink"]
    cobalt = b["accent"]
    tag = "FOR COACHES" if variant == "coaches" else "KNOW WHEN TO GO."
    margin = _draw_frame(d, b, label_override="ENDURE LABS", tag_right=tag)

    if variant == "coaches":
        y = margin + 148
        hf = _font(False, 86, bold=True)
        for line in _wrap(d, "SEE THE ROSTER. KEEP THE JUDGMENT.", hf, W - 2 * margin - 80):
            d.text((margin + 40, y), line, font=hf, fill=ink)
            y += 96

        y += 24
        pillars = [
            ("$0 PLATFORM FEE", "Coach accounts are free. Zero per-athlete software fee."),
            ("40 IN THE TIME OF 10", "One review surface for plans, readiness, and completed work."),
            ("YOUR METHODOLOGY", "Endure surfaces what changed. You keep the final say."),
        ]
        for head, body in pillars:
            d.rectangle([margin + 40, y, W - margin - 40, y + 126], fill=b["surface"], outline=ink, width=3)
            d.text((margin + 64, y + 20), head, font=_font(True, 28, bold=True), fill=cobalt)
            d.text((margin + 64, y + 66), body, font=_font(False, 27, bold=False), fill=ink)
            y += 146

        band_y = H - margin - 205
        d.line([margin + 40, band_y, W - margin - 40, band_y], fill=ink, width=3)
        d.text((margin + 40, band_y + 26), "CREATE A FREE COACH ACCOUNT", font=_font(True, 44, bold=True), fill=cobalt)
        d.text((margin + 40, band_y + 96), "endurelabs.app/coaches  ·  wholesale roster seats optional", font=_font(True, 24, bold=True), fill=ink)
    elif variant == "audit":
        y = margin + 150
        hf = _font(False, 86, bold=True)
        for line in _wrap(d, "DATA WITHOUT A DECISION IS JUST HOMEWORK.", hf, W - 2 * margin - 80):
            d.text((margin + 40, y), line, font=hf, fill=ink)
            y += 96

        y += 28
        # Signal pills: GO / CAUTION / REST from BRAND_GUIDELINES.md
        signals = [
            ("GO", b["go"], "Green light for the key session."),
            ("CAUTION", b["caution"], "Modify intensity before digging a hole."),
            ("REST", b["rest"], "Protect next week instead of forcing today."),
        ]
        for label, color, desc in signals:
            d.rectangle([margin + 40, y, W - margin - 40, y + 112], fill=b["surface"], outline=ink, width=3)
            d.rectangle([margin + 60, y + 26, margin + 230, y + 86], fill=color)
            d.text((margin + 80, y + 38), label, font=_font(True, 30, bold=True), fill="#fafaf8")
            d.text((margin + 256, y + 40), desc, font=_font(False, 28, bold=False), fill=ink)
            y += 132

        band_y = H - margin - 210
        d.line([margin + 40, band_y, W - margin - 40, band_y], fill=ink, width=3)
        d.text((margin + 40, band_y + 26), "FREE TRAINING AUDIT", font=_font(True, 52, bold=True), fill=cobalt)
        d.text((margin + 40, band_y + 98), "endurelabs.app/second-opinion  ·  14-day free trial ($199/yr)", font=_font(True, 24, bold=True), fill=ink)
    else:
        y = margin + 136
        d.text((margin + 40, y), "ONE PLAN. FIVE CATEGORIES.", font=_font(True, 26, bold=True), fill=cobalt)
        y += 46
        hf = _font(False, 72, bold=True)
        for line in _wrap(d, "FIVE SEPARATE TOOLS RUN ~$899/YR. ENDURE LABS IS $199/YR.", hf, W - 2 * margin - 80):
            d.text((margin + 40, y), line, font=hf, fill=ink)
            y += 82

        rows = [
            ("Adaptive training calendar & plan", "~$240/yr"),
            ("Daily & race fueling guidance", "~$300/yr"),
            ("Endurance strength programming", "~$180/yr"),
            ("Power & performance analytics", "~$179/yr"),
            ("Readiness check-in & advisor", "Separate app"),
        ]
        y += 28
        for cat, typical in rows:
            d.rectangle([margin + 40, y, W - margin - 40, y + 92], fill=b["surface"], outline=ink, width=2)
            d.text((margin + 64, y + 28), cat, font=_font(False, 30, bold=True), fill=ink)
            d.text((W - margin - 280, y + 30), typical, font=_font(True, 26, bold=False), fill=b["charcoal"])
            y += 104

        # Total highlight row
        y += 8
        d.rectangle([margin + 40, y, W - margin - 40, y + 108], fill=ink)
        d.text((margin + 64, y + 30), "5-APP STACK: ~$899+/YR", font=_font(True, 28, bold=True), fill="#fafaf8")
        d.text((W - margin - 420, y + 30), "ENDURE: $16.58/MO", font=_font(True, 30, bold=True), fill="#fafaf8")

        d.text(
            (margin + 40, H - margin - 68),
            "endurelabs.app/pricing  ·  14-day free trial ($199/yr or $24/mo)",
            font=_font(True, 23, bold=True),
            fill=cobalt,
        )

    dest_dir = out_dir or CARD_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / f"{date.today().isoformat()}-endure-{variant}.png"
    img.save(out)
    return out


def load_pain_points(brand: str | None = None) -> list[dict]:
    """Load evergreen Big->Medium->Small pain-point contrast entries (zero competitor names)."""
    if not PAIN_POINT_BANK.exists():
        return []
    items = json.loads(PAIN_POINT_BANK.read_text(encoding="utf-8")).get("pain_points", [])
    if brand:
        return [i for i in items if i.get("brand") == brand]
    return items


def get_pain_point(pp_id: str) -> dict | None:
    return next((i for i in load_pain_points() if i.get("id") == pp_id), None)


def render_pain_point_card(item: dict, out_dir: Path | None = None) -> Path:
    """Render a 1080x1350 Big/Med/Small contrast card: Typical Tools vs. What We Ship."""
    brand = item["brand"]
    b = BRANDS[brand]
    img = Image.new("RGB", (W, H), b["bg"])
    d = ImageDraw.Draw(img)
    ink = b["ink"]
    accent_text = b.get("accent_on_light") or b["accent"]
    tier_labels = {
        "big": "BIG · MACRO PAIN POINT",
        "med": "MED · WORKFLOW PAIN POINT",
        "small": "SMALL · DAILY FRICTION",
    }
    margin = _draw_frame(d, b, tag_right=tier_labels.get(item.get("tier", "big"), "PAIN POINT"))

    # Headline
    y = margin + 136
    hf = _font(False, 64, bold=True)
    for line in _wrap(d, item["title"].upper(), hf, W - 2 * margin - 80)[:3]:
        d.text((margin + 40, y), line, font=hf, fill=ink)
        y += 74

    # Box 1: What typical tools/sites do
    y += 22
    box1_h = 265
    d.rectangle([margin + 40, y, W - margin - 40, y + box1_h], fill=b["surface"], outline=ink, width=2)
    d.text((margin + 66, y + 22), "WHAT TYPICAL TOOLS DO", font=_font(True, 23, bold=True), fill=ink)
    tf = _font(False, 32, bold=False)
    ty = y + 66
    for line in _wrap(d, item["others"], tf, W - 2 * margin - 132)[:5]:
        d.text((margin + 66, ty), line, font=tf, fill=ink)
        ty += 40

    # Box 2: What we ship (accent stripe + bold outline)
    y += box1_h + 26
    box2_h = 315
    d.rectangle([margin + 40, y, W - margin - 40, y + box2_h], fill=b["bg"], outline=ink, width=4)
    d.rectangle([margin + 40, y, margin + 56, y + box2_h], fill=b["accent"])
    d.text((margin + 80, y + 24), f"WHAT {b['label']} SHIPS", font=_font(True, 24, bold=True), fill=accent_text)
    sf = _font(False, 33, bold=True)
    sy = y + 68
    for line in _wrap(d, item["ours"], sf, W - 2 * margin - 150)[:5]:
        d.text((margin + 80, sy), line, font=sf, fill=ink)
        sy += 44

    # Footer
    band_y = H - margin - 140
    d.line([margin + 40, band_y, W - margin - 40, band_y], fill=ink, width=3)
    route = item.get("route", "/")
    full_path = f"{b['site'].replace('https://', '')}{route}"
    d.text((margin + 40, band_y + 24), full_path[:54], font=_font(True, 28, bold=True), fill=accent_text)
    d.text(
        (margin + 40, band_y + 76),
        "Built for endurance athletes & coaches · Zero dark patterns",
        font=_font(True, 22, bold=False),
        fill=ink,
    )

    dest_dir = out_dir or CARD_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / f"{date.today().isoformat()}-pain-point-{item['id']}.png"
    img.save(out)
    return out


def pain_point_post_text(item: dict) -> dict[str, str]:
    """Platform-specific copy for a Big/Med/Small pain-point contrast post."""
    brand = item["brand"]
    b = BRANDS[brand]
    base_url = f"{b['site']}{item.get('route', '/')}"
    campaign = f"pain_point_{item.get('tier', 'big')}"
    url_x = utm_url(base_url, "x", campaign)
    url_sub = utm_url(base_url, "substack_notes", campaign)
    hook = item["hook"]
    x = f"{hook} {url_x}"
    ig = (
        f"{item['title']}\n\n"
        f"Typical tools: {item['others']}\n\n"
        f"{b['label'].title()}: {item['ours']}\n\n"
        f"Link in bio ({b['site'].replace('https://', '')})."
    )
    sub = f"{hook} {url_sub}"
    return {"x": x, "instagram_caption": ig, "substack_note": sub}


def render_receipt_card(receipt_id: str, out_dir: Path | None = None) -> tuple[Path, dict] | tuple[None, None]:
    """Render a Gravel God consented coaching receipt card ONLY when GG_RECEIPTS_PATH is set.

    Uses the exact same wordpress/receipts_data.load_ledger('gravelgod') production gate
    as generate_coaching.py — never reads fallback paths and never embeds private fields.
    """
    receipts_path = os.environ.get("GG_RECEIPTS_PATH", "").strip()
    if not receipts_path:
        return None, None
    wp_dir = str(GRAVEL_ROOT / "wordpress")
    if wp_dir not in sys.path:
        sys.path.insert(0, wp_dir)
    import receipts_data  # noqa: E402

    ledger = receipts_data.load_ledger("gravelgod")
    match = next((r for r in ledger.receipts if r.id == receipt_id and r.quote), None)
    if not match:
        return None, None

    b = BRANDS["gravel"]
    img = Image.new("RGB", (W, H), b["bg"])
    d = ImageDraw.Draw(img)
    ink = b["ink"]
    margin = _draw_frame(d, b, tag_right="ATHLETE RECEIPT")

    d.text((margin + 40, margin + 136), "WHAT COACHED ATHLETES ACTUALLY SEND", font=_font(True, 28, bold=True), fill=b["accent"])

    # Auto-fit quote font size so full consented quote + closing quote mark never clip
    y = margin + 210
    full_quote = f"\u201c{match.quote}\u201d"
    max_q_w = W - 2 * margin - 135
    chosen_size, q_lines = 44, []
    for sz in (50, 46, 42, 38, 34):
        test_f = _font(False, sz, bold=False, italic=True)
        wrapped = _wrap(d, full_quote, test_f, max_q_w)
        if len(wrapped) * int(sz * 1.34) <= 580:
            chosen_size, q_lines = sz, wrapped
            break
    else:
        chosen_size = 32
        q_lines = _wrap(d, full_quote, _font(False, chosen_size, bold=False, italic=True), max_q_w)[:13]

    qf = _font(False, chosen_size, bold=False, italic=True)
    line_h = int(chosen_size * 1.34)
    bar_h = len(q_lines) * line_h + 76
    d.rectangle([margin + 40, y, margin + 54, y + bar_h], fill=b["accent"])
    qy = y + 8
    for line in q_lines:
        d.text((margin + 84, qy), line, font=qf, fill=ink)
        qy += line_h

    byline = f"— {match.public_name.upper()}"
    if match.coached_since:
        byline += f"  ·  COACHED SINCE {_format_month_year(match.coached_since)}"
    d.text((margin + 84, qy + 20), byline, font=_font(True, 26, bold=True), fill=ink)

    band_y = H - margin - 220
    d.line([margin + 40, band_y, W - margin - 40, band_y], fill=ink, width=3)
    d.text((margin + 40, band_y + 26), "1:1 COACHING · ENDURE LABS INCLUDED", font=_font(True, 36, bold=True), fill=b["accent"])
    d.text(
        (margin + 40, band_y + 92),
        "Start with a $150 Training Audit — credited in full to Mid/Max within 14 days.",
        font=_font(False, 26, bold=False),
        fill=ink,
    )
    d.text((margin + 40, H - margin - 58), "gravelgodcycling.com/coaching/", font=_font(True, 24, bold=True), fill=ink)

    dest_dir = out_dir or CARD_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / f"{date.today().isoformat()}-gravel-receipt-{match.id}.png"
    img.save(out)
    meta = {"id": match.id, "public_name": match.public_name, "quote": match.quote}
    return out, meta


def post_text(race: dict, brand: str, kind: str) -> dict[str, str]:
    """Per-platform copy in brand voice with platform-specific UTMs and funnel links."""
    b = BRANDS[brand]
    base_profile = f"{b['site']}/race/{race['slug']}/"
    base_prep = f"{b['site']}/race/{race['slug']}/prep-kit/"
    campaign = f"db_{kind}"
    url_x = utm_url(base_profile, "x", campaign)
    url_prep_x = utm_url(base_prep, "x", campaign)
    url_sub = utm_url(base_profile, "substack_notes", campaign)
    w = race.get("weeks_out")
    crit = b["criteria_count"]

    if brand == "gravel":
        if kind == "countdown":
            x = (
                f"{race['name']} is {w:.0f} weeks out. That's the training window you can't "
                f"cram later. Scored {race['score']}/100 across {crit} criteria. Free profile "
                f"+ prep kit: {url_prep_x}"
            )
            ig = (
                f"{race['name']}: {w:.0f} weeks out.\n\nThe base-building window is open — "
                f"it's the one part of race prep you can't buy back in the final month. We "
                f"scored it {race['score']}/100 on the same {crit} criteria as every race in "
                f"the database.\n\nFree race profile + prep kit at the link in bio."
            )
            sub = x.replace(url_prep_x, url_sub)
        elif kind == "riders_say" and race.get("rider_quotes"):
            q = race["rider_quotes"][0]
            x = (
                f"What riders actually say about {race['name']} ({race['score']}/100): "
                f"\"{q['text'][:135]}\" — {q.get('source_channel', 'Rider Report')}. "
                f"Full breakdown: {url_x}"
            )
            ig = (
                f"{race['name']} — {race['score']}/100.\n\n"
                f"\"{q['text']}\"\n— {q.get('source_channel', 'Rider Report')}\n\n"
                f"Marketing copy promises everything. Rider reports tell the truth. Full profile free — link in bio."
            )
            sub = x.replace(url_x, url_sub)
        else:
            x = (
                f"We gave {race['name']} a {race['score']}/100. Not an insult — a ruler. "
                f"Same {crit} criteria for every gravel race, in public: {url_x}"
            )
            ig = (
                f"{race['name']}: {race['score']}/100.\n\nA rating system is only useful if "
                f"it's willing to be honest. Same {crit} criteria for the 97s and the 36s alike.\n\n"
                f"Full breakdown + free prep kit — link in bio."
            )
            sub = x.replace(url_x, url_sub)
    elif brand == "xcski":
        if kind == "countdown":
            x = (
                f"{race['name']} is {w:.0f} weeks out. You can't fake ski-specific durability "
                f"in January. Scored {race['score']}/100 across {crit} Nordic criteria. "
                f"Profile + prep kit: {url_prep_x}"
            )
            ig = (
                f"{race['name']} — {w:.0f} weeks out.\n\nAerobic base and double-pole "
                f"durability take months, not weeks. We scored this one {race['score']}/100 "
                f"on the same {crit} criteria as all 227 Nordic races.\n\nFree prep kit — link in bio."
            )
            sub = x.replace(url_prep_x, url_sub)
        else:
            x = (
                f"{race['name']}: {race['score']}/100 on our {crit}-criteria Nordic rubric. "
                f"Snow reliability, course, logistics, value — all in public: {url_x}"
            )
            ig = (
                f"{race['name']}: {race['score']}/100.\n\n227 cross-country ski marathons "
                f"on the exact same {crit}-criteria ruler.\n\nFull profile + free prep kit — link in bio."
            )
            sub = x.replace(url_x, url_sub)
    else:  # road
        if kind == "countdown":
            x = (
                f"{race['name']}: {w:.0f} weeks out. Base does not compress. Scored "
                f"{race['score']}/100 on the published {crit}-criteria rubric. "
                f"Climb pacing & profile: {url_x}"
            )
            ig = (
                f"{race['name']} — {w:.0f} weeks out.\n\nThe weeks lost to waiting come off "
                f"the front of a plan, and the front is where aerobic volume lives.\n\n"
                f"Scored {race['score']}/100. Rubric public. Link in bio."
            )
            sub = x.replace(url_x, url_sub)
        else:
            x = (
                f"{race['name']}: {race['score']}/100. Same ruler as every road event we rate. "
                f"Rubric public: {url_x}"
            )
            ig = (
                f"{race['name']}: {race['score']}/100.\n\nA database where everything scores "
                f"85 is a brochure. Rubric public — check our work. Link in bio."
            )
            sub = x.replace(url_x, url_sub)

    return {"x": x, "instagram_caption": ig, "substack_note": sub}


def endure_post_text(variant: str) -> dict[str, str]:
    """Charter-compliant Endure Labs social copy (zero competitor names)."""
    if variant == "coaches":
        url_x = utm_url("https://endurelabs.app/coaches", "x", "endure_coaches")
        url_sub = utm_url("https://endurelabs.app/coaches", "substack_notes", "endure_coaches")
        x = (
            f"Coaches shouldn't pay software taxes to scale their roster. Endure Labs has "
            f"$0 coach platform fees, zero per-athlete software fees, and is built to coach "
            f"40 athletes in the time of 10: {url_x}"
        )
        ig = (
            "See the roster. Keep the judgment.\n\n"
            "$0 coach platform fee. Zero per-athlete software fee. Endure Labs pulls each "
            "athlete's plan, completed work, and daily readiness into one review surface — "
            "built to coach 40 athletes in the time of 10.\n\nLink in bio."
        )
        sub = x.replace(url_x, url_sub)
    elif variant == "audit":
        url_x = utm_url("https://endurelabs.app/second-opinion", "x", "endure_audit")
        url_sub = utm_url("https://endurelabs.app/second-opinion", "substack_notes", "endure_audit")
        x = (
            f"Most athletes don't have a data problem — they have a decision problem. "
            f"Run a free Second Opinion training audit before your next build: {url_x}"
        )
        ig = (
            "Know when to go.\n\n"
            "Most training tools hand you charts and leave you guessing whether today is "
            "a GO, CAUTION, or REST day. Run a free training audit — or start a 14-day free "
            "trial ($199/yr = $16.58/mo).\n\nLink in bio."
        )
        sub = x.replace(url_x, url_sub)
    else:
        url_x = utm_url("https://endurelabs.app/pricing", "x", "endure_stack", {"interval": "year"})
        url_sub = utm_url("https://endurelabs.app/pricing", "substack_notes", "endure_stack", {"interval": "year"})
        x = (
            f"Five separate training tools run ~$899/yr — and none of them share the same plan. "
            f"Endure Labs puts planning, fueling, strength, analytics, and daily readiness in one "
            f"place for $199/yr ($16.58/mo), 14-day free trial: {url_x}"
        )
        ig = (
            "Five separate tools run ~$899/yr. Endure Labs is $199/yr ($16.58/mo).\n\n"
            "Adaptive plan, race fueling, endurance strength, power analytics, and daily readiness "
            "sharing the same calendar — instead of five disconnected subscriptions.\n\n"
            "14-day free trial at the link in bio."
        )
        sub = x.replace(url_x, url_sub)
    return {"x": x, "instagram_caption": ig, "substack_note": sub}


def rankings_post_text(brand: str, mode: str, picks: list[dict]) -> dict[str, str]:
    """Copy for a 2-slide Tier Rankings IG carousel / X list post."""
    b = BRANDS[brand]
    campaign = f"db_rankings_{mode}"
    url_x = utm_url(f"{b['site']}/", "x", campaign)
    url_sub = utm_url(f"{b['site']}/", "substack_notes", campaign)
    lines = [f"{i}. {r['name']} — {r['score']}/100" for i, r in enumerate(picks, start=1)]
    header = (
        f"Lowest-scored {b['label'].title()} events (same ruler, in public):"
        if mode == "bottom"
        else f"Top {len(picks)} highest-scored {b['label'].title()} events:"
    )
    x = f"{header}\n" + "\n".join(lines) + f"\n\nFull database: {url_x}"
    ig = f"{header}\n\n" + "\n".join(lines) + "\n\nSwipe for the breakdown. Full database + free prep kits at the link in bio."
    sub = x.replace(url_x, url_sub)
    return {"x": x, "instagram_caption": ig, "substack_note": sub}


def _brand_race_dates(brand: str) -> dict[str, str]:
    """Return {slug: YYYY-MM-DD} for a race brand from race-dates.json or race-data/*.json."""
    b = BRANDS[brand]
    dates_file = b["root"] / "web" / "race-dates.json"
    if dates_file.exists():
        return json.loads(dates_file.read_text())
    out: dict[str, str] = {}
    race_dir = b["root"] / "race-data"
    if not race_dir.is_dir():
        return out
    for p in sorted(race_dir.glob("*.json")):
        if p.stem.startswith("_"):
            continue
        raw = json.loads(p.read_text())
        vitals = raw.get("race", raw).get("vitals") or {}
        iso = _parse_iso_date(vitals)
        if iso:
            out[p.stem] = iso
    return out


def countdown_candidates(
    window: tuple[float, float] = (15.5, 16.49),
    fallback_window: tuple[float, float] = (7.5, 8.49),
    brands: tuple[str, ...] = RACE_BRANDS,
    today: date | None = None,
) -> list[dict]:
    """Races entering the 16-week window (with 8-week fallback per spec) across all 3 race brands."""
    ref_day = today or date.today()
    out: list[dict] = []
    for brand in brands:
        if not (BRANDS[brand]["root"] / "race-data").is_dir():
            continue
        dates = _brand_race_dates(brand)
        brand_hits: list[dict] = []
        for win in (window, fallback_window):
            for slug, iso in dates.items():
                try:
                    wk = (date.fromisoformat(iso) - ref_day).days / 7
                except ValueError:
                    continue
                if win[0] <= wk <= win[1]:
                    race = load_race(slug, brand, today=ref_day)
                    if race and race.get("score"):
                        brand_hits.append(race)
            if brand_hits:
                break
        out.extend(brand_hits)
    return out


def _pick_daily_score_reveal(brand: str, ref_day: date) -> dict | None:
    """Deterministically pick a scored race for a brand when it has no countdown hit today."""
    race_dir = BRANDS[brand]["root"] / "race-data"
    if not race_dir.is_dir():
        return None
    slugs = sorted(p.stem for p in race_dir.glob("*.json") if not p.stem.startswith("_"))
    if not slugs:
        return None
    start = ref_day.toordinal() % len(slugs)
    for offset in range(len(slugs)):
        r = load_race(slugs[(start + offset) % len(slugs)], brand, today=ref_day)
        if r and isinstance(r.get("score"), (int, float)):
            return r
    return None


def build_daily_pack(today: date | None = None, out_dir: Path | None = None) -> list[dict]:
    """Build a balanced daily 4-company publishing pack (Endure, Gravel God, Roadie Labs, XC Ski Labs).

    Guarantees at least one ready-to-post item for every one of the 4 companies whenever
    that brand's data directory is present.
    """
    ref_day = today or date.today()
    queue: list[dict] = []

    # 1. Endure Labs (endurelabs.app) — daily rotation across stack / audit / coaches
    endure_variants = ("stack", "audit", "coaches")
    e_var = endure_variants[ref_day.toordinal() % len(endure_variants)]
    e_card = render_endure_card(e_var, out_dir=out_dir)
    queue.append({
        "kind": f"endure_{e_var}",
        "brand": "endure",
        "company": "endurelabs.app",
        "slug": e_var,
        "card": _rel_card_path(e_card),
        "text": endure_post_text(e_var),
        "funnel_links": funnel_links("endure", campaign=f"endure_{e_var}"),
        "auto_publish": True,
    })

    # 2. Countdown candidates across all 3 race brands (capped to 2 per brand)
    by_brand_counts: dict[str, int] = {}
    for race in countdown_candidates(today=ref_day):
        br = race["brand"]
        if by_brand_counts.get(br, 0) >= 2:
            continue
        card = render_card(race, br, "countdown", out_dir=out_dir)
        queue.append({
            "kind": "countdown",
            "brand": br,
            "company": BRANDS[br]["site"].replace("https://", ""),
            "slug": race["slug"],
            "race": race["name"],
            "card": _rel_card_path(card),
            "text": post_text(race, br, "countdown"),
            "funnel_links": funnel_links(br, race["slug"], "db_countdown"),
            "auto_publish": not bool(race.get("quip")),
        })
        by_brand_counts[br] = by_brand_counts.get(br, 0) + 1

    # 2b. Guarantee every available race brand (gravel, road, xcski) gets a daily post
    for br in RACE_BRANDS:
        if by_brand_counts.get(br, 0) > 0:
            continue
        fallback = _pick_daily_score_reveal(br, ref_day)
        if fallback:
            card = render_card(fallback, br, "score", out_dir=out_dir)
            queue.append({
                "kind": "score",
                "brand": br,
                "company": BRANDS[br]["site"].replace("https://", ""),
                "slug": fallback["slug"],
                "race": fallback["name"],
                "card": _rel_card_path(card),
                "text": post_text(fallback, br, "score"),
                "funnel_links": funnel_links(br, fallback["slug"], "db_score"),
                "auto_publish": not bool(fallback.get("quip")),
            })
            by_brand_counts[br] = 1

    # 3. One Gravel God RIDERS SAY receipt card (curated YouTube intel)
    rs_race = load_race("unbound-200", "gravel", today=ref_day)
    if rs_race and rs_race.get("rider_quotes"):
        rs_card = render_riders_say_card(rs_race, "gravel", out_dir=out_dir)
        if rs_card:
            queue.append({
                "kind": "riders_say",
                "brand": "gravel",
                "company": "gravelgodcycling.com",
                "slug": rs_race["slug"],
                "race": rs_race["name"],
                "card": _rel_card_path(rs_card),
                "text": post_text(rs_race, "gravel", "riders_say"),
                "funnel_links": funnel_links("gravel", rs_race["slug"], "db_riders_say"),
                "auto_publish": True,
            })

    # 4. One 2-slide Tier Rankings IG carousel (rotates across available race brands)
    avail_race_brands = [b for b in RACE_BRANDS if (BRANDS[b]["root"] / "race-data").is_dir()]
    if avail_race_brands:
        rank_brand = avail_race_brands[ref_day.toordinal() % len(avail_race_brands)]
        rank_mode = "top" if ref_day.toordinal() % 2 == 0 else "bottom"
        slides, picks = render_rankings_carousel(rank_brand, mode=rank_mode, limit=5, out_dir=out_dir)
        if slides:
            queue.append({
                "kind": "rankings_carousel",
                "brand": rank_brand,
                "company": BRANDS[rank_brand]["site"].replace("https://", ""),
                "slug": f"rankings-{rank_mode}",
                "mode": rank_mode,
                "cards": [_rel_card_path(p) for p in slides],
                "text": rankings_post_text(rank_brand, rank_mode, picks),
                "funnel_links": funnel_links(rank_brand, campaign=f"db_rankings_{rank_mode}"),
                "auto_publish": True,
            })

    # 5. One rotating Big->Medium->Small evergreen pain-point contrast card (all 4 companies)
    all_pp = load_pain_points()
    if all_pp:
        pp = all_pp[ref_day.toordinal() % len(all_pp)]
        pp_card = render_pain_point_card(pp, out_dir=out_dir)
        pp_entry = {
            "kind": "pain_point",
            "brand": pp["brand"],
            "company": pp["company"],
            "slug": pp["id"],
            "tier": pp["tier"],
            "card": _rel_card_path(pp_card),
            "text": pain_point_post_text(pp),
            "funnel_links": funnel_links(pp["brand"], campaign=f"pain_point_{pp['tier']}"),
            "auto_publish": True,
        }
        if pp.get("clip_slug"):
            pp_entry["clip_slug"] = pp["clip_slug"]
        queue.append(pp_entry)

    return queue


def main() -> int:
    ap = argparse.ArgumentParser(description="Multi-brand Social Engine (GG / RL / XCSL / Endure)")
    ap.add_argument("--countdown", action="store_true", help="Generate today's 16w/8w countdown candidates")
    ap.add_argument("--daily-pack", action="store_true", help="Generate full cross-brand daily social pack")
    ap.add_argument("--card", metavar="SLUG", help="Render one countdown card")
    ap.add_argument("--score-reveal", metavar="SLUG", help="Render one score reveal card")
    ap.add_argument("--riders-say", metavar="SLUG", help="Render one RIDERS SAY receipt card")
    ap.add_argument("--rankings", action="store_true", help="Render a 2-slide Tier Rankings carousel")
    ap.add_argument("--mode", choices=["top", "bottom"], default="top")
    ap.add_argument("--endure", choices=["stack", "audit", "coaches"], help="Render an Endure Labs conversion card")
    ap.add_argument("--pain-point", metavar="ID", help="Render one Big/Med/Small pain-point contrast card")
    ap.add_argument("--receipt", metavar="ID", help="Render consented coaching receipt (requires GG_RECEIPTS_PATH)")
    ap.add_argument("--brand", choices=list(RACE_BRANDS), default="gravel")
    ap.add_argument("--preview", type=int, metavar="N", help="Render N sample cards per brand to ~/Downloads")
    args = ap.parse_args()

    if args.endure:
        card = render_endure_card(args.endure)
        texts = endure_post_text(args.endure)
        print(f"card:  {card}")
        print(f"x:     {texts['x']}")
        return 0

    if args.pain_point:
        pp = get_pain_point(args.pain_point)
        if not pp:
            print(f"unknown pain-point id {args.pain_point!r}")
            return 1
        card = render_pain_point_card(pp)
        texts = pain_point_post_text(pp)
        print(f"card:  {card}")
        print(f"x:     {texts['x']}")
        return 0

    if args.receipt:
        card, meta = render_receipt_card(args.receipt)
        if not card:
            print("receipt unavailable (set GG_RECEIPTS_PATH and verify approved receipt ID)")
            return 1
        print(f"card:  {card}")
        print(f"by:    {meta['public_name']}")
        return 0

    if args.rankings:
        slides, picks = render_rankings_carousel(args.brand, mode=args.mode)
        if not slides:
            print(f"no ranked races found for {args.brand}")
            return 1
        texts = rankings_post_text(args.brand, args.mode, picks)
        for s in slides:
            print(f"slide: {s}")
        print(f"x:\n{texts['x']}")
        return 0

    if args.riders_say:
        race = load_race(args.riders_say, args.brand)
        if not race:
            print(f"no race {args.riders_say!r} in {args.brand}")
            return 1
        card = render_riders_say_card(race, args.brand)
        if not card:
            print(f"no rider quotes for {args.riders_say!r} in {args.brand}")
            return 1
        texts = post_text(race, args.brand, "riders_say")
        print(f"card:  {card}")
        print(f"x:     {texts['x']}")
        return 0

    if args.preview:
        import random
        prev = Path.home() / "Downloads" / "social-cards-preview"
        prev.mkdir(parents=True, exist_ok=True)
        for brand in RACE_BRANDS:
            race_dir = BRANDS[brand]["root"] / "race-data"
            if not race_dir.is_dir():
                continue
            slugs = [p.stem for p in race_dir.glob("*.json") if not p.stem.startswith("_")]
            random.shuffle(slugs)
            done = 0
            for slug in slugs:
                r = load_race(slug, brand)
                if r and r.get("score") and r.get("weeks_out") and r["weeks_out"] > 0:
                    card = render_card(r, brand, "countdown" if done % 2 == 0 else "score")
                    dest = prev / card.name
                    dest.write_bytes(card.read_bytes())
                    print(f"  {dest}")
                    done += 1
                    if done >= args.preview:
                        break
        return 0

    if args.card or args.score_reveal:
        slug = args.card or args.score_reveal
        kind = "countdown" if args.card else "score"
        race = load_race(slug, args.brand)
        if not race:
            print(f"no race {slug!r} in {args.brand}")
            return 1
        card = render_card(race, args.brand, kind)
        texts = post_text(race, args.brand, kind)
        print(f"card:  {card}")
        print(f"x:     {texts['x']}")
        return 0

    if args.daily_pack:
        QUEUE_DIR.mkdir(parents=True, exist_ok=True)
        queue = build_daily_pack()
        qf = QUEUE_DIR / f"{date.today().isoformat()}.json"
        qf.write_text(json.dumps(queue, indent=2) + "\n")
        print(f"{len(queue)} daily-pack item(s) -> {qf}")
        for q in queue:
            target = q.get("card") or ", ".join(q.get("cards", []))
            print(f"  [{q['brand']}:{q['kind']}] {target}")
        return 0

    if args.countdown:
        cands = countdown_candidates()
        QUEUE_DIR.mkdir(parents=True, exist_ok=True)
        queue = []
        for race in cands:
            card = render_card(race, race["brand"], "countdown")
            queue.append({
                "kind": "countdown",
                "brand": race["brand"],
                "slug": race["slug"],
                "race": race["name"],
                "card": _rel_card_path(card),
                "text": post_text(race, race["brand"], "countdown"),
                "funnel_links": funnel_links(race["brand"], race["slug"], "db_countdown"),
                "auto_publish": not bool(race.get("quip")),
            })
        qf = QUEUE_DIR / f"{date.today().isoformat()}.json"
        qf.write_text(json.dumps(queue, indent=2) + "\n")
        print(f"{len(queue)} candidate(s) -> {qf}")
        for q in queue:
            print(f"  [{q['brand']}] {q['race']} — {q['card']}")
        return 0

    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
