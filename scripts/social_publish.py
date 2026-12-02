#!/usr/bin/env python3
"""Multi-company Social Publisher (Endure Labs, Gravel God, Roadie Labs, XC Ski Labs).

Plug-and-play publishing layer for data/social-queue/YYYY-MM-DD.json (Phase 3 of
docs/specs/social-engine.md):
- Strictly separates credentials per company so each of the 4 brands posts ONLY
  to its own X and Instagram account:
    endure  (endurelabs.app)        -> ENDURE_X_*, ENDURE_IG_*
    gravel  (gravelgodcycling.com)  -> GRAVEL_X_*, GRAVEL_IG_*
    road    (roadielabs.com)        -> ROAD_X_*,   ROAD_IG_*
    xcski   (xcskilabs.com)         -> XCSKI_X_*,  XCSKI_IG_*
- Enforces the automation boundary: items with auto_publish=False are held in
  the approval queue until explicitly approved (approved=True).
- Enforces idempotency via data/social-queue/published-log.jsonl so re-running
  never double-posts the same (date, brand, kind, slug, platform) tuple.
- Safe dry-run by default; pass --live to send network requests. Missing secrets
  never crash CI — they report skipped_missing_credentials cleanly.

Usage:
    python3 scripts/social_publish.py --queue data/social-queue/2026-12-02.json
    python3 scripts/social_publish.py --queue data/social-queue/2026-12-02.json --live --platforms x,instagram
    python3 scripts/social_publish.py --approve data/social-queue/2026-12-02.json 0
    python3 scripts/social_publish.py --check-credentials
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
QUEUE_DIR = REPO_ROOT / "data" / "social-queue"
DEFAULT_LOG_PATH = QUEUE_DIR / "published-log.jsonl"
RAW_ASSET_BASE = os.environ.get(
    "SOCIAL_PUBLIC_ASSET_BASE",
    "https://raw.githubusercontent.com/wattgod/gravel-race-automation/main",
).rstrip("/")

COMPANY_ENV_PREFIX = {
    "endure": ("ENDURE", "endurelabs.app"),
    "gravel": ("GRAVEL", "gravelgodcycling.com"),
    "road": ("ROAD", "roadielabs.com"),
    "xcski": ("XCSKI", "xcskilabs.com"),
}

X_REQUIRED_SUFFIXES = ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET")
IG_REQUIRED_SUFFIXES = ("IG_USER_ID", "IG_ACCESS_TOKEN")


def required_env_vars(brand: str, platform: str) -> list[str]:
    """Return required secret env var names for (brand, platform)."""
    if brand not in COMPANY_ENV_PREFIX:
        raise ValueError(f"Unknown brand: {brand!r}")
    prefix = COMPANY_ENV_PREFIX[brand][0]
    if platform == "x":
        return [f"{prefix}_{s}" for s in X_REQUIRED_SUFFIXES]
    if platform == "instagram":
        return [f"{prefix}_{s}" for s in IG_REQUIRED_SUFFIXES]
    raise ValueError(f"Unsupported platform: {platform!r}")


def missing_credentials(brand: str, platform: str) -> list[str]:
    return [k for k in required_env_vars(brand, platform) if not os.environ.get(k, "").strip()]


def credentials_matrix() -> dict[str, dict[str, dict]]:
    """Inspect credential readiness across all 4 companies without reading values."""
    out: dict[str, dict[str, dict]] = {}
    for brand, (_, domain) in COMPANY_ENV_PREFIX.items():
        x_miss = missing_credentials(brand, "x")
        ig_miss = missing_credentials(brand, "instagram")
        out[brand] = {
            "company": domain,
            "x": {"ready": not x_miss, "missing": x_miss},
            "instagram": {"ready": not ig_miss, "missing": ig_miss},
        }
    return out


def make_post_key(queue_date: str, item: dict, platform: str) -> str:
    slug = item.get("slug") or item.get("mode") or item.get("race") or "item"
    return f"{queue_date}:{item['brand']}:{item['kind']}:{slug}:{platform}"


def load_published_keys(log_path: Path = DEFAULT_LOG_PATH) -> set[str]:
    if not log_path.exists():
        return set()
    keys: set[str] = set()
    for line in log_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
            if rec.get("status") == "published" and rec.get("post_key"):
                keys.add(rec["post_key"])
        except json.JSONDecodeError:
            continue
    return keys


def append_publish_log(record: dict, log_path: Path = DEFAULT_LOG_PATH) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def item_card_paths(item: dict) -> list[str]:
    if item.get("cards"):
        return list(item["cards"])
    if item.get("card"):
        return [item["card"]]
    return []


def public_asset_url(rel_path: str) -> str:
    if rel_path.startswith(("http://", "https://")):
        return rel_path
    clean = rel_path.lstrip("/")
    return f"{RAW_ASSET_BASE}/{clean}"


def _oauth1_header(
    method: str,
    url: str,
    api_key: str,
    api_secret: str,
    token: str,
    token_secret: str,
    extra_params: dict[str, str] | None = None,
) -> str:
    """Build RFC 5849 OAuth 1.0a Authorization header (HMAC-SHA1) using stdlib only."""
    oauth_params = {
        "oauth_consumer_key": api_key,
        "oauth_nonce": secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(int(time.time())),
        "oauth_token": token,
        "oauth_version": "1.0",
    }
    sig_params = dict(oauth_params)
    if extra_params:
        sig_params.update(extra_params)

    parsed = urllib.parse.urlsplit(url)
    base_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
        sig_params[k] = v

    enc = lambda s: urllib.parse.quote(str(s), safe="~")
    param_str = "&".join(f"{enc(k)}={enc(v)}" for k, v in sorted(sig_params.items()))
    base_string = "&".join([method.upper(), enc(base_url), enc(param_str)])
    signing_key = f"{enc(api_secret)}&{enc(token_secret)}"
    digest = hmac.new(signing_key.encode("utf-8"), base_string.encode("utf-8"), hashlib.sha1).digest()
    oauth_params["oauth_signature"] = base64.b64encode(digest).decode("ascii")

    header_parts = ", ".join(f'{enc(k)}="{enc(v)}"' for k, v in sorted(oauth_params.items()))
    return f"OAuth {header_parts}"


def _http_json(url: str, method: str = "POST", payload: dict | None = None, form: dict | None = None, headers: dict | None = None) -> tuple[int, dict]:
    hdrs = {"User-Agent": "social-publish/1.0 (gravel-race-automation)", **(headers or {})}
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    elif form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(raw) if raw else {"error": raw}
        except json.JSONDecodeError:
            parsed = {"error": raw[:300]}
        return e.code, parsed


def publish_to_x(brand: str, text: str, card_rel_paths: list[str]) -> dict:
    """Upload optional image(s) via X v1.1 media/upload and post via X API v2 /2/tweets."""
    prefix = COMPANY_ENV_PREFIX[brand][0]
    api_key = os.environ[f"{prefix}_X_API_KEY"].strip()
    api_secret = os.environ[f"{prefix}_X_API_SECRET"].strip()
    token = os.environ[f"{prefix}_X_ACCESS_TOKEN"].strip()
    token_secret = os.environ[f"{prefix}_X_ACCESS_SECRET"].strip()

    media_ids: list[str] = []
    for rel in card_rel_paths[:4]:
        img_path = Path(rel) if Path(rel).is_absolute() else REPO_ROOT / rel
        if not img_path.exists():
            continue
        b64_data = base64.b64encode(img_path.read_bytes()).decode("ascii")
        upload_url = "https://upload.twitter.com/1.1/media/upload.json"
        form = {"media_data": b64_data}
        auth = _oauth1_header("POST", upload_url, api_key, api_secret, token, token_secret, extra_params=form)
        code, resp = _http_json(upload_url, method="POST", form=form, headers={"Authorization": auth})
        if code not in (200, 201) or not resp.get("media_id_string"):
            return {"ok": False, "error": f"X media upload HTTP {code}: {resp}"}
        media_ids.append(resp["media_id_string"])

    tweet_url = "https://api.x.com/2/tweets"
    body: dict = {"text": text}
    if media_ids:
        body["media"] = {"media_ids": media_ids}
    auth = _oauth1_header("POST", tweet_url, api_key, api_secret, token, token_secret)
    code, resp = _http_json(tweet_url, method="POST", payload=body, headers={"Authorization": auth})
    if code not in (200, 201):
        return {"ok": False, "error": f"X post HTTP {code}: {resp}"}
    return {"ok": True, "remote_id": (resp.get("data") or {}).get("id", "")}


def publish_to_instagram(brand: str, caption: str, card_rel_paths: list[str]) -> dict:
    """Publish single image or multi-slide carousel via Meta Instagram Graph API v21.0."""
    if not card_rel_paths:
        return {"ok": False, "error": "Instagram requires at least one image card"}
    prefix = COMPANY_ENV_PREFIX[brand][0]
    ig_user_id = os.environ[f"{prefix}_IG_USER_ID"].strip()
    access_token = os.environ[f"{prefix}_IG_ACCESS_TOKEN"].strip()
    base = f"https://graph.facebook.com/v21.0/{ig_user_id}"

    if len(card_rel_paths) == 1:
        code, container = _http_json(
            f"{base}/media",
            method="POST",
            form={
                "image_url": public_asset_url(card_rel_paths[0]),
                "caption": caption,
                "access_token": access_token,
            },
        )
        if code not in (200, 201) or not container.get("id"):
            return {"ok": False, "error": f"IG container HTTP {code}: {container}"}
        creation_id = container["id"]
    else:
        child_ids: list[str] = []
        for rel in card_rel_paths[:10]:
            code, child = _http_json(
                f"{base}/media",
                method="POST",
                form={
                    "image_url": public_asset_url(rel),
                    "is_carousel_item": "true",
                    "access_token": access_token,
                },
            )
            if code not in (200, 201) or not child.get("id"):
                return {"ok": False, "error": f"IG carousel child HTTP {code}: {child}"}
            child_ids.append(child["id"])
        code, parent = _http_json(
            f"{base}/media",
            method="POST",
            form={
                "media_type": "CAROUSEL",
                "children": ",".join(child_ids),
                "caption": caption,
                "access_token": access_token,
            },
        )
        if code not in (200, 201) or not parent.get("id"):
            return {"ok": False, "error": f"IG carousel container HTTP {code}: {parent}"}
        creation_id = parent["id"]

    code, pub = _http_json(
        f"{base}/media_publish",
        method="POST",
        form={"creation_id": creation_id, "access_token": access_token},
    )
    if code not in (200, 201):
        return {"ok": False, "error": f"IG publish HTTP {code}: {pub}"}
    return {"ok": True, "remote_id": pub.get("id", "")}


def process_queue(
    queue_path: Path,
    *,
    platforms: tuple[str, ...] = ("x", "instagram"),
    live: bool = False,
    log_path: Path = DEFAULT_LOG_PATH,
    brands: set[str] | None = None,
) -> list[dict]:
    """Evaluate and optionally publish eligible items across all 4 companies."""
    items = json.loads(queue_path.read_text(encoding="utf-8"))
    queue_date = queue_path.stem
    already_published = load_published_keys(log_path)
    results: list[dict] = []

    for idx, item in enumerate(items):
        brand = item.get("brand", "")
        if brands and brand not in brands:
            continue
        if brand not in COMPANY_ENV_PREFIX:
            continue
        eligible = bool(item.get("auto_publish")) or bool(item.get("approved"))
        cards = item_card_paths(item)

        for platform in platforms:
            post_key = make_post_key(queue_date, item, platform)
            rec = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "index": idx,
                "post_key": post_key,
                "brand": brand,
                "company": COMPANY_ENV_PREFIX[brand][1],
                "kind": item.get("kind"),
                "platform": platform,
                "live": live,
            }

            if not eligible:
                rec["status"] = "held_for_approval"
                results.append(rec)
                continue

            if post_key in already_published:
                rec["status"] = "already_published"
                results.append(rec)
                continue

            missing = missing_credentials(brand, platform)
            if not live:
                rec["status"] = "dry_run_ready" if not missing else "dry_run_missing_credentials"
                if missing:
                    rec["missing_credentials"] = missing
                results.append(rec)
                continue

            if missing:
                rec["status"] = "skipped_missing_credentials"
                rec["missing_credentials"] = missing
                results.append(rec)
                continue

            text_map = item.get("text") or {}
            if platform == "x":
                res = publish_to_x(brand, text_map.get("x", ""), cards)
            else:
                res = publish_to_instagram(brand, text_map.get("instagram_caption", ""), cards)

            if res.get("ok"):
                rec["status"] = "published"
                rec["remote_id"] = res.get("remote_id", "")
                append_publish_log(rec, log_path=log_path)
                already_published.add(post_key)
            else:
                rec["status"] = "error"
                rec["error"] = res.get("error", "unknown error")
            results.append(rec)

    return results


def approve_item(queue_path: Path, index: int) -> dict:
    """Explicitly approve a held opinion/quip queue item for publishing."""
    items = json.loads(queue_path.read_text(encoding="utf-8"))
    if index < 0 or index >= len(items):
        raise IndexError(f"Index {index} out of range (0..{len(items) - 1})")
    items[index]["approved"] = True
    items[index]["approved_at"] = datetime.now(timezone.utc).isoformat()
    queue_path.write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")
    return items[index]


def main() -> int:
    ap = argparse.ArgumentParser(description="Multi-company Social Publisher (4 brands x X/IG)")
    ap.add_argument("--queue", type=Path, help="Path to data/social-queue/YYYY-MM-DD.json")
    ap.add_argument("--platforms", default="x,instagram", help="Comma-separated platforms: x,instagram")
    ap.add_argument("--brands", default="", help="Optional comma-separated brand filter: endure,gravel,road,xcski")
    ap.add_argument("--live", action="store_true", help="Actually publish (default is safe dry-run)")
    ap.add_argument("--results-out", type=Path, help="Optional JSON output path for publish results")
    ap.add_argument("--approve", nargs=2, metavar=("QUEUE_JSON", "INDEX"), help="Approve held item by index")
    ap.add_argument("--check-credentials", action="store_true", help="Print credential readiness matrix for all 4 companies")
    args = ap.parse_args()

    if args.check_credentials:
        print(json.dumps(credentials_matrix(), indent=2))
        return 0

    if args.approve:
        qpath = Path(args.approve[0])
        idx = int(args.approve[1])
        item = approve_item(qpath, idx)
        print(f"Approved [{item['brand']}:{item['kind']}] index {idx} in {qpath}")
        return 0

    qpath = args.queue or (QUEUE_DIR / f"{date.today().isoformat()}.json")
    if not qpath.exists():
        print(f"Queue not found: {qpath}", file=sys.stderr)
        return 1

    platforms = tuple(p.strip() for p in args.platforms.split(",") if p.strip())
    brand_filter = {b.strip() for b in args.brands.split(",") if b.strip()} or None
    results = process_queue(qpath, platforms=platforms, live=args.live, brands=brand_filter)

    if args.results_out:
        args.results_out.parent.mkdir(parents=True, exist_ok=True)
        args.results_out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")

    counts: dict[str, int] = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        print(f"  [{r['company']} · {r['platform']}] {r['kind']} -> {r['status']}")
    print("Summary:", json.dumps(counts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
