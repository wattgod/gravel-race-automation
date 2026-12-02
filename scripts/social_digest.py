#!/usr/bin/env python3
"""4-Company Morning Social Digest Email (Endure Labs, Gravel God, Roadie Labs, XC Ski Labs).

Reads data/social-queue/YYYY-MM-DD.json (and optional social_publish results),
groups every item cleanly by company, and emails Matti a 60-second morning
ready-to-post / approval digest via Resend (RESEND_API_KEY).

Usage:
    python3 scripts/social_digest.py --queue data/social-queue/2026-12-02.json --dry-run --out /tmp/social_digest.html
    python3 scripts/social_digest.py --queue data/social-queue/2026-12-02.json --results /tmp/pub.json
"""

from __future__ import annotations

import argparse
import html
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
QUEUE_DIR = REPO_ROOT / "data" / "social-queue"
DEFAULT_TO = (os.environ.get("SOCIAL_TO") or "").strip() or (os.environ.get("INTEL_TO") or "").strip() or "gravelgodcoaching@gmail.com"
RAW_BASE = os.environ.get(
    "SOCIAL_PUBLIC_ASSET_BASE",
    "https://raw.githubusercontent.com/wattgod/gravel-race-automation/main",
).rstrip("/")

COMPANY_ORDER = [
    ("endure", "ENDURE LABS", "endurelabs.app", "#4a78b0"),
    ("gravel", "GRAVEL GOD CYCLING", "gravelgodcycling.com", "#178079"),
    ("road", "ROADIE LABS", "roadielabs.com", "#1a1a1a"),
    ("xcski", "XC SKI LABS", "xcskilabs.com", "#1e2b3c"),
]


def _esc(text: str) -> str:
    return html.escape(str(text or ""), quote=True)


def _card_links_html(item: dict) -> str:
    cards = item.get("cards") or ([item["card"]] if item.get("card") else [])
    if not cards:
        return ""
    links = []
    for idx, rel in enumerate(cards, start=1):
        url = rel if rel.startswith(("http://", "https://")) else f"{RAW_BASE}/{rel.lstrip('/')}"
        label = f"Card Slide {idx} (1080×1350 PNG)" if len(cards) > 1 else "Download 1080×1350 Card PNG"
        links.append(f'<a href="{_esc(url)}" style="color:#178079;font-weight:bold;text-decoration:underline">{label}</a>')
    return " &nbsp;&middot;&nbsp; ".join(links)


def _status_badge(item: dict, pub_statuses: list[str]) -> tuple[str, str]:
    if "published" in pub_statuses:
        return "AUTO-PUBLISHED", "#3a7248"
    if not item.get("auto_publish") and not item.get("approved"):
        return "NEEDS APPROVAL (OPINION)", "#a55d55"
    return "READY TO POST (60s COPY-PASTE)", "#4a78b0"


def render_digest_html(
    queue_date: str,
    items: list[dict],
    publish_results: list[dict] | None = None,
) -> tuple[str, str]:
    """Render (subject, html_body) grouped cleanly across all 4 companies."""
    by_idx_status: dict[int, list[str]] = {}
    for r in publish_results or []:
        by_idx_status.setdefault(int(r.get("index", -1)), []).append(str(r.get("status", "")))

    grouped: dict[str, list[tuple[int, dict]]] = {k: [] for k, _, _, _ in COMPANY_ORDER}
    for idx, item in enumerate(items):
        br = item.get("brand", "")
        if br in grouped:
            grouped[br].append((idx, item))

    active_companies = sum(1 for k, _, _, _ in COMPANY_ORDER if grouped[k])
    subject = f"Social Pack ({queue_date}): {len(items)} posts across {active_companies}/4 companies"

    sections_html: list[str] = []
    for key, title, domain, accent in COMPANY_ORDER:
        brand_items = grouped[key]
        header = (
            f'<div style="margin-top:26px;padding-bottom:6px;border-bottom:3px solid {accent};">'
            f'<span style="font-family:\'Courier New\',monospace;font-size:13px;font-weight:bold;'
            f'letter-spacing:2px;color:{accent}">{_esc(title)}</span>'
            f'<span style="font-family:\'Courier New\',monospace;font-size:11px;color:#666;'
            f'margin-left:10px">{_esc(domain)} &middot; {len(brand_items)} item(s)</span></div>'
        )
        if not brand_items:
            sections_html.append(header + '<p style="font-size:13px;color:#777;margin:10px 0">No items scheduled today.</p>')
            continue

        blocks = [header]
        for idx, item in brand_items:
            badge_label, badge_bg = _status_badge(item, by_idx_status.get(idx, []))
            text = item.get("text") or {}
            title_line = item.get("race") or item.get("slug") or item.get("kind")
            x_text = _esc(text.get("x", ""))
            ig_text = _esc(text.get("instagram_caption", "")).replace("\n", "<br>")
            sub_text = _esc(text.get("substack_note", ""))
            cards_html = _card_links_html(item)

            funnel = item.get("funnel_links") or {}
            funnel_links = " &middot; ".join(
                f'<a href="{_esc(u)}" style="color:#4a78b0">{_esc(k)}</a>'
                for k, u in list(funnel.items())[:4]
            )

            blocks.append(
                f'<div style="margin:14px 0;padding:16px;background:#fafaf8;border:2px solid #1a1a1a">'
                f'<div style="margin-bottom:8px">'
                f'<span style="display:inline-block;padding:2px 8px;background:{badge_bg};color:#fff;'
                f'font-family:\'Courier New\',monospace;font-size:11px;font-weight:bold">{badge_label}</span>'
                f'<span style="font-family:\'Courier New\',monospace;font-size:12px;color:#444;margin-left:8px">'
                f'#{idx} &middot; {_esc(item.get("kind"))} &middot; {_esc(title_line)}</span></div>'
                f'<div style="font-family:\'Courier New\',monospace;font-size:12px;margin:8px 0">{cards_html}</div>'
                f'<div style="margin-top:10px"><strong style="font-family:\'Courier New\',monospace;font-size:11px;'
                f'color:#555">X POST:</strong>'
                f'<div style="background:#fff;border:1px solid #d0d0c8;padding:10px;margin-top:4px;font-size:13px">'
                f'{x_text}</div></div>'
                f'<div style="margin-top:10px"><strong style="font-family:\'Courier New\',monospace;font-size:11px;'
                f'color:#555">INSTAGRAM CAPTION:</strong>'
                f'<div style="background:#fff;border:1px solid #d0d0c8;padding:10px;margin-top:4px;font-size:13px">'
                f'{ig_text}</div></div>'
                f'<div style="margin-top:10px"><strong style="font-family:\'Courier New\',monospace;font-size:11px;'
                f'color:#555">SUBSTACK NOTE:</strong>'
                f'<div style="background:#fff;border:1px solid #d0d0c8;padding:10px;margin-top:4px;font-size:13px">'
                f'{sub_text}</div></div>'
                f'<div style="margin-top:10px;font-family:\'Courier New\',monospace;font-size:11px;color:#666">'
                f'Funnel: {funnel_links}</div>'
                f'</div>'
            )
        sections_html.append("\n".join(blocks))

    body = (
        '<div style="background:#f5f5f0;padding:24px 8px">'
        '<div style="max-width:680px;margin:0 auto;background:#ffffff;border:2px solid #1a1a1a;'
        'padding:28px 32px;font-family:Georgia,serif;color:#1a1a1a;line-height:1.5;font-size:14px">'
        '<div style="font-family:\'Courier New\',monospace;font-size:11px;letter-spacing:3px;color:#777">'
        '4-COMPANY SOCIAL ENGINE &middot; DAILY PACK</div>'
        f'<h1 style="margin:6px 0 8px;font-size:22px">{_esc(subject)}</h1>'
        '<p style="margin:0 0 12px;font-size:13px;color:#555">'
        'Serving <strong>endurelabs.app</strong>, <strong>gravelgodcycling.com</strong>, '
        '<strong>roadielabs.com</strong>, and <strong>xcskilabs.com</strong>. '
        'Every link carries platform-specific UTMs tracked in Morning Intel (8-week 10% social session gate).'
        '</p>'
        + "\n".join(sections_html)
        + '<div style="margin-top:28px;padding-top:12px;border-top:1px solid #d0d0c8;'
          'font-family:\'Courier New\',monospace;font-size:11px;color:#888">'
          'gravel-race-automation / social_digest.py &middot; Add per-company X_API_* or IG_* secrets '
          'to flip auto_publish items from copy-paste digest to automated posting.</div>'
        '</div></div>'
    )
    return subject, body


def send_resend_email(subject: str, html_body: str, to_email: str = DEFAULT_TO) -> str:
    api_key = os.environ.get("RESEND_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("RESEND_API_KEY not set")
    payload = json.dumps({
        "from": "Social Engine <matti@gravelgodcycling.com>",
        "to": [to_email],
        "subject": subject,
        "html": html_body,
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "social-digest/1.0 (gravel-race-automation)",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("id", "")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Resend HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:250]}") from e


def main() -> int:
    ap = argparse.ArgumentParser(description="Render and send 4-company Morning Social Digest via Resend")
    ap.add_argument("--queue", type=Path, help="Path to data/social-queue/YYYY-MM-DD.json")
    ap.add_argument("--results", type=Path, help="Optional JSON publish results from social_publish.py")
    ap.add_argument("--to", default=DEFAULT_TO)
    ap.add_argument("--dry-run", action="store_true", help="Render HTML without sending via Resend")
    ap.add_argument("--out", type=Path, help="Optional path to save rendered HTML preview")
    args = ap.parse_args()

    qpath = args.queue or (QUEUE_DIR / f"{date.today().isoformat()}.json")
    if not qpath.exists():
        print(f"Queue not found: {qpath}", file=sys.stderr)
        return 1

    items = json.loads(qpath.read_text(encoding="utf-8"))
    pub_results = json.loads(args.results.read_text(encoding="utf-8")) if args.results and args.results.exists() else None
    subject, html_body = render_digest_html(qpath.stem, items, pub_results)

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(html_body, encoding="utf-8")
        print(f"Saved digest preview -> {args.out}")

    if args.dry_run or not os.environ.get("RESEND_API_KEY", "").strip():
        reason = "dry-run" if args.dry_run else "RESEND_API_KEY not set"
        print(f"Skipped send ({reason}): {subject}")
        return 0

    msg_id = send_resend_email(subject, html_body, to_email=args.to)
    print(f"Sent digest to {args.to}: {subject} (resend_id={msg_id})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
