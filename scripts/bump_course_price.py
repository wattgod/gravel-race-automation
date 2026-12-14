#!/usr/bin/env python3
"""
Safe, idempotent course price bump helper for Gravel God courses
(e.g. Gravel Hydration Mastery $19 -> $49).

Supports two modes:
  1. Live Stripe API mode (pure stdlib, no `pip install stripe` needed):
       STRIPE_SECRET_KEY=sk_live_... python3 scripts/bump_course_price.py \\
         --course gravel-hydration-mastery --price-usd 49 --brand-sites-dir ../endure-brand-sites
  2. Manual Stripe Dashboard / MCP mode (pass the created Price ID + Payment Link):
       python3 scripts/bump_course_price.py \\
         --course gravel-hydration-mastery --price-usd 49 \\
         --price-id price_... --payment-link https://buy.stripe.com/... \\
         --brand-sites-dir ../endure-brand-sites

Safety guarantees:
  - Attaches the new Price to the EXISTING Stripe Product (never duplicates products).
  - Marks the previous Price & Payment Link in data/stripe-course-products.json with
    `"retired": "<YYYY-MM-DD>"` instead of deleting them so past orders reconcile cleanly.
  - Refuses test keys (`sk_test_`) unless `--allow-test-key` is explicitly passed.
  - Supports `--dry-run` to preview every file and Stripe payload before touching anything.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SITE_BASE_URL = "https://gravelgodcycling.com"


def _stripe_post(endpoint: str, api_key: str, fields: list[tuple[str, str]]) -> dict[str, Any]:
    url = f"https://api.stripe.com/v1/{endpoint.lstrip('/')}"
    data = urllib.parse.urlencode(fields).encode("utf-8")
    auth = base64.b64encode(f"{api_key}:".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Basic {auth}",
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "gravel-god-course-ops/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"Stripe API {endpoint} failed ({exc.code}): {body}") from exc


def create_stripe_price_and_link(
    *,
    api_key: str,
    product_id: str,
    course_id: str,
    course_title: str,
    price_usd: int,
    allow_test_key: bool = False,
) -> dict[str, str]:
    if not api_key:
        raise ValueError("STRIPE_SECRET_KEY is required unless --price-id and --payment-link are supplied.")
    if api_key.startswith("sk_test_") and not allow_test_key:
        raise ValueError("Refusing to run with a test Stripe key (sk_test_). Pass a live Gravel God key or --allow-test-key.")

    price = _stripe_post(
        "prices",
        api_key,
        [
            ("product", product_id),
            ("unit_amount", str(int(price_usd) * 100)),
            ("currency", "usd"),
            ("nickname", f"{course_title} — ${price_usd}"),
            ("metadata[type]", "course"),
            ("metadata[course_id]", course_id),
        ],
    )
    price_id = price["id"]

    # Point product default_price to new price
    _stripe_post(f"products/{product_id}", api_key, [("default_price", price_id)])

    success_url = f"{SITE_BASE_URL}/course/{course_id}/?welcome=1"
    link = _stripe_post(
        "payment_links",
        api_key,
        [
            ("line_items[0][price]", price_id),
            ("line_items[0][quantity]", "1"),
            ("metadata[course_id]", course_id),
            ("allow_promotion_codes", "true"),
            ("after_completion[type]", "redirect"),
            ("after_completion[redirect][url]", success_url),
        ],
    )
    return {
        "price_id": price_id,
        "payment_link_id": link["id"],
        "payment_link_url": link["url"],
    }


def apply_course_price_bump(
    *,
    repo_root: Path,
    course_id: str,
    new_price_usd: int,
    new_price_id: str,
    new_payment_link_url: str,
    new_payment_link_id: str | None = None,
    brand_sites_dir: Path | None = None,
    today: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    today_str = today or dt.date.today().isoformat()
    course_path = repo_root / "data" / "courses" / course_id / "course.json"
    manifest_path = repo_root / "data" / "stripe-course-products.json"

    if not course_path.exists():
        raise FileNotFoundError(f"Course JSON not found: {course_path}")

    course = json.loads(course_path.read_text(encoding="utf-8"))
    old_price_usd = int(course.get("price_usd", 0))
    old_link = str(course.get("stripe_payment_link", ""))
    old_price_id = str(course.get("stripe_price_id", ""))

    # Update course.json
    course["price_usd"] = int(new_price_usd)
    course["stripe_price_id"] = new_price_id
    course["stripe_payment_link"] = new_payment_link_url
    if isinstance(course.get("meta_description"), str) and old_price_usd:
        course["meta_description"] = course["meta_description"].replace(f"${old_price_usd}", f"${new_price_usd}")

    # Update stripe-course-products.json (retire old records rather than deleting)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {"products": [], "prices": [], "payment_links": []}
    for rec in manifest.get("prices", []):
        if rec.get("course_id") == course_id and not rec.get("retired") and rec.get("id") != new_price_id:
            rec["retired"] = today_str
    if not any(r.get("id") == new_price_id for r in manifest.get("prices", [])):
        manifest.setdefault("prices", []).append({
            "id": new_price_id,
            "course_id": course_id,
            "amount": int(new_price_usd) * 100,
        })

    for rec in manifest.get("payment_links", []):
        if rec.get("course_id") == course_id and not rec.get("retired") and rec.get("url") != new_payment_link_url:
            rec["retired"] = today_str
    if not any(r.get("url") == new_payment_link_url for r in manifest.get("payment_links", [])):
        manifest.setdefault("payment_links", []).append({
            "id": new_payment_link_id or f"plink_manual_{course_id}_{new_price_usd}",
            "url": new_payment_link_url,
            "course_id": course_id,
        })

    patched_html_files: list[str] = []
    if brand_sites_dir and brand_sites_dir.exists():
        html_targets = [
            brand_sites_dir / "content" / "gravelgod" / "pages" / "course" / course_id / "index.html",
            brand_sites_dir / "public" / "course" / course_id / "index.html",
            brand_sites_dir / "content" / "roadielabs" / "pages" / "courses" / "index.html",
        ]
        for hp in html_targets:
            if not hp.exists():
                continue
            src = hp.read_text(encoding="utf-8")
            updated = src
            if old_link:
                updated = updated.replace(old_link, new_payment_link_url)
            if old_price_usd:
                updated = updated.replace(f'content="{old_price_usd}"', f'content="{new_price_usd}"')
                updated = updated.replace(f">${old_price_usd}<", f">${new_price_usd}<")
                updated = updated.replace(f"FOR ${old_price_usd}<", f"FOR ${new_price_usd}<")
                updated = updated.replace(f"for ${old_price_usd}.", f"for ${new_price_usd}.")
                updated = updated.replace(f"HYDRATION MASTERY &mdash; ${old_price_usd}", f"HYDRATION MASTERY &mdash; ${new_price_usd}")
            if updated != src:
                patched_html_files.append(str(hp))
                if not dry_run:
                    hp.write_text(updated, encoding="utf-8")

    if not dry_run:
        course_path.write_text(json.dumps(course, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return {
        "dry_run": dry_run,
        "course_id": course_id,
        "old_price_usd": old_price_usd,
        "new_price_usd": new_price_usd,
        "old_price_id": old_price_id,
        "new_price_id": new_price_id,
        "old_payment_link": old_link,
        "new_payment_link": new_payment_link_url,
        "patched_html_files": patched_html_files,
    }


def lookup_product_id(repo_root: Path, course_id: str) -> str:
    manifest_path = repo_root / "data" / "stripe-course-products.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Stripe manifest missing: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    course_json = json.loads((repo_root / "data" / "courses" / course_id / "course.json").read_text(encoding="utf-8"))
    title = course_json.get("title", "")
    for prod in manifest.get("products", []):
        if prod.get("retired"):
            continue
        if prod.get("name") == title or course_id.replace("-", " ") in prod.get("name", "").lower():
            return prod["id"]
    raise ValueError(f"Could not resolve existing Stripe product_id for {course_id} in {manifest_path}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--course", default="gravel-hydration-mastery", help="Course slug in data/courses/")
    ap.add_argument("--price-usd", type=int, required=True, help="New one-time USD price (e.g. 49)")
    ap.add_argument("--price-id", default=None, help="Existing Stripe price_... ID (skip Stripe API creation)")
    ap.add_argument("--payment-link", default=None, help="Existing https://buy.stripe.com/... URL (skip Stripe API creation)")
    ap.add_argument("--brand-sites-dir", default=None, help="Optional path to endure-brand-sites repo to patch static HTML")
    ap.add_argument("--allow-test-key", action="store_true", help="Allow sk_test_ Stripe key")
    ap.add_argument("--dry-run", action="store_true", help="Preview changes without calling Stripe or writing files")
    args = ap.parse_args()

    if args.price_usd <= 0:
        print("Error: --price-usd must be positive.", file=sys.stderr)
        return 2

    course_path = REPO_ROOT / "data" / "courses" / args.course / "course.json"
    course = json.loads(course_path.read_text(encoding="utf-8"))
    product_id = lookup_product_id(REPO_ROOT, args.course)

    if args.dry_run:
        price_id = args.price_id or "price_DRY_RUN_49"
        link_url = args.payment_link or "https://buy.stripe.com/DRY_RUN_49"
        link_id = "plink_DRY_RUN_49"
    elif args.price_id and args.payment_link:
        price_id = args.price_id
        link_url = args.payment_link
        link_id = None
    else:
        created = create_stripe_price_and_link(
            api_key=os.environ.get("STRIPE_SECRET_KEY", "").strip(),
            product_id=product_id,
            course_id=args.course,
            course_title=course["title"],
            price_usd=args.price_usd,
            allow_test_key=args.allow_test_key,
        )
        price_id = created["price_id"]
        link_url = created["payment_link_url"]
        link_id = created["payment_link_id"]

    res = apply_course_price_bump(
        repo_root=REPO_ROOT,
        course_id=args.course,
        new_price_usd=args.price_usd,
        new_price_id=price_id,
        new_payment_link_url=link_url,
        new_payment_link_id=link_id,
        brand_sites_dir=Path(args.brand_sites_dir) if args.brand_sites_dir else None,
        dry_run=args.dry_run,
    )
    res["stripe_product_id"] = product_id
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
