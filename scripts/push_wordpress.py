#!/usr/bin/env python3
"""
Push landing page JSON or race index to WordPress.
"""

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date

import requests
from dotenv import load_dotenv
from pathlib import Path

# macOS tar adds AppleDouble `._*` metadata files to archives, which then land
# on the server (3,844 found under /race/ on 2026-10-10) and break the race
# page sync's file-count check. Every `tar -cf` below inherits this.
os.environ.setdefault("COPYFILE_DISABLE", "1")

try:
    from scripts.road_migration import (
        DEFAULT_MAP_PATH as ROAD_MIGRATION_MAP_PATH,
        DEFAULT_RACE_DATA_DIR as ROAD_MIGRATION_RACE_DATA_DIR,
        generate_redirect_rules as generate_road_migration_redirect_rules,
        generate_redirect_section as generate_road_migration_redirect_section,
        load_approved_map as load_approved_road_migration_map,
    )
    from scripts import retired_races
except ModuleNotFoundError:
    # Direct invocation (`python scripts/push_wordpress.py`) places scripts/
    # rather than the repository root on sys.path.
    from road_migration import (
        DEFAULT_MAP_PATH as ROAD_MIGRATION_MAP_PATH,
        DEFAULT_RACE_DATA_DIR as ROAD_MIGRATION_RACE_DATA_DIR,
        generate_redirect_rules as generate_road_migration_redirect_rules,
        generate_redirect_section as generate_road_migration_redirect_section,
        load_approved_map as load_approved_road_migration_map,
    )
    import retired_races

generate_retired_race_section = retired_races.generate_section

load_dotenv()

SSH_KEY = Path.home() / ".ssh" / "siteground_key"
WP_UPLOADS = "~/www/gravelgodcycling.com/public_html/wp-content/uploads"


def get_wp_credentials():
    """Return (wp_url, wp_user, wp_password) or exit with warning."""
    wp_url = os.environ.get("WP_URL")
    wp_user = os.environ.get("WP_USER")
    wp_password = os.environ.get("WP_APP_PASSWORD")

    if not all([wp_url, wp_user, wp_password]):
        print("⚠️  WordPress credentials not set. Required env vars:")
        print("   WP_URL, WP_USER, WP_APP_PASSWORD")
        return None
    return wp_url, wp_user, wp_password


def get_ssh_credentials():
    """Return (host, user, port) or None with warning."""
    host = os.environ.get("SSH_HOST")
    user = os.environ.get("SSH_USER")
    port = os.environ.get("SSH_PORT", "18765")

    if not all([host, user]):
        print("⚠️  SSH credentials not set. Required env vars:")
        print("   SSH_HOST, SSH_USER (optional: SSH_PORT)")
        return None
    if not SSH_KEY.exists():
        print(f"⚠️  SSH key not found: {SSH_KEY}")
        return None

    # Validate credentials to prevent command injection
    _bad_chars = re.compile(r'[;\s|&`$]')
    if _bad_chars.search(host):
        print(f"⚠️  SSH_HOST contains invalid characters: {host!r}")
        return None
    if _bad_chars.search(user):
        print(f"⚠️  SSH_USER contains invalid characters: {user!r}")
        return None
    if not port.isdigit():
        print(f"⚠️  SSH_PORT must be numeric: {port!r}")
        return None

    return host, user, port


def push_to_wordpress(json_path: str):
    """Push JSON to WordPress."""
    creds = get_wp_credentials()
    if not creds:
        return None
    wp_url, wp_user, wp_password = creds

    data = json.loads(Path(json_path).read_text())

    # Extract race name for page title
    race_name = data.get("race", {}).get("name", "Race Landing Page")
    display_name = data.get("race", {}).get("display_name", race_name)

    # Create page via WordPress REST API
    endpoint = f"{wp_url}/wp-json/wp/v2/pages"

    page_data = {
        "title": display_name,
        "content": "",  # Elementor uses its own data
        "status": "draft",  # Start as draft for review
        "meta": {
            "_yoast_wpseo_title": f"{display_name} – Gravel Race Info & Training Guide | Gravel God",
            "_yoast_wpseo_metadesc": f"Complete guide to {display_name}: race vitals, route, history, and how to train for success.",
        }
    }

    try:
        response = requests.post(
            endpoint,
            json=page_data,
            auth=(wp_user, wp_password),
            timeout=30
        )

        if response.status_code in [200, 201]:
            page_id = response.json()["id"]
            page_url = response.json()["link"]
            print(f"✓ Page created: {page_url}")
            print(f"  ID: {page_id}")
            print(f"  Status: draft (review before publishing)")
            return page_id
        else:
            print(f"✗ Failed to create page: {response.status_code}")
            return None
    except Exception as e:
        print(f"✗ Error pushing to WordPress: {type(e).__name__}")
        return None


def sync_index(index_file: str):
    """Upload race-index.json to WP uploads via SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    index_path = Path(index_file)
    if not index_path.exists():
        print(f"✗ Index file not found: {index_path}")
        return None

    remote_path = f"{WP_UPLOADS}/{index_path.name}"
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(index_path),
                f"{user}@{host}:{remote_path}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
        public_url = f"{wp_url}/wp-content/uploads/{index_path.name}"
        print(f"✓ Uploaded: {public_url}")
        return public_url
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading: {e}")
        return None


def sync_widget(widget_file: str):
    """Upload gravel-race-search.html, .js, and external CSS to WP uploads via SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    widget_path = Path(widget_file)
    if not widget_path.exists():
        print(f"✗ Widget file not found: {widget_path}")
        return None

    # Upload HTML widget
    remote_path = f"{WP_UPLOADS}/{widget_path.name}"
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(widget_path),
                f"{user}@{host}:{remote_path}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
        public_url = f"{wp_url}/wp-content/uploads/{widget_path.name}"
        print(f"✓ Uploaded widget: {public_url}")
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed for widget HTML: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading widget HTML: {e}")
        return None

    # Upload companion JS file (same directory as HTML)
    js_path = widget_path.parent / "gravel-race-search.js"
    if js_path.exists():
        remote_js = f"{WP_UPLOADS}/{js_path.name}"
        try:
            subprocess.run(
                [
                    "scp", "-i", str(SSH_KEY), "-P", port,
                    str(js_path),
                    f"{user}@{host}:{remote_js}",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            js_url = f"{wp_url}/wp-content/uploads/{js_path.name}"
            print(f"✓ Uploaded widget JS: {js_url}")
        except subprocess.CalledProcessError as e:
            print(f"✗ SCP failed for widget JS: {e.stderr.strip()}")
        except Exception as e:
            print(f"✗ Error uploading widget JS: {e}")
    else:
        print(f"⚠ Widget JS not found: {js_path} (widget may not work without it)")

    # Upload external CSS file (gg-search.{hash}.css)
    css_files = list(widget_path.parent.glob("gg-search.*.css"))
    if css_files:
        css_path = css_files[0]  # Should be exactly one
        remote_css = f"{WP_UPLOADS}/{css_path.name}"
        try:
            subprocess.run(
                [
                    "scp", "-i", str(SSH_KEY), "-P", port,
                    str(css_path),
                    f"{user}@{host}:{remote_css}",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            css_url = f"{wp_url}/wp-content/uploads/{css_path.name}"
            print(f"✓ Uploaded widget CSS: {css_url}")
        except subprocess.CalledProcessError as e:
            print(f"✗ SCP failed for widget CSS: {e.stderr.strip()}")
        except Exception as e:
            print(f"✗ Error uploading widget CSS: {e}")
    else:
        print(f"⚠ No gg-search.*.css found in {widget_path.parent} (CSS may be inline)")

    return public_url


def sync_training(js_file: str):
    """Upload training-plans.js and training-plans-form.js to WP uploads via SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    js_path = Path(js_file)
    if not js_path.exists():
        print(f"✗ Training plans JS not found: {js_path}")
        return None

    remote_path = f"{WP_UPLOADS}/{js_path.name}"
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(js_path),
                f"{user}@{host}:{remote_path}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
        public_url = f"{wp_url}/wp-content/uploads/{js_path.name}"
        print(f"✓ Uploaded training plans JS: {public_url}")
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading: {e}")
        return None

    # Upload companion form JS file (same directory as landing JS)
    form_js_path = js_path.parent / "training-plans-form.js"
    if form_js_path.exists():
        remote_form = f"{WP_UPLOADS}/{form_js_path.name}"
        try:
            subprocess.run(
                [
                    "scp", "-i", str(SSH_KEY), "-P", port,
                    str(form_js_path),
                    f"{user}@{host}:{remote_form}",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            form_url = f"{wp_url}/wp-content/uploads/{form_js_path.name}"
            print(f"✓ Uploaded training form JS: {form_url}")
        except subprocess.CalledProcessError as e:
            print(f"✗ SCP failed for form JS: {e.stderr.strip()}")
        except Exception as e:
            print(f"✗ Error uploading form JS: {e}")
    else:
        print(f"⚠ Form JS not found: {form_js_path} (questionnaire page may not work without it)")

    return public_url


def sync_guide(guide_dir: str):
    """Upload guide/index.html + guide-assets/ to /guide/ on SiteGround via tar+ssh."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    guide_path = Path(guide_dir)
    html_file = guide_path / "guide.html"
    assets_dir = guide_path / "guide-assets"

    if not html_file.exists():
        print(f"✗ Guide HTML not found: {html_file}")
        print("  Run: python3 wordpress/generate_guide.py first")
        return None

    # Remote base: public_html/guide/
    remote_base = "~/www/gravelgodcycling.com/public_html/guide"

    # Create remote directory structure
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}/guide-assets {remote_base}/media",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # Upload guide.html as index.html
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(html_file),
                f"{user}@{host}:{remote_base}/index.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        print(f"✓ Uploaded guide HTML: {SITE_BASE_URL}/guide/")
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed for guide HTML: {e.stderr.strip()}")
        return None

    # Upload guide-assets/
    if assets_dir.exists():
        asset_files = list(assets_dir.iterdir())
        for asset_file in asset_files:
            try:
                subprocess.run(
                    [
                        "scp", "-i", str(SSH_KEY), "-P", port,
                        str(asset_file),
                        f"{user}@{host}:{remote_base}/guide-assets/{asset_file.name}",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                print(f"✓ Uploaded asset: guide-assets/{asset_file.name}")
            except subprocess.CalledProcessError as e:
                print(f"✗ SCP failed for {asset_file.name}: {e.stderr.strip()}")
    else:
        print(f"⚠ No guide-assets/ directory found (inline mode?)")

    # Upload guide/media/ (generated images)
    # Media lives at project_root/guide/media/, not in the output dir
    project_root = Path(__file__).resolve().parent.parent
    media_dir = project_root / "guide" / "media"
    # guide/art/ holds the committed character scenes; they're served from /guide/media/ too.
    art_dir = project_root / "guide" / "art"
    if media_dir.exists() or art_dir.exists():
        media_files = [f for d in (media_dir, art_dir) if d.exists() for f in d.iterdir() if f.suffix in (".webp", ".mp4")]
        if media_files:
            # Create remote media directory
            try:
                subprocess.run(
                    [
                        "ssh", "-i", str(SSH_KEY), "-p", port,
                        f"{user}@{host}",
                        f"mkdir -p {remote_base}/media",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
            except subprocess.CalledProcessError as e:
                print(f"✗ Failed to create remote media directory: {e.stderr.strip()}")
                return None

            # Upload via tar+ssh pipe for efficiency
            tar_args = []
            for d in (media_dir, art_dir):
                names = [f.name for f in media_files if f.parent == d]
                if names:
                    tar_args += ["-C", str(d)] + names
            try:
                tar_cmd = subprocess.Popen(
                    ["tar", "-cf", "-"] + tar_args,
                    stdout=subprocess.PIPE,
                )
                ssh_cmd = subprocess.run(
                    [
                        "ssh", "-i", str(SSH_KEY), "-p", port,
                        f"{user}@{host}",
                        f"tar -xf - -C {remote_base}/media",
                    ],
                    stdin=tar_cmd.stdout,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                tar_status = tar_cmd.wait()
                if ssh_cmd.returncode == 0 and tar_status == 0:
                    print(f"✓ Uploaded {len(media_files)} media files to /guide/media/")
                else:
                    print(f"✗ Media upload failed: {ssh_cmd.stderr.strip()}")
            except Exception as e:
                print(f"✗ Media upload error: {e}")
        else:
            print(f"⚠ No .webp/.mp4 files in {media_dir}")
    else:
        print(f"⚠ No guide/media/ directory found (run generate_guide_media.py first)")

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    return f"{wp_url}/guide/"


def sync_guide_cluster(cluster_dir: str):
    """Upload guide cluster pages (pillar + 8 chapters) to /guide/ on SiteGround via tar+ssh.

    Each page is structured as {slug}/index.html under the cluster output directory.
    The pillar page is at index.html (root of cluster_dir).
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    cluster_path = Path(cluster_dir)
    if not cluster_path.exists():
        print(f"✗ Guide cluster directory not found: {cluster_path}")
        print("  Run: python3 wordpress/generate_guide_cluster.py first")
        return None

    # Verify pillar page exists
    pillar = cluster_path / "index.html"
    if not pillar.exists():
        print(f"✗ Guide pillar page not found: {pillar}")
        return None

    # Find all chapter directories with index.html
    chapter_dirs = sorted([
        d for d in cluster_path.iterdir()
        if d.is_dir() and (d / "index.html").exists()
    ])
    if not chapter_dirs:
        print(f"✗ No guide chapter pages found in {cluster_path}")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/guide"

    # Create remote directory structure
    chapter_mkdir = " ".join(f"{remote_base}/{d.name}" for d in chapter_dirs)
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base} {chapter_mkdir}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directories: {e.stderr.strip()}")
        return None

    page_count = 1 + len(chapter_dirs)
    print(f"  Uploading {page_count} guide cluster pages via tar+ssh...")

    # Build list of items to tar: index.html + each chapter dir
    items = ["index.html"] + [d.name for d in chapter_dirs]
    try:
        tar_cmd = ["tar", "-cf", "-", "-C", str(cluster_path)] + items
        ssh_cmd = [
            "ssh", "-i", str(SSH_KEY), "-p", port,
            f"{user}@{host}",
            f"tar -xf - -C {remote_base}",
        ]

        tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
        ssh_proc = subprocess.Popen(ssh_cmd, stdin=tar_proc.stdout,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        tar_proc.stdout.close()
        stdout, stderr = ssh_proc.communicate(timeout=300)

        if ssh_proc.returncode != 0 or tar_proc.wait() != 0:
            print(f"✗ tar+ssh failed: {stderr.decode().strip()}")
            return None
    except subprocess.TimeoutExpired:
        print("✗ Upload timed out (300s)")
        tar_proc.kill()
        ssh_proc.kill()
        return None
    except Exception as e:
        print(f"✗ Error uploading guide cluster pages: {e}")
        return None

    # The chapter pages open on the character scenes, served from /guide/media/.
    art_dir = Path(__file__).resolve().parent.parent / "guide" / "art"
    art_files = sorted(f.name for f in art_dir.glob("*.webp")) if art_dir.exists() else []
    if art_files:
        art_tar = subprocess.Popen(["tar", "-cf", "-", "-C", str(art_dir)] + art_files, stdout=subprocess.PIPE)
        art_ssh = subprocess.run(
            ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
             f"mkdir -p {remote_base}/media && tar -xf - -C {remote_base}/media"],
            stdin=art_tar.stdout, capture_output=True, text=True, timeout=120,
        )
        art_tar.stdout.close()
        if art_ssh.returncode != 0 or art_tar.wait() != 0:
            print(f"✗ Guide art upload failed: {art_ssh.stderr.strip()}")
            return None
        print(f"✓ Uploaded {len(art_files)} guide art files to /guide/media/")

    # Fix permissions
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"chmod -R 755 {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError:
        print("⚠️  Warning: could not fix /guide/ permissions — verify manually")

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded {page_count} guide cluster pages to {wp_url}/guide/")
    return f"{wp_url}/guide/"


SITE_BASE_URL = os.environ.get("WP_URL", "https://gravelgodcycling.com")


def sync_homepage(homepage_file: str):
    """Upload homepage.html to /homepage/index.html on SiteGround via SSH+SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    html_path = Path(homepage_file)
    if not html_path.exists():
        print(f"✗ Homepage HTML not found: {html_path}")
        print("  Run: python3 wordpress/generate_homepage.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/homepage"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # Upload homepage.html as index.html
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(html_path),
                f"{user}@{host}:{remote_base}/index.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
        print(f"✓ Uploaded homepage: {wp_url}/homepage/")
        return f"{wp_url}/homepage/"
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed for homepage: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading homepage: {e}")
        return None


def sync_gravel_weekly(latest_file: str, archive_dir: str):
    """Upload Gravel Weekly latest page and immutable dated issue archive."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh
    latest_path = Path(latest_file)
    archive_path = Path(archive_dir)
    if not latest_path.exists():
        print(f"✗ Gravel Weekly HTML not found: {latest_path}")
        print("  Run: python3 wordpress/generate_gravel_weekly.py first")
        return None
    remote_base = "~/www/gravelgodcycling.com/public_html/gravel-weekly"
    try:
        subprocess.run(
            ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
             f"mkdir -p {remote_base}"],
            check=True, capture_output=True, text=True, timeout=15,
        )
        subprocess.run(
            ["scp", "-i", str(SSH_KEY), "-P", port, str(latest_path),
             f"{user}@{host}:{remote_base}/index.html"],
            check=True, capture_output=True, text=True, timeout=30,
        )
        dated_pages = sorted(archive_path.glob("*/index.html")) if archive_path.exists() else []
        for dated_page in dated_pages:
            issue_slug = dated_page.parent.name
            remote_issue = f"{remote_base}/{issue_slug}"
            subprocess.run(
                ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
                 f"mkdir -p {remote_issue}"],
                check=True, capture_output=True, text=True, timeout=15,
            )
            subprocess.run(
                ["scp", "-i", str(SSH_KEY), "-P", port, str(dated_page),
                 f"{user}@{host}:{remote_issue}/index.html"],
                check=True, capture_output=True, text=True, timeout=30,
            )
        wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
        print(f"✓ Uploaded Gravel Weekly + {len(dated_pages)} issue(s): {wp_url}/gravel-weekly/")
        return f"{wp_url}/gravel-weekly/"
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed for Gravel Weekly: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading Gravel Weekly: {e}")
        return None


def sync_about(about_file: str):
    """Upload about.html to /about/index.html on SiteGround via SSH+SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    html_path = Path(about_file)
    if not html_path.exists():
        print(f"✗ About page HTML not found: {html_path}")
        print("  Run: python3 wordpress/generate_about.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/about"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # Upload about.html as index.html
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(html_path),
                f"{user}@{host}:{remote_base}/index.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed for about page: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading about page: {e}")
        return None

    # Upload avatar image if present
    avatar_path = html_path.parent / "matti-avatar-v67.png"  # v6.7 character redraw (new name: long cache)
    if avatar_path.exists():
        try:
            subprocess.run(
                [
                    "scp", "-i", str(SSH_KEY), "-P", port,
                    str(avatar_path),
                    f"{user}@{host}:{remote_base}/matti-avatar-v67.png",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except subprocess.CalledProcessError:
            print("  ⚠ Could not upload matti-avatar-v67.png (non-fatal)")

    # Upload shared CSS/JS assets (about page references them via /race/assets/)
    assets_dir = html_path.parent / "assets"
    remote_assets = "~/www/gravelgodcycling.com/public_html/race/assets"
    for pattern in ("gg-styles.*.css", "gg-scripts.*.js"):
        for asset in assets_dir.glob(pattern):
            try:
                subprocess.run(
                    [
                        "scp", "-i", str(SSH_KEY), "-P", port,
                        str(asset),
                        f"{user}@{host}:{remote_assets}/{asset.name}",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            except subprocess.CalledProcessError:
                print(f"  ⚠ Could not upload {asset.name} (non-fatal)")

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded about page: {wp_url}/about/")
    return f"{wp_url}/about/"


# /athletes/ (receipts spec §5.5). The page is built from the PRIVATE
# receipts ledger (GG_RECEIPTS_PATH); a build from the synthetic fixture or
# with unwritten COPY briefs must never ship.
ATHLETES_UNSHIPPABLE_MARKERS = (
    ('<meta name="gg-receipts-source" content="synthetic">',
     "built from the synthetic fixture; rebuild with GG_RECEIPTS_PATH and GG_BUILD=production"),
    ("[MATTI WRITES", "COPY in wordpress/generate_athletes.py is still unwritten"),
)
# Fixture/template leftovers, whatever the synthetic flag says.
ATHLETES_PLACEHOLDER_PATTERNS = (
    (re.compile(r'data-receipt-id="(?:synthetic|example)-'), "a fixture/template receipt id"),
    (re.compile(r'data-receipt-id="(?!r-\d{3,}")'), "a receipt id that isn't an opaque r-NNN id"),
    (re.compile(r"Test ?Rider|>\s*Example R\.", re.IGNORECASE), "a fixture/template athlete name"),
    (re.compile(r"https?://(?:[^/\"']*\.)?example\.(?:com|org|net)\b", re.IGNORECASE),
     "an example.com/.org result link"),
    (re.compile(r"Example quote text|Example story paragraph|Example coach comment"),
     "ledger-template placeholder text"),
)
_ATHLETES_MEDIA_REF_RE = re.compile(r"/athletes/media/([^\"'\s?#)<>]+)")


def athletes_ship_blockers(html: str) -> list:
    """Reasons the generated /athletes/ HTML must not be deployed."""
    reasons = [why for marker, why in ATHLETES_UNSHIPPABLE_MARKERS if marker in html]
    reasons += [f"page contains {what}" for pattern, what in ATHLETES_PLACEHOLDER_PATTERNS
                if pattern.search(html)]
    return reasons


def athletes_media_problems(html: str, media_dir: Path) -> list:
    """Every /athletes/media/<name> the page uses must exist locally, and every
    local media file must be used (a stray file would ship a screenshot no
    page shows, e.g. after a withdrawal)."""
    referenced = set(_ATHLETES_MEDIA_REF_RE.findall(html))
    local = ({f.name for f in media_dir.iterdir() if f.is_file()}
             if media_dir.is_dir() else set())
    problems = [f"referenced but missing locally: {n}" for n in sorted(referenced - local)]
    problems += [f"local but not referenced by the page: {n}" for n in sorted(local - referenced)]
    return problems


def sync_athletes(athletes_file: str):
    """Upload athletes.html to /athletes/index.html and replace /athletes/media/
    (TrainingPeaks comment screenshots) on SiteGround via SSH.

    The media folder is swapped whole, so an exchange removed from the ledger
    (withdrawal, spec §8) disappears from the server on the next push.
    """
    html_path = Path(athletes_file)
    if not html_path.exists():
        print(f"✗ Athletes page HTML not found: {html_path}")
        print("  Run: GG_BUILD=production GG_RECEIPTS_PATH=... python3 wordpress/generate_athletes.py first")
        return None
    html = html_path.read_text(encoding="utf-8")
    media_dir = html_path.parent / "athletes" / "media"
    blockers = athletes_ship_blockers(html) + athletes_media_problems(html, media_dir)
    if blockers:
        for why in blockers:
            print(f"✗ Refusing to deploy /athletes/: {why}")
        return None

    # Once anything may have changed on the server, always purge the cache:
    # a withdrawn athlete must not linger in SiteGround's copy.
    try:
        result = _upload_athletes(html_path, media_dir)
    finally:
        purged = purge_cache()
    return result if (result and purged) else None


def _upload_athletes(html_path: Path, media_dir: Path):
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    remote_base = "~/www/gravelgodcycling.com/public_html/athletes"
    media_files = sorted(f.name for f in media_dir.glob("*") if f.is_file()) if media_dir.is_dir() else []

    def _ssh(command: str, timeout: int = 30):
        return subprocess.run(
            ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}", command],
            check=True, capture_output=True, text=True, timeout=timeout,
        )

    try:
        _ssh(f"mkdir -p {remote_base} && rm -rf {remote_base}/media.new && mkdir -p {remote_base}/media.new")
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to prepare remote athletes directory: {e.stderr.strip()}")
        return None

    if media_files:
        try:
            tar_cmd = ["tar", "-cf", "-", "-C", str(media_dir)] + media_files
            ssh_cmd = ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
                       f"tar -xf - -C {remote_base}/media.new"]
            tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
            ssh_proc = subprocess.Popen(ssh_cmd, stdin=tar_proc.stdout,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            tar_proc.stdout.close()
            _, stderr = ssh_proc.communicate(timeout=120)
            if ssh_proc.returncode != 0:
                print(f"✗ tar+ssh failed for athletes media: {stderr.decode().strip()}")
                return None
        except subprocess.TimeoutExpired:
            print("✗ Athletes media upload timed out (120s)")
            tar_proc.kill()
            ssh_proc.kill()
            return None

    try:
        subprocess.run(
            ["scp", "-i", str(SSH_KEY), "-P", port, str(html_path),
             f"{user}@{host}:{remote_base}/index.html.new"],
            check=True, capture_output=True, text=True, timeout=30,
        )
        # Swap media and page together, then drop the old media.
        _ssh(f"cd {remote_base} && rm -rf media.old && "
             f"(if [ -d media ]; then mv media media.old; fi) && mv media.new media && "
             f"mv index.html.new index.html && rm -rf media.old")
    except subprocess.CalledProcessError as e:
        print(f"✗ Upload failed for athletes page: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading athletes page: {e}")
        return None

    # Shared CSS/JS assets (the page references them via /race/assets/)
    assets_dir = html_path.parent / "assets"
    remote_assets = "~/www/gravelgodcycling.com/public_html/race/assets"
    for pattern in ("gg-styles.*.css", "gg-scripts.*.js"):
        for asset in assets_dir.glob(pattern):
            try:
                subprocess.run(
                    ["scp", "-i", str(SSH_KEY), "-P", port, str(asset),
                     f"{user}@{host}:{remote_assets}/{asset.name}"],
                    check=True, capture_output=True, text=True, timeout=30,
                )
            except subprocess.CalledProcessError:
                print(f"  ⚠ Could not upload {asset.name} (non-fatal)")

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded athletes page + {len(media_files)} media file(s): {wp_url}/athletes/")
    return f"{wp_url}/athletes/"


def sync_coaching(coaching_file: str):
    """Upload coaching.html to /coaching/index.html on SiteGround via SSH+SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    html_path = Path(coaching_file)
    if not html_path.exists():
        print(f"✗ Coaching page HTML not found: {html_path}")
        print("  Run: python3 wordpress/generate_coaching.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/coaching"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # Upload the page's images (photo, v6.7 cartoon, close art) to
    # /coaching/img/ BEFORE the page, so the live page never points at a
    # picture that isn't there. Any failure stops the deploy.
    img_dir = html_path.parent / "coaching-img"
    images = sorted(img_dir.glob("*.webp")) if img_dir.is_dir() else []
    if not images:
        print(f"✗ No coaching images in {img_dir}. Run: python3 wordpress/generate_coaching.py")
        return None
    try:
        subprocess.run(
            ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}", f"mkdir -p {remote_base}/img"],
            check=True, capture_output=True, text=True, timeout=15,
        )
        subprocess.run(
            ["scp", "-i", str(SSH_KEY), "-P", port, *[str(i) for i in images],
             f"{user}@{host}:{remote_base}/img/"],
            check=True, capture_output=True, text=True, timeout=60,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to upload coaching images: {e.stderr.strip()}")
        return None

    # Upload coaching.html as index.html
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(html_path),
                f"{user}@{host}:{remote_base}/index.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed for coaching page: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading coaching page: {e}")
        return None

    # Upload shared CSS/JS assets (coaching page references them via /race/assets/)
    assets_dir = html_path.parent / "assets"
    remote_assets = "~/www/gravelgodcycling.com/public_html/race/assets"
    for pattern in ("gg-styles.*.css", "gg-scripts.*.js"):
        for asset in assets_dir.glob(pattern):
            try:
                subprocess.run(
                    [
                        "scp", "-i", str(SSH_KEY), "-P", port,
                        str(asset),
                        f"{user}@{host}:{remote_assets}/{asset.name}",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            except subprocess.CalledProcessError:
                print(f"  ⚠ Could not upload {asset.name} (non-fatal)")

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded coaching page: {wp_url}/coaching/")
    return f"{wp_url}/coaching/"


def sync_success(output_dir: str):
    """Upload success pages to SiteGround via SSH+SCP.

    Deploys 4 pages:
      - training-plans-success.html -> /training-plans/success/index.html
      - season-plan-success.html    -> /season-plan/success/index.html
      - coaching-welcome.html       -> /coaching/welcome/index.html
      - consulting-confirmed.html   -> /consulting/confirmed/index.html
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    pages = [
        ("training-plans-success.html", "training-plans/success"),
        ("season-plan-success.html", "season-plan/success"),
        ("coaching-welcome.html", "coaching/welcome"),
        ("consulting-confirmed.html", "consulting/confirmed"),
    ]

    out_dir = Path(output_dir)
    remote_root = "~/www/gravelgodcycling.com/public_html"
    uploaded = []

    for filename, remote_path in pages:
        html_path = out_dir / filename
        if not html_path.exists():
            print(f"✗ Success page not found: {html_path}")
            print("  Run: python3 wordpress/generate_success_pages.py first")
            continue

        remote_dir = f"{remote_root}/{remote_path}"

        # Create remote directory
        try:
            subprocess.run(
                [
                    "ssh", "-i", str(SSH_KEY), "-p", port,
                    f"{user}@{host}",
                    f"mkdir -p {remote_dir}",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=15,
            )
        except subprocess.CalledProcessError as e:
            print(f"✗ Failed to create {remote_path}/: {e.stderr.strip()}")
            continue

        # Upload as index.html
        try:
            subprocess.run(
                [
                    "scp", "-i", str(SSH_KEY), "-P", port,
                    str(html_path),
                    f"{user}@{host}:{remote_dir}/index.html",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            uploaded.append(remote_path)
        except subprocess.CalledProcessError as e:
            print(f"✗ SCP failed for {filename}: {e.stderr.strip()}")
            continue

    # Upload shared CSS/JS assets
    assets_dir = out_dir / "assets"
    remote_assets = f"{remote_root}/race/assets"
    for pattern in ("gg-styles.*.css", "gg-scripts.*.js"):
        for asset in assets_dir.glob(pattern):
            try:
                subprocess.run(
                    [
                        "scp", "-i", str(SSH_KEY), "-P", port,
                        str(asset),
                        f"{user}@{host}:{remote_assets}/{asset.name}",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            except subprocess.CalledProcessError:
                print(f"  ⚠ Could not upload {asset.name} (non-fatal)")

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    for path in uploaded:
        print(f"✓ Uploaded success page: {wp_url}/{path}/")

    if len(uploaded) == len(pages):
        print(f"✓ All {len(uploaded)} success pages deployed")
    elif uploaded:
        print(f"⚠ {len(uploaded)}/{len(pages)} success pages deployed")
    else:
        print("✗ No success pages deployed")
        return None

    return uploaded


def sync_consulting(consulting_file: str):
    """Upload consulting.html to /consulting/index.html on SiteGround via SSH+SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    html_path = Path(consulting_file)
    if not html_path.exists():
        print(f"✗ Consulting page HTML not found: {html_path}")
        print("  Run: python3 wordpress/generate_consulting.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/consulting"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # Upload consulting.html as index.html
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(html_path),
                f"{user}@{host}:{remote_base}/index.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed for consulting page: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading consulting page: {e}")
        return None

    # Upload shared CSS/JS assets (consulting page references them via /race/assets/)
    assets_dir = html_path.parent / "assets"
    remote_assets = "~/www/gravelgodcycling.com/public_html/race/assets"
    for pattern in ("gg-styles.*.css", "gg-scripts.*.js"):
        for asset in assets_dir.glob(pattern):
            try:
                subprocess.run(
                    [
                        "scp", "-i", str(SSH_KEY), "-P", port,
                        str(asset),
                        f"{user}@{host}:{remote_assets}/{asset.name}",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            except subprocess.CalledProcessError:
                print(f"  ⚠ Could not upload {asset.name} (non-fatal)")

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded consulting page: {wp_url}/consulting/")
    return f"{wp_url}/consulting/"


def sync_consult_intake(consult_intake_file: str):
    """Upload consult-intake.html to /consulting/intake/index.html on SiteGround via SSH+SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    html_path = Path(consult_intake_file)
    if not html_path.exists():
        print(f"✗ Consult intake page HTML not found: {html_path}")
        print("  Run: python3 wordpress/generate_consult_intake.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/consulting/intake"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # Upload consult-intake.html as index.html
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(html_path),
                f"{user}@{host}:{remote_base}/index.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed for consult intake page: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading consult intake page: {e}")
        return None

    # Upload shared CSS/JS assets (intake page references them via /race/assets/)
    assets_dir = html_path.parent / "assets"
    remote_assets = "~/www/gravelgodcycling.com/public_html/race/assets"
    for pattern in ("gg-styles.*.css", "gg-scripts.*.js"):
        for asset in assets_dir.glob(pattern):
            try:
                subprocess.run(
                    [
                        "scp", "-i", str(SSH_KEY), "-P", port,
                        str(asset),
                        f"{user}@{host}:{remote_assets}/{asset.name}",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            except subprocess.CalledProcessError:
                print(f"  ⚠ Could not upload {asset.name} (non-fatal)")

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded consult intake page: {wp_url}/consulting/intake/")
    return f"{wp_url}/consulting/intake/"


def sync_legal(output_dir: str):
    """Upload privacy.html, terms.html, cookies.html to /privacy/, /terms/, /cookies/ on SiteGround."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    out = Path(output_dir)
    pages = {"privacy": "privacy.html", "terms": "terms.html", "cookies": "cookies.html"}
    uploaded = []

    for slug, filename in pages.items():
        html_path = out / filename
        if not html_path.exists():
            print(f"✗ Legal page not found: {html_path}")
            print("  Run: python3 wordpress/generate_legal_pages.py first")
            continue

        remote_dir = f"~/www/gravelgodcycling.com/public_html/{slug}"
        try:
            subprocess.run(
                ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}", f"mkdir -p {remote_dir}"],
                check=True, capture_output=True, text=True, timeout=15,
            )
            subprocess.run(
                ["scp", "-i", str(SSH_KEY), "-P", port, str(html_path), f"{user}@{host}:{remote_dir}/index.html"],
                check=True, capture_output=True, text=True, timeout=30,
            )
            uploaded.append(slug)
        except subprocess.CalledProcessError as e:
            print(f"✗ Failed to upload {slug}: {e.stderr.strip()}")

    if uploaded:
        wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
        for slug in uploaded:
            print(f"✓ Uploaded legal page: {wp_url}/{slug}/")

    # Upload shared CSS/JS assets
    assets_dir = out / "assets"
    remote_assets = "~/www/gravelgodcycling.com/public_html/race/assets"
    for pattern in ("gg-styles.*.css", "gg-scripts.*.js"):
        for asset in assets_dir.glob(pattern):
            try:
                subprocess.run(
                    ["scp", "-i", str(SSH_KEY), "-P", port, str(asset), f"{user}@{host}:{remote_assets}/{asset.name}"],
                    check=True, capture_output=True, text=True, timeout=30,
                )
            except subprocess.CalledProcessError:
                pass

    return uploaded or None


def sync_consent():
    """Upload gg-cookie-consent.php mu-plugin to SiteGround."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    mu_plugin = Path(__file__).parent.parent / "wordpress" / "mu-plugins" / "gg-cookie-consent.php"
    if not mu_plugin.exists():
        print(f"✗ Cookie consent mu-plugin not found: {mu_plugin}")
        return None

    remote = "~/www/gravelgodcycling.com/public_html/wp-content/mu-plugins/gg-cookie-consent.php"
    try:
        subprocess.run(
            ["scp", "-i", str(SSH_KEY), "-P", port, str(mu_plugin), f"{user}@{host}:{remote}"],
            check=True, capture_output=True, text=True, timeout=30,
        )
        print("✓ Deployed gg-cookie-consent.php mu-plugin")
        return True
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to deploy cookie consent: {e.stderr.strip()}")
        return None


def sync_training_plans(training_plans_file: str):
    """Upload training-plans/index.html to /products/training-plans/ on SiteGround via SSH+SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    html_path = Path(training_plans_file)
    if not html_path.exists():
        print(f"✗ Training plans page HTML not found: {html_path}")
        print("  Run: python3 wordpress/generate_training_plans.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/products/training-plans"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # Upload training-plans/index.html as index.html
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(html_path),
                f"{user}@{host}:{remote_base}/index.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed for training plans page: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading training plans page: {e}")
        return None

    # Upload shared CSS/JS assets (training plans page references them via /race/assets/)
    assets_dir = html_path.parent.parent / "assets"
    if not assets_dir.exists():
        assets_dir = html_path.parent / "assets"
    remote_assets = "~/www/gravelgodcycling.com/public_html/race/assets"
    for pattern in ("gg-styles.*.css", "gg-scripts.*.js"):
        for asset in assets_dir.glob(pattern):
            try:
                subprocess.run(
                    [
                        "scp", "-i", str(SSH_KEY), "-P", port,
                        str(asset),
                        f"{user}@{host}:{remote_assets}/{asset.name}",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            except subprocess.CalledProcessError:
                print(f"  ⚠ Could not upload {asset.name} (non-fatal)")

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded training plans page: {wp_url}/products/training-plans/")
    return f"{wp_url}/products/training-plans/"


def sync_plan_intake():
    """Upload the two-step questionnaire's step 2 via SSH+SCP:

      wordpress/output/plan-details.html → /training-plans/details/index.html

    It comes from wordpress/generate_plan_intake_pages.py, with its JS
    inlined, plus the shared CSS/JS it references under /race/assets/. Its
    slug is in ROOT_CANONICAL_SLUGS so the generic sync_pages /race/ sweep
    never ships it at /race/plan-details/ (the trap sync_season_plan's
    docstring describes). Step 1 (/training-plans/start/) was retired with
    the one-off plan (2026-11-13) and 302s to /questionnaire/ once
    --sync-redirects runs; step 2 stays for buyers of the old checkout.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    output_dir = Path("wordpress/output")
    pages = [
        (output_dir / "plan-details.html", "training-plans/details"),
        # Static copy of the 4-weekly questionnaire: a real directory is
        # served before WordPress, so /questionnaire/ shows the form even when
        # the Elementor page 5017 is edited away from it (2026-12-01).
        (output_dir / "plan-questionnaire.html", "questionnaire"),
    ]
    missing = [str(p) for p, _ in pages if not p.exists()]
    if missing:
        print(f"✗ Plan intake HTML not found: {', '.join(missing)}")
        print("  Run: python3 wordpress/generate_plan_intake_pages.py first")
        return None

    # Shared CSS/JS first: a page whose stylesheet hasn't landed renders bare.
    remote_assets = "~/www/gravelgodcycling.com/public_html/race/assets"
    for pattern in ("gg-styles.*.css", "gg-scripts.*.js"):
        for asset in (output_dir / "assets").glob(pattern):
            try:
                subprocess.run(
                    ["scp", "-i", str(SSH_KEY), "-P", port, str(asset),
                     f"{user}@{host}:{remote_assets}/{asset.name}"],
                    check=True, capture_output=True, text=True, timeout=30,
                )
            except subprocess.CalledProcessError:
                print(f"  ⚠ Could not upload {asset.name} (non-fatal)")

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    urls = []
    for html_path, remote_rel in pages:
        remote_base = f"~/www/gravelgodcycling.com/public_html/{remote_rel}"
        try:
            subprocess.run(
                ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
                 f"mkdir -p {remote_base}"],
                check=True, capture_output=True, text=True, timeout=15,
            )
            subprocess.run(
                ["scp", "-i", str(SSH_KEY), "-P", port, str(html_path),
                 f"{user}@{host}:{remote_base}/index.html"],
                check=True, capture_output=True, text=True, timeout=30,
            )
        except subprocess.CalledProcessError as e:
            print(f"✗ Upload failed for /{remote_rel}/: {e.stderr.strip()}")
            return None
        except Exception as e:  # noqa: BLE001
            print(f"✗ Error uploading /{remote_rel}/: {e}")
            return None
        url = f"{wp_url}/{remote_rel}/"
        print(f"✓ Uploaded plan intake page: {url}")
        urls.append(url)
    return urls


def sync_season_review(variants: str = "athlete"):
    """Upload season review questionnaires to /coaching/season-review/[<slug>/].

    One page per variant (docs/specs/goals-2027-funnel-spec.md). The athlete
    version is a private link Matti sends; the rest are noindex too.

    Each page's og:image is its own card at /og/page-season-review*.jpg
    (scripts/generate_page_og.py), so the card is uploaded first; a page whose
    card is missing or didn't upload is not uploaded (it would unfurl with a
    broken preview).
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    wanted = [v.strip() for v in variants.split(",") if v.strip()]
    sys.path.insert(0, str(Path("wordpress").resolve()))
    try:
        from generate_season_review import og_image_name, output_name, page_path
    except Exception as e:  # noqa: BLE001
        print(f"✗ Could not load the season review generator: {e}")
        return None
    og_remote = "~/www/gravelgodcycling.com/public_html/og"

    urls = []
    for slug in wanted:
        name = output_name(slug)
        html_path = Path("wordpress/output") / name
        if not html_path.exists():
            print(f"✗ Season review HTML not found: {html_path}")
            print(f"  Run: python3 wordpress/generate_season_review.py --variant {slug} first")
            continue

        card = Path("wordpress/output/og") / og_image_name(slug)
        if not card.exists():
            print(f"✗ Share card not found: {card} — page not uploaded")
            print("  Run: python3 scripts/generate_page_og.py first")
            continue
        try:
            subprocess.run(
                ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
                 f"mkdir -p {og_remote}"],
                check=True, capture_output=True, text=True, timeout=15,
            )
            subprocess.run(
                ["scp", "-i", str(SSH_KEY), "-P", port, str(card),
                 f"{user}@{host}:{og_remote}/{og_image_name(slug)}"],
                check=True, capture_output=True, text=True, timeout=30,
            )
        except subprocess.CalledProcessError as e:
            print(f"✗ Share card upload failed for '{slug}', page not uploaded: {e.stderr.strip()}")
            continue
        except Exception as e:  # noqa: BLE001
            print(f"✗ Share card failed for '{slug}', page not uploaded: {e}")
            continue

        path = page_path(slug)  # /goals/, /coaching/exit/ or /coaching/season-review/<slug>/
        remote_base = "~/www/gravelgodcycling.com/public_html" + path.rstrip("/")
        try:
            subprocess.run(
                ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
                 f"mkdir -p {remote_base}"],
                check=True, capture_output=True, text=True, timeout=15,
            )
            subprocess.run(
                ["scp", "-i", str(SSH_KEY), "-P", port, str(html_path),
                 f"{user}@{host}:{remote_base}/index.html"],
                check=True, capture_output=True, text=True, timeout=30,
            )
        except subprocess.CalledProcessError as e:
            print(f"✗ Upload failed for season review '{slug}': {e.stderr.strip()}")
            continue
        except Exception as e:  # noqa: BLE001
            print(f"✗ Error uploading season review '{slug}': {e}")
            continue

        wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
        url = wp_url + path
        print(f"✓ Uploaded season review '{slug}': {url}")
        urls.append(url)

    return urls or None


def sync_season_plan():
    """RETIRED 2026-10-23: /season-plan/ now 301s to /questionnaire/ (see
    REDIRECT_BLOCK); there is nothing to upload. Kept so the flag fails loudly
    instead of shipping a retired product page.

    Was: upload the Season Plan intake to /season-plan/index.html on
    SiteGround via SSH+SCP.

    A sol review of D9's build found this page had no deploy path at all:
    "season-plan" wasn't in ROOT_CANONICAL_SLUGS, so the generic sync_pages
    /race/ sweep would have picked up wordpress/output/season-plan.html and
    shipped it at /race/season-plan/ instead of /season-plan/. Mirrors
    sync_season_review's single-page upload pattern.
    """
    print("✗ The Season Plan is retired: /season-plan/ redirects to "
          "/questionnaire/ (run --sync-redirects). Nothing uploaded.")
    return None
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    html_path = Path("wordpress/output/season-plan.html")
    if not html_path.exists():
        print(f"✗ Season Plan HTML not found: {html_path}")
        print("  Run: python3 wordpress/generate_season_plan_form.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/season-plan"
    try:
        subprocess.run(
            ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
             f"mkdir -p {remote_base}"],
            check=True, capture_output=True, text=True, timeout=15,
        )
        subprocess.run(
            ["scp", "-i", str(SSH_KEY), "-P", port, str(html_path),
             f"{user}@{host}:{remote_base}/index.html"],
            check=True, capture_output=True, text=True, timeout=30,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Upload failed for /season-plan/: {e.stderr.strip()}")
        return None
    except Exception as e:  # noqa: BLE001
        print(f"✗ Error uploading /season-plan/: {e}")
        return None

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    url = f"{wp_url}/season-plan/"
    print(f"✓ Uploaded /season-plan/: {url}")
    return url


def sync_coaching_apply(apply_file: str):
    """Upload coaching-apply.html to /coaching/apply/index.html on SiteGround via SSH+SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    html_path = Path(apply_file)
    if not html_path.exists():
        print(f"✗ Coaching apply HTML not found: {html_path}")
        print("  Run: python3 wordpress/generate_coaching_apply.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/coaching/apply"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # Upload coaching-apply.html as index.html
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(html_path),
                f"{user}@{host}:{remote_base}/index.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed for coaching apply page: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading coaching apply page: {e}")
        return None

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded coaching apply page: {wp_url}/coaching/apply/")
    return f"{wp_url}/coaching/apply/"


def sync_og(og_dir: str):
    """Upload OG images to /og/ on SiteGround via tar+ssh pipe.

    Only syncs *.jpg files (ignores stale .png artifacts).
    Uses tar pipe for efficiency — all files in one connection.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    og_path = Path(og_dir)
    if not og_path.exists():
        print(f"✗ OG image directory not found: {og_path}")
        return None

    jpg_files = list(og_path.glob("*.jpg"))
    if not jpg_files:
        print(f"✗ No .jpg files found in {og_path}")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/og"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # tar+ssh pipe: local tar → ssh → remote tar extract
    # Only include *.jpg files
    filenames = [f.name for f in jpg_files]
    print(f"  Uploading {len(filenames)} OG images via tar+ssh...")

    try:
        tar_cmd = ["tar", "-cf", "-", "-C", str(og_path)] + filenames
        ssh_cmd = [
            "ssh", "-i", str(SSH_KEY), "-p", port,
            f"{user}@{host}",
            f"tar -xf - -C {remote_base}",
        ]

        tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
        ssh_proc = subprocess.Popen(ssh_cmd, stdin=tar_proc.stdout,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        tar_proc.stdout.close()
        stdout, stderr = ssh_proc.communicate(timeout=120)

        if ssh_proc.returncode != 0:
            print(f"✗ tar+ssh failed: {stderr.decode().strip()}")
            return None

        wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
        print(f"✓ Uploaded {len(filenames)} OG images to {wp_url}/og/")
        return f"{wp_url}/og/"
    except subprocess.TimeoutExpired:
        print("✗ Upload timed out (120s)")
        tar_proc.kill()
        ssh_proc.kill()
        return None
    except Exception as e:
        print(f"✗ Error uploading OG images: {e}")
        return None


def sync_tp(tp_dir: str):
    """Upload TP-listing images (header + includes-grid) to /tp/ on
    SiteGround via tar+ssh pipe. Same pattern as sync_og — only syncs
    *.jpg files (ignores stale artifacts), tar pipe for one connection.
    Does NOT upload manifest.json (that's a build-time artifact, not a
    hosted asset the TP descriptions reference).
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    tp_path = Path(tp_dir)
    if not tp_path.exists():
        print(f"✗ TP listing image directory not found: {tp_path}")
        return None

    jpg_files = list(tp_path.glob("*.jpg"))
    if not jpg_files:
        print(f"✗ No .jpg files found in {tp_path}")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/tp"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # tar+ssh pipe: local tar → ssh → remote tar extract
    # Only include *.jpg files
    filenames = [f.name for f in jpg_files]
    print(f"  Uploading {len(filenames)} TP listing images via tar+ssh...")

    try:
        tar_cmd = ["tar", "-cf", "-", "-C", str(tp_path)] + filenames
        ssh_cmd = [
            "ssh", "-i", str(SSH_KEY), "-p", port,
            f"{user}@{host}",
            f"tar -xf - -C {remote_base}",
        ]

        tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
        ssh_proc = subprocess.Popen(ssh_cmd, stdin=tar_proc.stdout,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        tar_proc.stdout.close()
        stdout, stderr = ssh_proc.communicate(timeout=120)

        if ssh_proc.returncode != 0:
            print(f"✗ tar+ssh failed: {stderr.decode().strip()}")
            return None

        wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
        print(f"✓ Uploaded {len(filenames)} TP listing images to {wp_url}/tp/")
        return f"{wp_url}/tp/"
    except subprocess.TimeoutExpired:
        print("✗ Upload timed out (120s)")
        tar_proc.kill()
        ssh_proc.kill()
        return None
    except Exception as e:
        print(f"✗ Error uploading TP listing images: {e}")
        return None


# Utility pages whose canonical URL is the site ROOT — sync_pages must not
# ship them under /race/ (duplicate content; removed + 301'd 2026-07-23).
ROOT_CANONICAL_SLUGS = frozenset({
    "about", "articles", "athletes", "coaching", "consulting", "cookies", "course",
    "gravel-tv", "gravel-weekly", "guide", "homepage", "insights", "privacy", "terms",
    "training-plans", "season-plan",
    # Two-step questionnaire (2026-10-23): /training-plans/start/ and
    # /training-plans/details/, deployed by --sync-plan-intake.
    "plan-start", "plan-details",
    # Static /questionnaire/ (2026-12-02), deployed by --sync-plan-intake.
    "plan-questionnaire",
})

RACE_DATA_DIR = Path(__file__).resolve().parent.parent / "race-data"


# ── Prep-kit deploy gate (#122) ──────────────────────────────────────────────
# Every generated race page links to /race/{slug}/prep-kit/. generate_prep_kit.py
# runs in preflight, but publishing the kits needed the separate --sync-prep-kits
# opt-in, so race-add deploys kept shipping race pages whose kit URL 404'd (12+
# slugs by 2026-09-04). Rule: when race pages ship, their kits ship in the same
# run — or the deploy refuses to start and names the slugs. --no-prep-kit-gate
# is the only way past it.

def prep_kit_gate(page_slugs, kit_slugs, race_slugs):
    """Pure gate decision, no filesystem or network.

    ``gated`` = race profiles about to ship (a page slug that has a race-data
    profile; hub/utility/VS pages are not gated). ``missing`` = the gated slugs
    with no generated kit HTML. Returns (gated, missing), both sorted.
    """
    gated = sorted(set(page_slugs) & set(race_slugs))
    kits = set(kit_slugs)
    missing = [slug for slug in gated if slug not in kits]
    return gated, missing


def check_prep_kit_gate(pages_dir, prep_kit_dir, race_data_dir=None):
    """Filesystem wrapper for prep_kit_gate(); returns (gated, missing)."""
    pages_path = Path(pages_dir)
    kit_path = Path(prep_kit_dir)
    race_path = Path(race_data_dir) if race_data_dir else RACE_DATA_DIR
    pages = [f.stem for f in pages_path.glob("*.html") if f.stem not in ROOT_CANONICAL_SLUGS]
    kits = [f.stem for f in kit_path.glob("*.html")]
    races = [f.stem for f in race_path.glob("*.json")]
    return prep_kit_gate(pages, kits, races)


def apply_prep_kit_gate(args) -> None:
    """Enforce the gate on a parsed CLI namespace, before any sync runs.

    No-op unless --sync-pages is requested (and --no-prep-kit-gate is not).
    Exits 1 — having pushed nothing — if any race page about to ship has no
    generated kit; otherwise turns --sync-prep-kits on so the kits ship in
    this same deploy.
    """
    if not args.sync_pages or args.no_prep_kit_gate:
        return
    gated, missing = check_prep_kit_gate(args.pages_dir, args.prep_kit_dir)
    if missing:
        print(f"✗ PREP-KIT GATE: {len(missing)} of {len(gated)} race pages about to ship "
              f"have no generated prep kit in {args.prep_kit_dir} — nothing was pushed.")
        for slug in missing:
            print(f"    {slug}  → /race/{slug}/prep-kit/ would 404")
        print("  Fix: python3 wordpress/generate_prep_kit.py --all, then re-run this deploy.")
        print("  Escape hatch (ships the 404s knowingly): --no-prep-kit-gate")
        sys.exit(1)
    if gated and not args.sync_prep_kits:
        print(f"  Prep-kit gate: {len(gated)} race pages ship with their kits — "
              f"adding --sync-prep-kits to this deploy")
        args.sync_prep_kits = True


# Markdown gate (2026-09-09): every race page emits
# <link rel="alternate" type="text/markdown" href="/race/{slug}.md">, so a race
# page shipped without its Markdown mirror is a guaranteed 404 the weekly
# link-check flags. 30 profiles drifted that way before anything caught it.
# Same shape as the prep-kit gate: decided before any sync, refuses and names
# the slugs, otherwise auto-adds --sync-markdown. --no-markdown-gate is the
# only way past it.

def markdown_gate(page_slugs, md_slugs, race_slugs):
    """Pure gate decision, no filesystem or network. Returns (gated, missing)."""
    gated = sorted(set(page_slugs) & set(race_slugs))
    mds = set(md_slugs)
    missing = [slug for slug in gated if slug not in mds]
    return gated, missing


def check_markdown_gate(pages_dir, markdown_dir, race_data_dir=None):
    """Filesystem wrapper for markdown_gate(); returns (gated, missing)."""
    pages_path = Path(pages_dir)
    md_path = Path(markdown_dir)
    race_path = Path(race_data_dir) if race_data_dir else RACE_DATA_DIR
    pages = [f.stem for f in pages_path.glob("*.html") if f.stem not in ROOT_CANONICAL_SLUGS]
    mds = [f.stem for f in md_path.glob("*.md")]
    races = [f.stem for f in race_path.glob("*.json")]
    return markdown_gate(pages, mds, races)


def apply_markdown_gate(args) -> None:
    """Enforce the Markdown gate on a parsed CLI namespace, before any sync runs.

    No-op unless --sync-pages is requested (and --no-markdown-gate is not).
    Exits 1 — having pushed nothing — if any race page about to ship has no
    generated Markdown profile; otherwise turns --sync-markdown on so the
    mirrors ship in this same deploy.
    """
    if not args.sync_pages or args.no_markdown_gate:
        return
    gated, missing = check_markdown_gate(args.pages_dir, args.markdown_dir)
    if missing:
        print(f"✗ MARKDOWN GATE: {len(missing)} of {len(gated)} race pages about to ship "
              f"have no generated Markdown profile in {args.markdown_dir} — nothing was pushed.")
        for slug in missing:
            print(f"    {slug}  → /race/{slug}.md would 404")
        print("  Fix: python3 scripts/generate_markdown_profiles.py, then re-run this deploy.")
        print("  Escape hatch (ships the 404s knowingly): --no-markdown-gate")
        sys.exit(1)
    if gated and not args.sync_markdown:
        print(f"  Markdown gate: {len(gated)} race pages ship with their Markdown mirrors — "
              f"adding --sync-markdown to this deploy")
        args.sync_markdown = True


# ── Atomic bulk upload (2026-09-25 incident) ─────────────────────────────────
# sync_pages()/sync_prep_kits()/sync_markdown() used to tar straight into the
# LIVE directory over one ssh pipe with a flat 300s timeout, plus a couple of
# separate short ssh calls (mkdir/chmod) with 15s timeouts. SiteGround's SSH
# had a slow patch on 2026-09-25: one of those steps aborted partway through
# and left a truncated page live (race/nordic-chase-berlin-copenhagen-gravel/
# prep-kit/index.html cut mid-file — a copy checker (lint gate) never runs on
# a live server, so nothing caught it before it served to visitors).
#
# Fix: every bulk sync now goes through _atomic_tar_deploy(), which (1) tars
# into a FRESH, uniquely-named staging directory on the server instead of the
# live one, (2) verifies every expected file landed there intact, and only
# then (3) moves everything into place with one fast, purely-local (no
# network) server-side operation. If step 2 fails, the live directory is
# never touched and the staging directory is left in place for inspection.

DEPLOY_STAGING_ROOT = "~/deploy-staging"
DEPLOY_LOCK_PATH = f"{DEPLOY_STAGING_ROOT}/.lock"
DEPLOY_LOCK_STALE_SECONDS = 30 * 60

# Set True the first time this run actually opens the shared multiplexed ssh
# connection (see _ssh_multiplex_opts) — lets the CLI close it exactly once
# at the very end of a run instead of guessing whether it was ever opened.
_ssh_connection_used = False

# (host, user, port) tuples we've already checked for a stale leftover
# control-socket file this process. Checked (and cleaned up) at most once
# per run per credential set — see _ensure_no_stale_socket.
_control_sockets_checked = set()


def _ssh_control_path(host: str, user: str, port: str) -> str:
    """Short, deterministic-per-run control socket path so every ssh/scp
    call this run makes reuses a single multiplexed (shared) connection
    instead of re-handshaking for every small command — that re-handshaking
    is what a slow SSH patch turns into aborted steps. Hashed (not the raw
    user/host/port) and placed directly under /tmp (not
    tempfile.gettempdir(), which on macOS resolves to a long per-process
    sandbox path like /var/folders/.../T/) so the final path stays well
    under the ~104-byte limit most platforms enforce on AF_UNIX socket
    paths — a long path here doesn't fail loudly, it makes ssh silently
    refuse to bind the control socket and every single ssh call in the run
    fails. PID-scoped so two concurrent push_wordpress.py runs never share
    (and don't fight over closing) the same control master."""
    digest = hashlib.sha1(f"{user}@{host}:{port}:{os.getpid()}".encode()).hexdigest()[:16]
    path = f"/tmp/gg-ssh-{digest}.sock"
    _ensure_no_stale_socket(host, user, port, path)
    return path


def _ensure_no_stale_socket(host: str, user: str, port: str, path: str) -> None:
    """A file already sitting at our own about-to-be-used control path can
    only be a leftover from a previous process that happened to reuse this
    exact PID and crashed before its `ssh -O exit` cleanup ran (this
    process hasn't created one yet) — remove it so ControlMaster=auto
    doesn't try to dial a dead master and fail every ssh call this run
    makes. Runs at most once per (host, user, port) per process — after
    that, a file at this path is our own live master, not a stale one."""
    key = (host, user, port)
    if key in _control_sockets_checked:
        return
    _control_sockets_checked.add(key)
    try:
        os.unlink(path)
    except OSError:
        pass


def _ssh_multiplex_opts(host: str, user: str, port: str) -> list:
    """-o flags enabling connection reuse (ControlMaster/ControlPath/
    ControlPersist), passed on the command line — nothing in ~/.ssh/config
    needs to change for this to work. ControlPersist is long enough to
    outlast the gaps between pages/prep-kits/markdown within one run; the
    CLI closes the master explicitly once at the end (see
    _close_shared_ssh_connection_if_used) rather than waiting it out."""
    global _ssh_connection_used
    _ssh_connection_used = True
    return [
        "-o", "ControlMaster=auto",
        "-o", f"ControlPath={_ssh_control_path(host, user, port)}",
        "-o", "ControlPersist=120s",
    ]


def _ssh_argv(host: str, user: str, port: str, remote_cmd: str) -> list:
    """Base ssh argv (with connection-reuse options) for a one-shot remote
    command, e.g. "mkdir -p ..." or "bash -s" (script piped via stdin)."""
    return (
        ["ssh", "-i", str(SSH_KEY), "-p", port]
        + _ssh_multiplex_opts(host, user, port)
        + [f"{user}@{host}", remote_cmd]
    )


def _close_control_master(host: str, user: str, port: str) -> None:
    """Best-effort: tell the multiplexed master to exit, rather than
    waiting out the ControlPersist window. Never raises — this is cleanup,
    not part of the deploy's success/failure path. Called once per run (see
    _close_shared_ssh_connection_if_used), not once per bulk sync — the
    three bulk syncs share one connection across the whole run."""
    try:
        subprocess.run(
            ["ssh", "-i", str(SSH_KEY), "-p", port]
            + _ssh_multiplex_opts(host, user, port)
            + ["-O", "exit", f"{user}@{host}"],
            capture_output=True, text=True, timeout=10,
        )
    except Exception:  # noqa: BLE001 — cleanup only, never fail the run over it
        pass


def _close_shared_ssh_connection_if_used() -> None:
    """Call once, at the very end of a push_wordpress.py run. No-op if the
    shared connection was never opened this run (e.g. no bulk sync ran, or
    every one was a --dry-run, which never opens a real ssh connection at
    all)."""
    if not _ssh_connection_used:
        return
    ssh = get_ssh_credentials()
    if ssh:
        _close_control_master(*ssh)


def _run_with_retry(cmd, *, timeout, input_text=None, retries=2, backoff=2):
    """Run a short ssh/scp command, retrying a failure (non-zero exit or a
    timeout) once or twice with linear backoff before giving up. SiteGround's
    SSH has slow patches where a single handshake stall shouldn't sink an
    otherwise-healthy deploy. Every command this wraps is idempotent (mkdir
    -p, a read-only verify script, launching the promote script — that
    launch is itself guarded by its own atomic lock, see
    _upload_and_launch_promotion), so retrying it is always safe.

    Raises subprocess.TimeoutExpired if every attempt timed out and none
    produced a result; otherwise returns the last CompletedProcess (which
    may still have a non-zero returncode — the caller decides what that
    means)."""
    last_result = None
    last_error = None
    for attempt in range(retries + 1):
        try:
            result = subprocess.run(
                cmd, input=input_text, capture_output=True, text=True, timeout=timeout,
            )
            if result.returncode == 0:
                return result
            last_result = result
        except subprocess.TimeoutExpired as e:
            last_error = e
        if attempt < retries:
            time.sleep(backoff * (attempt + 1))
    if last_result is not None:
        return last_result
    raise last_error


def _run_ssh_level_retry(cmd, *, timeout, input_text=None, retries=2, backoff=2):
    """Like _run_with_retry, but only retries when ssh ITSELF failed to
    connect/authenticate (OpenSSH's dedicated exit code 255 for that) — not
    when the remote command ran and returned its own non-zero exit. Used
    only for the deploy lock's `mkdir` (genuinely NOT idempotent — a second
    `mkdir` on the same path is supposed to fail): blindly retrying a
    non-255 failure there could make us misread our own just-succeeded lock
    as "held by someone else" if the confirmation of our first attempt got
    lost in transit."""
    last_result = None
    last_error = None
    for attempt in range(retries + 1):
        try:
            result = subprocess.run(
                cmd, input=input_text, capture_output=True, text=True, timeout=timeout,
            )
            if result.returncode != 255:
                return result
            last_result = result
        except subprocess.TimeoutExpired as e:
            last_error = e
        if attempt < retries:
            time.sleep(backoff * (attempt + 1))
    if last_result is not None:
        return last_result
    raise last_error


def _acquire_deploy_lock(host: str, user: str, port: str, *, force: bool = False) -> tuple:
    """Atomically claim `~/deploy-staging/.lock` (a plain `mkdir`, which
    fails if the directory already exists) so two bulk syncs — same kind or
    different, same process or a second concurrent invocation of
    push_wordpress.py — never run at once and step on each other's staging/
    promote/remote_base writes. The `mkdir` and writing `pid=.../started=...`
    to `.lock/owner` are one combined remote command (not two round trips)
    so there's the smallest possible window where the lock dir exists
    without its owner marker. Returns (True, "") once acquired. On failure,
    (False, message) — the message names the current holder and, once the
    lock is stale (older than DEPLOY_LOCK_STALE_SECONDS, OR has no owner
    marker at all — which given the combined command above almost always
    means an earlier attempt of OURS created the lock but we never saw the
    confirmation, e.g. the connection dropped right after), says to pass
    --force-unlock."""
    owner_info = f"pid={os.getpid()} started={int(time.time())}"
    try:
        result = _run_ssh_level_retry(
            _ssh_argv(host, user, port,
                      f"mkdir -p {DEPLOY_STAGING_ROOT} && mkdir {DEPLOY_LOCK_PATH} && "
                      f"echo '{owner_info}' > {DEPLOY_LOCK_PATH}/owner"),
            timeout=15,
        )
    except subprocess.TimeoutExpired:
        return False, "Could not reach the server to check the deploy lock (timed out)."

    if result.returncode == 0:
        return True, ""

    owner_result = subprocess.run(
        _ssh_argv(host, user, port, f"cat {DEPLOY_LOCK_PATH}/owner 2>/dev/null"),
        capture_output=True, text=True, timeout=15,
    )
    current_owner = owner_result.stdout.strip()
    is_unknown = not current_owner
    display_owner = current_owner or "unknown owner — no marker file at all"
    match = re.search(r"started=(\d+)", current_owner)
    age = (time.time() - int(match.group(1))) if match else None
    is_stale = is_unknown or (age is not None and age > DEPLOY_LOCK_STALE_SECONDS)
    age_desc = f"{int(age // 60)} min old" if age is not None else "age unknown"

    if is_stale and force:
        # Narrow (not eliminate) the TOCTOU window between deciding the
        # lock is stale and removing it: re-read the owner file right
        # before deleting, and only proceed if it's still the exact same
        # owner info we just judged stale. If someone else legitimately
        # grabbed the lock in between, back off instead of deleting their
        # fresh lock out from under them.
        recheck = subprocess.run(
            _ssh_argv(host, user, port, f"cat {DEPLOY_LOCK_PATH}/owner 2>/dev/null"),
            capture_output=True, text=True, timeout=15,
        )
        if recheck.stdout.strip() != current_owner:
            return False, ("The deploy lock changed while checking whether it was stale — "
                            "another process may have just acquired it. Try again.")
        subprocess.run(
            _ssh_argv(host, user, port, f"rm -rf {DEPLOY_LOCK_PATH}"),
            capture_output=True, text=True, timeout=15,
        )
        return _acquire_deploy_lock(host, user, port, force=False)

    if is_stale:
        return False, (f"Deploy lock is held ({display_owner}, {age_desc}) and looks stale "
                        f"(>{DEPLOY_LOCK_STALE_SECONDS // 60} min old, or no owner marker at "
                        f"all) — pass --force-unlock to clear it and proceed.")
    return False, (f"Another deploy is already running ({display_owner}, {age_desc}). Wait "
                    f"for it to finish, or pass --force-unlock if you're sure it's dead.")


def _release_deploy_lock(host: str, user: str, port: str) -> None:
    """Best-effort: release the remote deploy lock. Never raises — this is
    cleanup, not part of the deploy's success/failure path."""
    try:
        subprocess.run(
            _ssh_argv(host, user, port, f"rm -rf {DEPLOY_LOCK_PATH}"),
            capture_output=True, text=True, timeout=15,
        )
    except Exception:  # noqa: BLE001
        pass


def _remote_path_expr(path: str) -> str:
    """One literal shell word, preserving only the supported leading ~/ expansion.

    Quote the suffix separately so spaces and shell syntax stay data while
    Bash still expands an unquoted tilde prefix. Other paths are literal.
    """
    if path == "~":
        return "~"
    if path.startswith("~/"):
        return "~/" + shlex.quote(path[2:])
    return shlex.quote(path)


def _build_verify_script(base: str, relpaths: list, check_total_count: bool,
                          sizes: dict = None) -> str:
    """Shell script (run via `ssh ... bash -s`, script text piped over
    stdin) that checks, for every path in `relpaths` relative to `base`:
    the file exists, is non-empty, matches the local original's byte size
    (when `sizes` gives one — cheap, and catches a subtler failure than
    truncation-at-the-end: an interleaved/partial transfer landing a file
    that's non-empty but the wrong size, even if it happens to still end in
    </html>), and — if it's HTML — ends with </html>. When
    check_total_count is True (staging, which holds nothing but this run's
    files) it also checks the total file count under `base` matches
    len(relpaths) exactly, to catch a tar extraction that silently dropped
    or added files. Prints one line per problem found and exits non-zero if
    any check failed; prints VERIFY_OK and exits 0 otherwise.

    Uses plain indexed bash arrays (not `declare -A`) so it still runs on
    the old bash (3.2, no associative-array support) that ships as
    /bin/bash on some hosts."""
    relpaths_arr = " ".join(shlex.quote(p) for p in relpaths)
    sizes = sizes or {}
    sizes_arr = " ".join(str(sizes.get(p, -1)) for p in relpaths)
    count_check = ""
    if check_total_count:
        count_check = f'''
actual_count=$(find . -type f | wc -l | tr -d " ")
if [ "$actual_count" != "{len(relpaths)}" ]; then
  echo "COUNT_MISMATCH expected={len(relpaths)} actual=$actual_count"
  status=1
fi
'''
    # Assign one shell-safe word before use; a supported leading ~/ still expands.
    return f"""set -u
base={_remote_path_expr(base)}
cd -- "$base" || {{ printf '%s\\n' "MISSING_DIR:$base"; exit 1; }}
status=0
{count_check}
relpaths=( {relpaths_arr} )
expected_sizes=( {sizes_arr} )
i=0
while [ "$i" -lt "${{#relpaths[@]}}" ]; do
  rel="${{relpaths[$i]}}"
  expected_bytes="${{expected_sizes[$i]}}"
  i=$((i + 1))
  if [ ! -f "$rel" ]; then
    echo "MISSING:$rel"; status=1; continue
  fi
  if [ ! -s "$rel" ]; then
    echo "EMPTY:$rel"; status=1; continue
  fi
  if [ "$expected_bytes" != "-1" ]; then
    actual_bytes=$(wc -c < "$rel" | tr -d " ")
    if [ "$actual_bytes" != "$expected_bytes" ]; then
      echo "SIZE_MISMATCH:$rel expected=$expected_bytes actual=$actual_bytes"; status=1; continue
    fi
  fi
  case "$rel" in
    *.html)
      tail_bytes=$(tail -c 20 "$rel" 2>/dev/null | tr -d "[:space:]")
      case "$tail_bytes" in
        *"</html>"*) ;;
        *) echo "TRUNCATED:$rel"; status=1 ;;
      esac
      ;;
  esac
done
if [ "$status" -eq 0 ]; then echo VERIFY_OK; fi
exit "$status"
"""


def _build_promote_script(staging: str, remote_base: str, log_path: str, exit_path: str) -> str:
    """Shell script that moves every file out of `staging` into `remote_base`
    (creating subdirectories as needed) and cleans up the now-empty staging
    tree — a purely local, server-side operation with no network transfer,
    so it's fast even for hundreds of files. Deliberately per-file `mv`
    rather than a directory swap: a race directory holds both index.html
    AND prep-kit/ (uploaded by separate runs), so replacing the whole
    directory would delete sibling content this run never touched.

    Built to run DETACHED (see _upload_and_launch_promotion) so it survives
    this ssh connection dropping mid-move: the actual move runs inside its
    own subshell with `set -e` — a failed mv aborts that subshell
    immediately, leaving whatever hasn't moved yet safely in staging (not
    lost) and remote_base holding only the files that already finished
    moving — with its combined output captured to `log_path` and its exit
    status always written to `exit_path` afterward, success or failure.
    `log_path`/`exit_path` deliberately live in DEPLOY_STAGING_ROOT, a
    SIBLING of `staging`, not inside it, so they survive even a fully
    successful run that removes `staging` itself. The script's own on-disk
    copy and its launch-lock directory are deleted FIRST, before the `find
    . -type f` move loop ever runs — sol-caught bug: doing this cleanup
    AFTER the loop meant `find` had already swept up `.promote.sh` itself
    (a plain file sitting in `staging`) as one of "this run's files" and
    moved it into remote_base, leaving a stray script file live on every
    single successful deploy.

    Paths are assigned as shell-safe words with leading ~/ expansion kept,
    then referenced as quoted variables. No path suffix is evaluated as code.
    """
    return f"""set -uo pipefail
remote_base={_remote_path_expr(remote_base)}
staging={_remote_path_expr(staging)}
log_path={_remote_path_expr(log_path)}
exit_path={_remote_path_expr(exit_path)}
script_path="$staging/.promote.sh"
(
  set -euo pipefail
  mkdir -p "$remote_base"
  cd -- "$staging"
  rm -f "$script_path"
  rmdir "$staging/.promote-lock" 2>/dev/null || true
  find . -type f -print0 | while IFS= read -r -d '' f; do
    rel="${{f#./}}"
    destdir="$remote_base/$(dirname "$rel")"
    mkdir -p "$destdir"
    mv -f "$rel" "$remote_base/$rel"
  done
  cd ..
  find "$staging" -depth -type d -empty -delete
  rmdir "$staging" 2>/dev/null || true
) > "$log_path" 2>&1
rc=$?
echo "$rc" > "$exit_path"
"""


def _upload_and_launch_promotion(host: str, user: str, port: str, staging: str,
                                  script_text: str) -> tuple:
    """Upload the promote script into `staging` and launch it fully
    detached — stdin/stdout/stderr redirected away from the ssh channel via
    `nohup`, so it keeps running to completion on the server even if THIS
    ssh connection drops mid-move. Returns (True, "", False) once the
    launch is confirmed; (False, message, ambiguous) if the upload or
    launch itself failed.

    `ambiguous` distinguishes two very different failure shapes for the
    caller's lock-release decision: the UPLOAD failing (ambiguous=False)
    definitely means nothing was launched — safe to release the deploy
    lock. The LAUNCH step failing/timing out (ambiguous=True) does NOT mean
    that: the launch command is fire-and-forget (`... &); echo LAUNCHED` —
    once the local ssh call sends it, the remote shell can go on to
    actually start the background job regardless of what happens to this
    connection's response afterward, so a lost confirmation here does not
    prove the move never started. The caller must NOT release the deploy
    lock on an ambiguous failure.

    The launch command is itself idempotent (guarded by an atomic `mkdir`
    lock inside `staging`), so it's safe to route through _run_with_retry
    even though "launch a background job" sounds like a one-shot action —
    a retry after a lost confirmation just finds the lock already claimed
    and skips relaunching, instead of starting a second promote process
    that could race the first one's file moves."""
    script_path = f"{staging}/.promote.sh"
    try:
        upload = _run_with_retry(
            _ssh_argv(host, user, port, f"cat > {script_path}"),
            input_text=script_text, timeout=15,
        )
    except subprocess.TimeoutExpired:
        return False, "uploading the move script timed out", False
    if upload.returncode != 0:
        return False, f"could not upload the move script: {upload.stderr.strip()}", False

    launch_cmd = (
        f"(mkdir {staging}/.promote-lock 2>/dev/null && "
        f"nohup bash {script_path} < /dev/null > /dev/null 2>&1 &); echo LAUNCHED"
    )
    try:
        launch = _run_with_retry(_ssh_argv(host, user, port, launch_cmd), timeout=15)
    except subprocess.TimeoutExpired:
        return False, "launching the move script timed out", True
    if launch.returncode != 0 or "LAUNCHED" not in launch.stdout:
        return False, f"could not launch the move script: {launch.stderr.strip()}", True
    return True, "", False


def _poll_for_promotion(host: str, user: str, port: str, exit_path: str, *,
                         timeout: float, interval: float = 3.0) -> tuple:
    """Poll for the detached promote script's completion marker. Tolerates
    any single poll attempt failing or timing out — the script we're
    waiting on doesn't depend on this (or any particular) ssh connection
    staying up, so a dropped connection here just means we check again next
    interval instead of giving up. Returns (finished, exit_code) —
    finished=False if `timeout` elapses with the marker never seen (the
    script may still be running server-side; it is NOT killed)."""
    check_cmd = f'if [ -f {exit_path} ]; then cat {exit_path}; else echo __PENDING__; fi'
    deadline = time.time() + timeout
    while True:
        try:
            result = subprocess.run(
                _ssh_argv(host, user, port, check_cmd),
                capture_output=True, text=True, timeout=15,
            )
            out = result.stdout.strip()
            if result.returncode == 0 and out and out != "__PENDING__":
                try:
                    return True, int(out.splitlines()[0].strip())
                except ValueError:
                    pass  # transient/garbled read (e.g. mid-write); poll again
        except subprocess.TimeoutExpired:
            pass
        if time.time() >= deadline:
            return False, None
        time.sleep(interval)


def _fetch_remote_text(host: str, user: str, port: str, path: str) -> str:
    """Best-effort read of a small remote text file (e.g. the promote log,
    for a failure report). Returns "" on any failure — this is diagnostic
    only, never part of the pass/fail decision."""
    try:
        result = subprocess.run(
            _ssh_argv(host, user, port, f"cat {path} 2>/dev/null"),
            capture_output=True, text=True, timeout=15,
        )
        return result.stdout
    except Exception:  # noqa: BLE001
        return ""


def _cleanup_remote_files(host: str, user: str, port: str, paths: list) -> None:
    """Best-effort cleanup of small marker/log files left in
    DEPLOY_STAGING_ROOT after a successful promotion. Never raises."""
    if not paths:
        return
    try:
        subprocess.run(
            _ssh_argv(host, user, port, "rm -f " + " ".join(paths)),
            capture_output=True, text=True, timeout=15,
        )
    except Exception:  # noqa: BLE001
        pass


def _atomic_tar_deploy(*, host: str, user: str, port: str, local_root: Path,
                        remote_base: str, kind: str, chmod_remote_base: bool = False,
                        dry_run: bool = False, force_unlock: bool = False,
                        verbose_label: str = "files") -> bool:
    """Ship everything under `local_root` to `remote_base` on the server
    atomically. `local_root` must contain exactly the files this run should
    upload (callers build a fresh tempdir with just that content).

    Steps: (0) claim a remote lock so no other bulk sync runs concurrently
    against the same staging root; (1) tar+ssh into a fresh timestamped
    staging directory — never remote_base directly; (2) verify every file
    landed there intact (existence, non-empty, exact byte-size match against
    the local original, and — for HTML — an intact `</html>` ending); (3) if
    verification fails, stop — remote_base is never touched, staging is left
    for inspection; (4) otherwise launch the move DETACHED on the server and
    poll for its completion marker, so a dropped ssh connection here can't
    leave a half-promoted set — the move keeps running to completion
    server-side regardless of what happens to our connection, and per-file
    `mv` within one filesystem is atomic per file; (5) re-verify the live
    files; (6) release the lock on any exit path where we're SURE what
    happened — but leave it held (never released) if the launch or the poll
    ended ambiguously (we genuinely don't know whether the detached move
    started/finished), so no other bulk sync can start against a possibly
    still-running move.
    """
    relpaths = sorted(
        str(p.relative_to(local_root)) for p in local_root.rglob("*") if p.is_file()
    )
    if not relpaths:
        print(f"✗ Nothing to upload for {kind} (staging tree was empty)")
        return False

    staging = f"{DEPLOY_STAGING_ROOT}/{kind}-{int(time.time())}-{os.getpid()}"

    if dry_run:
        print(f"  [dry-run] Would stage {len(relpaths)} {verbose_label} to {staging}, "
              f"verify, then move into {remote_base} — nothing was touched on the server.")
        for rel in relpaths[:10]:
            print(f"    {rel}")
        if len(relpaths) > 10:
            print(f"    ... and {len(relpaths) - 10} more")
        return True

    sizes = {rel: (local_root / rel).stat().st_size for rel in relpaths}
    lock_acquired = False
    # Set False only when we genuinely don't know whether the detached
    # promote script started/finished (an ambiguous launch failure, or a
    # poll that never saw a completion marker) — releasing the lock then
    # would let another bulk sync start while this one's move might still
    # be running server-side, exactly the race the lock exists to prevent.
    # Every other failure path here is one we're SURE didn't touch (or is
    # fully done touching) remote_base, so it's safe to release normally.
    safe_to_release_lock = True

    try:
        # 0. Claim the remote deploy lock — no other bulk sync may run
        #    while this one holds it (they'd otherwise share the same
        #    staging root and could race each other's promote scripts).
        locked, lock_message = _acquire_deploy_lock(host, user, port, force=force_unlock)
        if not locked:
            print(f"✗ {lock_message}")
            return False
        lock_acquired = True

        # 1. Fresh staging directory.
        try:
            mkdir_result = _run_with_retry(
                _ssh_argv(host, user, port, f"mkdir -p {staging}"), timeout=15,
            )
        except subprocess.TimeoutExpired:
            print(f"✗ Could not create staging directory {staging} (timed out) — "
                  f"nothing live was touched.")
            return False
        if mkdir_result.returncode != 0:
            print(f"✗ Could not create staging directory {staging}: "
                  f"{mkdir_result.stderr.strip()} — nothing live was touched.")
            return False

        # 2. Bulk transfer: tar+ssh into staging (never remote_base). Sized
        #    timeout — small runs keep the old 300s floor, big ones scale up.
        #    Not retried: a partial tar into a byte-identical fresh staging
        #    dir would just fail the verification step next anyway, and
        #    retrying a large transfer wastes the time budget on a run that
        #    already reported a clear, actionable failure.
        transfer_timeout = max(300, 2 * len(relpaths))
        items = [p.name for p in sorted(local_root.iterdir())]
        tar_cmd = ["tar", "-cf", "-", "-C", str(local_root)] + items
        ssh_cmd = _ssh_argv(host, user, port, f"tar -xf - -C {staging}")
        tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
        ssh_proc = subprocess.Popen(ssh_cmd, stdin=tar_proc.stdout,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        tar_proc.stdout.close()
        try:
            _, stderr = ssh_proc.communicate(timeout=transfer_timeout)
        except subprocess.TimeoutExpired:
            print(f"✗ Upload to staging timed out ({transfer_timeout}s) — nothing live "
                  f"was touched. Staging left at {staging} for inspection.")
            tar_proc.kill()
            ssh_proc.kill()
            return False
        if ssh_proc.returncode != 0:
            print(f"✗ tar+ssh into staging failed: {stderr.decode().strip()} — nothing "
                  f"live was touched. Staging left at {staging} for inspection.")
            return False

        # 3. Verify every file landed intact in staging.
        verify_timeout = max(60, len(relpaths) // 5)
        try:
            result = _run_with_retry(
                _ssh_argv(host, user, port, "bash -s"),
                input_text=_build_verify_script(staging, relpaths, check_total_count=True,
                                                 sizes=sizes),
                timeout=verify_timeout,
            )
        except subprocess.TimeoutExpired:
            print(f"✗ Staging verification timed out — nothing live was touched. "
                  f"Staging left at {staging} for inspection.")
            return False
        if result.returncode != 0:
            print(f"✗ Staging verification FAILED — nothing live was touched. Staging "
                  f"left at {staging} for inspection. Problems:")
            for line in result.stdout.strip().splitlines():
                print(f"    {line}")
            if result.stderr.strip():
                print(f"    stderr: {result.stderr.strip()}")
            return False

        # 4. Promote: launch the move DETACHED so it survives a dropped ssh
        #    connection, then poll for its completion marker instead of
        #    blocking on one long-lived ssh call.
        promote_ts = f"{kind}-{int(time.time())}-{os.getpid()}"
        log_path = f"{DEPLOY_STAGING_ROOT}/.promote-{promote_ts}.log"
        exit_path = f"{DEPLOY_STAGING_ROOT}/.promote-{promote_ts}.exit"
        promote_script = _build_promote_script(staging, remote_base, log_path, exit_path)

        launched, launch_error, launch_ambiguous = _upload_and_launch_promotion(
            host, user, port, staging, promote_script,
        )
        if not launched:
            if launch_ambiguous:
                # The launch command is fire-and-forget ("... &); echo
                # LAUNCHED") — losing the confirmation does NOT mean the
                # remote shell never started the background job. Holding
                # the lock here (rather than releasing it in `finally`) is
                # deliberate: releasing it would let another bulk sync
                # start while this one's move might actually be running.
                safe_to_release_lock = False
                print(f"✗ Could not confirm the move was launched: {launch_error} — it may "
                      f"have started anyway (this ssh call is fire-and-forget). The deploy "
                      f"lock is being left HELD rather than released, so no other bulk sync "
                      f"can start until a human confirms what happened at {staging} "
                      f"(check {log_path} / {exit_path} on the server) and either re-runs "
                      f"this sync or, once the lock is >30 min old, uses --force-unlock.")
            else:
                print(f"✗ Could not start the move into place: {launch_error} — staging left "
                      f"at {staging} for inspection; nothing live was touched.")
            return False

        move_timeout = max(60, len(relpaths))
        finished, exit_code = _poll_for_promotion(
            host, user, port, exit_path, timeout=move_timeout,
        )
        if not finished:
            # Same reasoning as the ambiguous-launch case above: the
            # detached script may still be running (or may have already
            # finished) — we simply don't know, so the lock stays held
            # rather than being released underneath a possibly-still-live
            # move.
            safe_to_release_lock = False
            print(f"✗ Move into place did not report completion within {move_timeout}s. "
                  f"It runs detached, so a dropped connection here does not stop it — it "
                  f"may still finish on its own. Staging left at {staging}; check "
                  f"{log_path} / {exit_path} on the server. The deploy lock is being left "
                  f"HELD (not released) until a human confirms what happened and either "
                  f"re-runs this sync or, once the lock is >30 min old, uses --force-unlock.")
            return False
        if exit_code != 0:
            log_text = _fetch_remote_text(host, user, port, log_path)
            print(f"✗ Move into place FAILED (exit {exit_code}) — staging left at {staging} "
                  f"for inspection; {remote_base} may hold a partial update from files that "
                  f"moved before the failure. Re-running this sync is safe. Log:")
            for line in (log_text or "(no log output captured)").strip().splitlines():
                print(f"    {line}")
            return False
        _cleanup_remote_files(host, user, port, [log_path, exit_path])

        if chmod_remote_base:
            try:
                chmod_result = _run_with_retry(
                    _ssh_argv(host, user, port, f"chmod 755 {remote_base}"), timeout=15,
                )
                if chmod_result.returncode != 0:
                    print(f"⚠️  Warning: could not fix permissions on {remote_base} "
                          f"({chmod_result.stderr.strip()}) — verify manually")
            except subprocess.TimeoutExpired:
                print(f"⚠️  Warning: could not fix permissions on {remote_base} (timed out) "
                      f"— verify manually")

        # 5. Post-deploy verification against the now-live files.
        try:
            result = _run_with_retry(
                _ssh_argv(host, user, port, "bash -s"),
                input_text=_build_verify_script(remote_base, relpaths, check_total_count=False,
                                                 sizes=sizes),
                timeout=verify_timeout,
            )
        except subprocess.TimeoutExpired:
            print("⚠️  Post-deploy verification timed out — files were moved into place "
                  "but could not be confirmed intact. Check manually.")
            return False
        if result.returncode != 0:
            print("✗ Post-deploy verification FAILED — live files may be incomplete:")
            for line in result.stdout.strip().splitlines():
                print(f"    {line}")
            return False

        print(f"✓ Verified {len(relpaths)} {verbose_label} live and intact at {remote_base}")
        return True
    finally:
        if lock_acquired and safe_to_release_lock:
            _release_deploy_lock(host, user, port)


def sync_pages(pages_dir: str, dry_run: bool = False, force_unlock: bool = False):
    """Upload race pages to /race/ on SiteGround, atomically (see
    _atomic_tar_deploy): staged and verified on the server before anything
    live changes.

    Converts flat {slug}.html files to {slug}/index.html directory structure.
    Also uploads shared assets/ directory. Ensures /race/ directory has 755
    permissions so Apache/Googlebot can access the pages.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    pages_path = Path(pages_dir)
    if not pages_path.exists():
        print(f"✗ Pages directory not found: {pages_path}")
        return None

    html_files = sorted(f for f in pages_path.glob("*.html")
                        if f.stem not in ROOT_CANONICAL_SLUGS)
    # Also check for pre-built subdirectories (vs pages, state hubs, etc.)
    # tire/ holds the /tire/ review pages (--sync-tire-pages), not race pages;
    # without the skip a build that includes them would also ship /race/tire/.
    SKIP_DIRS = {"assets", "og", "prep-kit", "blog", "race", "athletes", "tire"}
    subdirs_with_pages = [
        d for d in sorted(pages_path.iterdir())
        if d.is_dir() and d.name not in SKIP_DIRS
        and ((d / "index.html").exists() or any(d.rglob("index.html")))
    ]
    if not html_files and not subdirs_with_pages:
        print(f"✗ No .html files or page subdirectories found in {pages_path}")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/race"

    # Build the staging tree locally: {slug}/index.html per page, plus any
    # pre-built subdirectories and shared assets/.
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        page_count = 0
        for html_file in html_files:
            slug = html_file.stem
            slug_dir = tmpdir / slug
            slug_dir.mkdir()
            shutil.copy2(html_file, slug_dir / "index.html")
            page_count += 1

        # Also include pre-built subdirectories (e.g., tier-1/, vs pages, state hubs, calendar)
        for subdir in sorted(pages_path.iterdir()):
            if subdir.is_dir() and subdir.name not in SKIP_DIRS:
                # Check for index.html directly or in nested subdirs (e.g., calendar/2026/)
                has_index = (subdir / "index.html").exists()
                has_nested = any(subdir.rglob("index.html")) if not has_index else False
                if has_index or has_nested:
                    dst = tmpdir / subdir.name
                    shutil.copytree(subdir, dst, dirs_exist_ok=True)
                    page_count += 1

        # Also include assets/ if present
        assets_src = pages_path / "assets"
        if assets_src.exists():
            shutil.copytree(assets_src, tmpdir / "assets", dirs_exist_ok=True)
            print(f"  Including shared assets/")

        print(f"  Staging {page_count} race pages for atomic upload...")

        ok = _atomic_tar_deploy(
            host=host, user=user, port=port,
            local_root=tmpdir, remote_base=remote_base,
            kind="pages", chmod_remote_base=True,
            dry_run=dry_run, force_unlock=force_unlock, verbose_label="race pages",
        )

    if not ok:
        return None
    if dry_run:
        return True

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded {page_count} race pages to {wp_url}/race/")
    return f"{wp_url}/race/"


_ROAD_MIGRATION_MAP = load_approved_road_migration_map(ROAD_MIGRATION_MAP_PATH)
ROAD_MIGRATION_REDIRECT_RULES = generate_road_migration_redirect_rules(
    _ROAD_MIGRATION_MAP,
    ROAD_MIGRATION_RACE_DATA_DIR,
)
ROAD_MIGRATION_REDIRECT_SECTION = generate_road_migration_redirect_section(
    _ROAD_MIGRATION_MAP,
    ROAD_MIGRATION_RACE_DATA_DIR,
)


def season_calendar_redirect_rule() -> str:
    """/race/calendar/ → /race/calendar/{season}/ for the season riders plan.

    The evergreen URL is a redirect, not a copy of the season page, so there
    is one calendar page per season and no canonical to juggle. 302 because
    the target moves every September (wordpress/season.py); a cached 301 would
    pin browsers to last season.
    """
    wordpress_dir = str(Path(__file__).resolve().parent.parent / "wordpress")
    if wordpress_dir not in sys.path:
        sys.path.insert(0, wordpress_dir)
    from season import season_year

    return (f"RewriteRule ^race/calendar/?$ /race/calendar/{season_year()}/ "
            "[R=302,L]")


SEASON_CALENDAR_REDIRECT_RULE = season_calendar_redirect_rule()

# First season wordpress/generate_power_rankings.py built a page for.
FIRST_POWER_RANKINGS_YEAR = 2026


def season_power_rankings_redirect_rules() -> str:
    """Past seasons' /race/power-rankings-{year}/ → this season's page (301:
    a past season's page never comes back). Bare /race/power-rankings/ → this
    season (302, same reason as the calendar: the target moves every season).
    """
    wordpress_dir = str(Path(__file__).resolve().parent.parent / "wordpress")
    if wordpress_dir not in sys.path:
        sys.path.insert(0, wordpress_dir)
    from season import season_year

    season = season_year()
    target = f"/race/power-rankings-{season}/"
    rules = [f"RewriteRule ^race/power-rankings/?$ {target} [R=302,L]"]
    rules += [f"RewriteRule ^race/power-rankings-{year}/?$ {target} [R=301,L]"
              for year in range(FIRST_POWER_RANKINGS_YEAR, season)]
    return "\n".join(rules)


SEASON_POWER_RANKINGS_REDIRECT_RULES = season_power_rankings_redirect_rules()


# MTB and bikepacking races lost their gravel tire picks in the Nov 2026 tire
# audit (2.2" MTB tires and paved routes are outside the gravel tire
# database). Their old /race/{slug}/tires/ pages stay on disk because the tire
# guide sync only adds, and the generic /tires/ fallback below only fires when
# the file is missing, so these need an explicit rule.
# tests/test_tire_picks_integrity.py keeps this list in step with race-data.
TIRE_GUIDES_WITHDRAWN = (
    "atlas-mountain-race", "badlands", "berryman-epic", "boulder-roubaix",
    "chequamegon-mtb", "colorado-trail-race", "fools-gold-gravel-grinder",
    "fuego-mtb", "leadville-100", "little-sugar-mtb", "ouachita-challenge",
    "torino-nice-rally", "tour-de-nebraska", "tour-divide",
    "trans-am-bike-race", "transcontinental-race", "vapor-trail-125",
)
TIRE_GUIDES_WITHDRAWN_RULE = (
    "RewriteRule ^race/(" + "|".join(TIRE_GUIDES_WITHDRAWN)
    + ")/tires/?$ /race/$1/ [R=301,L]"
)


# REDIRECT_BLOCK = hand-written rules + the generated retired-race section
# (scripts/retired_races.py) + the self-healing fallbacks, which must stay last.
_REDIRECT_RULES_HAND_WRITTEN = """\
# BEGIN Gravel God Redirects
<IfModule mod_rewrite.c>
RewriteEngine On

# /llms.txt → repo-generated file, not AIOSEO's. All in One SEO v4.9 writes
# its own physical llms.txt to this same webroot path on its own schedule
# (confirmed 2026-07-18: served content was literally "Generated by All in
# One SEO v4.9.10..." with a same-day last-modified, clobbering our upload —
# it's a last-write-wins race on one physical filename, not a WP rewrite
# intercepting a real file). Confirmed .htaccess RewriteRules here fire
# ahead of physical-file resolution regardless (race/sagan-fondo/ still
# 301s via the rule below despite its index.html existing on disk), so this
# internal rewrite reliably wins the race by always serving a filename
# AIOSEO doesn't know about. See scripts/push_wordpress.py::sync_llms_txt()
# for the upload side (uploads web/llms.txt content to llms-repo.txt too).
RewriteRule ^llms\\.txt$ /llms-repo.txt [L]
# Same race for llms-full.txt: after a successful upload the public URL still
# 404'd (2026-11-15), so serve the copy under a name AIOSEO doesn't manage.
RewriteRule ^llms-full\\.txt$ /llms-full-repo.txt [L]

# /plan/manage -> the custom plan manage page, which the training-plan pipeline
# serves on Railway (wattgod/athlete-custom-training-plan-pipeline). The page
# reads its #t= token from the URL fragment, which browsers carry across a
# redirect, and posts to relative /api/race-plan/* paths, so it can't be copied
# here. 302, not 301: the Railway address may change and a 301 is cached.
# Stripe checkout terms and plan emails link riders here.
RewriteRule ^plan/manage/?$ https://athlete-custom-training-plan-pipeline-production.up.railway.app/plan/manage [R=302,L]
""" + ROAD_MIGRATION_REDIRECT_SECTION + """

# Roundups orphaned by the road→RL migration (2026-07-24): their races moved
# to Roadie Labs, dropping both below the MIN_RACES_FOR_ROUNDUP=3 floor, so
# the generator no longer produces them. Pages removed from server 2026-07-25.
RewriteRule ^blog/roundup-december-2026/?$ /blog/ [R=301,L]
RewriteRule ^blog/roundup-northeast-fall-2026/?$ /blog/ [R=301,L]
# January 2026 roundup drops below the 3-race floor once not-running races
# are excluded from roundups (2026-11-01 data-quality pass).
RewriteRule ^blog/roundup-january-2026/?$ /blog/ [R=301,L]

# Legacy Elementor custom-plan page (old per-week pricing copy, self-canonical,
# not in any repo) → the current product page. Receipts spec §4 (2026-09-28).
RewriteRule ^custom-training-plans/?$ /products/training-plans/ [R=301,L]

# Season Plan retired 2026-10-23 (Matti: one product). The intake page stays
# on disk but every visit, ?t= prefill links included, goes to the custom-plan
# questionnaire. /season-plan/success/ is untouched (exact match only).
RewriteRule ^season-plan/?$ /questionnaire/ [R=301,L]

# Plan billed every 4 weeks (2026-11-13) replaces the one-off plan. The
# checkout server sells it from the one-page questionnaire only (it refuses
# the two-step intake_flow), so /questionnaire/ serves again and the retired
# two-step step 1 sends its visitors there. 302 so it can be reversed; the
# query string (?race=, ?src=, ...) carries over. /training-plans/details/
# stays: buyers of the old two-step checkout still finish there.
RewriteRule ^training-plans/start/?$ /questionnaire/ [R=302,L]

# /page/N/ → / (homepage pagination is meaningless, prevents noindex gap)
RewriteRule ^page/\\d+/?$ / [R=301,L]

# /guide.html → /guide/ (old URL from search engines / bookmarks)
RewriteRule ^guide\\.html$ /guide/ [R=301,L]

# /race/ directory index → search page (prevents 403)
RewriteRule ^race/?$ /gravel-races/ [R=301,L]

# /methodology/ → canonical location under /race/ (bare path 404s otherwise)
RewriteRule ^methodology/?$ /race/methodology/ [R=301,L]

# WP race guide pages → static race pages (duplicate content fix)
RewriteRule ^barry-roubaix-race-guide/?$ /race/barry-roubaix/ [R=301,L]
RewriteRule ^belgian-waffle-ride-race-guide/?$ /race/bwr-california/ [R=301,L]
RewriteRule ^traka-360-race-guide/?$ /race/the-traka/ [R=301,L]
RewriteRule ^unbound-gravel-200-race-guide/?$ /race/unbound-200/ [R=301,L]
RewriteRule ^the-rad-race-guide/?$ /race/the-rad/ [R=301,L]
RewriteRule ^sbt-grvl-race-guide/?$ /race/steamboat-gravel/ [R=301,L]
RewriteRule ^rooted-vermont-race-guide/?$ /race/rooted-vermont/ [R=301,L]
RewriteRule ^ned-gravel-race-guide/?$ /race/ned-gravel/ [R=301,L]
RewriteRule ^mid-south-race-guide/?$ /race/mid-south/ [R=301,L]
RewriteRule ^leadville-trail-100-mtb-race-guide/?$ /race/leadville-100/ [R=301,L]
RewriteRule ^gravel-worlds-race-guide/?$ /race/gravel-worlds/ [R=301,L]
RewriteRule ^gravel-locos-race-guide/?$ /race/gravel-locos/ [R=301,L]
RewriteRule ^dirty-reiver-race-guide/?$ /race/dirty-reiver/ [R=301,L]
RewriteRule ^crusher-tushar-race-guide/?$ /race/crusher-in-the-tushar/ [R=301,L]
RewriteRule ^big-sugar-race-guide/?$ /race/big-sugar/ [R=301,L]
RewriteRule ^big-horn-gravel-race-guide/?$ /race/bighorn-gravel/ [R=301,L]
RewriteRule ^bwr-cedar-city-race-guide/?$ /race/bwr-cedar-city/ [R=301,L]
RewriteRule ^oregon-trail-gravel-race-guide/?$ /race/oregon-trail-gravel/ [R=301,L]
RewriteRule ^rebeccas-private-idaho-race-guide/?$ /race/rebeccas-private-idaho/ [R=301,L]
RewriteRule ^migration-gravel-race-guide/?$ /race/migration-gravel-race/ [R=301,L]
RewriteRule ^the-rift-race-guide/?$ /race/the-rift/ [R=301,L]
RewriteRule ^sea-otter-gravel-race-guide/?$ /race/sea-otter-gravel/ [R=301,L]

# Short WP pages → static race pages (duplicate content fix)
RewriteRule ^barry-roubaix/?$ /race/barry-roubaix/ [R=301,L]
RewriteRule ^belgian-waffle-ride/?$ /race/bwr-california/ [R=301,L]
RewriteRule ^sbt-grvl/?$ /race/steamboat-gravel/ [R=301,L]
RewriteRule ^mid-south/?$ /race/mid-south/ [R=301,L]
RewriteRule ^unbound-200-2/?$ /race/unbound-200/ [R=301,L]
RewriteRule ^unbound-200/?$ /race/unbound-200/ [R=301,L]
RewriteRule ^crusher-in-the-tushar/?$ /race/crusher-in-the-tushar/ [R=301,L]
RewriteRule ^gravel-worlds/?$ /race/gravel-worlds/ [R=301,L]
RewriteRule ^big-sugar/?$ /race/big-sugar/ [R=301,L]

# /midsouth → TrainingPeaks plan (was PrettyLinks, now static redirect)
RewriteRule ^midsouth/?$ https://www.trainingpeaks.com/training-plans/cycling/gran-fondo-century/tp-260379/gravel-god-the-midsouth-base-to-race [R=307,L]

# /about-me/ → /about/ (old WP page trashed, consolidate 1,169 impressions)
RewriteRule ^about-me/?$ /about/ [R=301,L]

# WP media attachment slugs hijacking /race/ paths
RewriteRule ^race/dirty-kanza/?$ /race/unbound-200/ [R=301,L]
RewriteRule ^race/oregon-trail-gravel-grinder/?$ /race/oregon-trail-gravel/ [R=301,L]

# Colombia races are source-blocked after the 2026 season: Bogotá has no
# next-edition date, while Medellín was canceled and postponed without a
# 2027 date or course. Keep stale generated plan/tire pages out of the money
# path until the organizer publishes the missing facts.
RewriteRule ^race/(gravel-bogota|gravel-medellin)/(training-plan|tires)/?$ /race/$1/ [R=302,L]

# /training-plans/ directory → product page (prevents 403)
RewriteRule ^training-plans/?$ /products/training-plans/ [R=301,L]

# Broken URL from GSC → parent page (404 fix)
RewriteRule ^training-plans-faq/gravelgodcoaching@gmail\\.com$ /training-plans-faq/ [R=301,L]

# Tires index lives at /tire/ (breadcrumb parent of /tire/{slug}/ reviews).
RewriteRule ^tires/?$ /tire/ [R=301,L]
RewriteRule ^race/tires/?$ /tire/ [R=301,L]

# Bare calendar → the season riders are planning (computed at deploy time).
""" + SEASON_CALENDAR_REDIRECT_RULE + """

# Power rankings build to /race/power-rankings-{season}/ (computed at deploy time).
""" + SEASON_POWER_RANKINGS_REDIRECT_RULES + """

# Fabricated race pages removed (SITE-SYNC S3, 2026-07) → state/region best-of hubs
RewriteRule ^race/black-forest-gravel/?$ /race/best-gravel-races-germany/ [R=301,L]
RewriteRule ^race/ozark-gravel/?$ /race/best-gravel-races-arkansas/ [R=301,L]
RewriteRule ^race/pirate-cycling-league-gravel/?$ /race/best-gravel-races-california/ [R=301,L]
RewriteRule ^race/grasslands-100/?$ /race/best-gravel-races-texas/ [R=301,L]
RewriteRule ^race/balkan-gravel/?$ /race/calendar/ [R=301,L]
# greek-gravel: /race/best-gravel-races-greece/ no longer generates — removing
# greek-gravel drops Greece to 2 real races, below the state-hub MIN_RACES=3
# floor (wordpress/generate_state_hubs.py) — fall back to calendar instead.
RewriteRule ^race/greek-gravel/?$ /race/calendar/ [R=301,L]
RewriteRule ^race/natchez-trace-gran-fondo/?$ /race/best-gravel-races-tennessee/ [R=301,L]
RewriteRule ^race/walburg-dirty-30/?$ /race/best-gravel-races-texas/ [R=301,L]
RewriteRule ^race/flint-hills-death-ride/?$ /race/best-gravel-races-kansas/ [R=301,L]
RewriteRule ^race/kal-tour-dirty-100/?$ /race/best-gravel-races-michigan/ [R=301,L]
# chiang-mai-gran-fondo: fabricated-as-named (2026-07-23 audit — GFNY never ran
# Chiang Mai; all references were circular self-sourcing). Subpaths covered.
RewriteRule ^race/chiang-mai-gran-fondo/?$ /race/calendar/ [R=301,L]
RewriteRule ^race/chiang-mai-gran-fondo/(.*)$ /race/calendar/ [R=301,L]
# polish-gravel: the prior generic Krakow identity had no supporting organizer
# or event. Redirect the page and any old product subpaths to the verified
# Niepolomice race from the same region.
RewriteRule ^race/polish-gravel/?$ /race/wyscig-niepolomice/ [R=301,L]
RewriteRule ^race/polish-gravel/(.*)$ /race/wyscig-niepolomice/ [R=301,L]
# gfny-bali -> gfny-belitung (event relocated/rebranded 2026; bali.gfny.com
# itself 301s to belitung.gfny.com). Subpaths preserved.
RewriteRule ^race/gfny-bali/?$ https://roadielabs.com/race/gfny-belitung/ [R=301,L]
RewriteRule ^race/gfny-bali/(.*)$ https://roadielabs.com/race/gfny-belitung/$1 [R=301,L]

# Race renames (2026-07, Matti-approved): event rebrands, slug follows.
# VS rules MUST precede the wildcards (the old slug is a prefix of the VS slugs).
RewriteRule ^race/badlands-vs-gravel-fondo-switzerland/?$ https://roadielabs.com/race/gran-fondo-suisse/ [R=301,L]
RewriteRule ^race/gravel-fondo-switzerland-vs-the-traka/?$ https://roadielabs.com/race/gran-fondo-suisse/ [R=301,L]
RewriteRule ^race/gravel-fondo-switzerland-vs-torino-nice-rally/?$ https://roadielabs.com/race/gran-fondo-suisse/ [R=301,L]
RewriteRule ^race/gravel-fondo-switzerland-vs-transcontinental-race/?$ https://roadielabs.com/race/gran-fondo-suisse/ [R=301,L]
RewriteRule ^race/gravel-fondo-switzerland-vs-uci-gravel-worlds/?$ https://roadielabs.com/race/gran-fondo-suisse/ [R=301,L]
RewriteRule ^race/sagan-fondo/?$ /race/truckee-tahoe-gravel/ [R=301,L]
RewriteRule ^race/sagan-fondo/(.*)$ /race/truckee-tahoe-gravel/$1 [R=301,L]
RewriteRule ^race/gravel-fondo-switzerland/?$ https://roadielabs.com/race/gran-fondo-suisse/ [R=301,L]
RewriteRule ^race/gravel-fondo-switzerland/(.*)$ https://roadielabs.com/race/gran-fondo-suisse/$1 [R=301,L]

# Serbia hub retired 2026-07-22: deleting fabricated balkan-gravel dropped
# Serbia below the state-hub MIN_RACES floor.
RewriteRule ^race/best-gravel-races-serbia/?$ /gravel-races/ [R=301,L]
# Thailand hub retired 2026-07-23: chiang-mai-gran-fondo tombstone dropped
# Thailand's parseable races below the hub floor.
RewriteRule ^race/best-gravel-races-thailand/?$ /gravel-races/ [R=301,L]

# Duplicate-race removals (immune-surfaced, commits e18dafba + road-tail):
# old slug 301s to the kept canonical twin, subpaths preserved.
# Live dirs deleted 2026-07-22 (deploy-parity first run).
RewriteRule ^race/big-horn-gravel/?$ /race/bighorn-gravel/ [R=301,L]
RewriteRule ^race/big-horn-gravel/(.*)$ /race/bighorn-gravel/$1 [R=301,L]
# pony-xpress-gravel-160 was a duplicate identity created by reading the
# organizer's 160K flagship distance as 160 miles. Keep the verified 160K race.
RewriteRule ^race/pony-xpress-gravel-160/?$ /race/pony-xpress/ [R=301,L]
RewriteRule ^race/pony-xpress-gravel-160/(.*)$ /race/pony-xpress/$1 [R=301,L]
# Almanzo last ran in Spring Valley in 2018. The city-owned successor is now
# the Spring Valley Wilder 100; preserve old links without keeping two races.
RewriteRule ^race/almanzo-100/?$ /race/spring-valley-100/ [R=301,L]
RewriteRule ^race/almanzo-100/(.*)$ /race/spring-valley-100/$1 [R=301,L]
# Rasputitsa Spring Classic is the historical long name of Rasputitsa, not a
# second Vermont race.
RewriteRule ^race/rasputitsa-spring-classic/?$ /race/rasputitsa/ [R=301,L]
RewriteRule ^race/rasputitsa-spring-classic/(.*)$ /race/rasputitsa/$1 [R=301,L]
# rad-dirt-fest duplicated the same Trinidad event already tracked as the-rad;
# the duplicate profile also carried stale Salida race facts.
RewriteRule ^race/rad-dirt-fest/?$ /race/the-rad/ [R=301,L]
RewriteRule ^race/rad-dirt-fest/(.*)$ /race/the-rad/$1 [R=301,L]
# 3RIDES moved its gravel program from Aachen to a distinct three-day
# Winterberg format in 2026. The old profile mixed both locations.
RewriteRule ^race/3rides-aachen/?$ /race/3rides-gravel-winterberg/ [R=301,L]
RewriteRule ^race/3rides-aachen/(.*)$ /race/3rides-gravel-winterberg/$1 [R=301,L]
# Duplicate identities found by the 2026-11-01 data-quality pass. Evidence and
# scores per pair: data/duplicate-merges.json (tests/test_trust_checks.py keeps
# this list and that file in step). Profiles in race-data-archived/duplicates/.
# Gravel Worlds: "Garmin" is the title sponsor; amateurs ride the same 150 mi day.
RewriteRule ^race/garmin-gravel-worlds/?$ /race/gravel-worlds/ [R=301,L]
RewriteRule ^race/garmin-gravel-worlds\\.md$ /race/gravel-worlds.md [R=301,L]
RewriteRule ^race/garmin-gravel-worlds/(.*)$ /race/gravel-worlds/$1 [R=301,L]
RewriteRule ^race/gravel-worlds-amateur/?$ /race/gravel-worlds/ [R=301,L]
RewriteRule ^race/gravel-worlds-amateur\\.md$ /race/gravel-worlds.md [R=301,L]
RewriteRule ^race/gravel-worlds-amateur/(.*)$ /race/gravel-worlds/$1 [R=301,L]
# The original BWR in Del Mar is bwr-california.
RewriteRule ^race/bwr-san-diego/?$ /race/bwr-california/ [R=301,L]
RewriteRule ^race/bwr-san-diego\\.md$ /race/bwr-california.md [R=301,L]
RewriteRule ^race/bwr-san-diego/(.*)$ /race/bwr-california/$1 [R=301,L]
# BWR Utah is held in Cedar City; bwr-cedar-city is the richer, newer profile.
RewriteRule ^race/bwr-utah/?$ /race/bwr-cedar-city/ [R=301,L]
RewriteRule ^race/bwr-utah\\.md$ /race/bwr-cedar-city.md [R=301,L]
RewriteRule ^race/bwr-utah/(.*)$ /race/bwr-cedar-city/$1 [R=301,L]
# One BWR in North Carolina (Hendersonville, near Asheville).
RewriteRule ^race/bwr-asheville/?$ /race/bwr-north-carolina/ [R=301,L]
RewriteRule ^race/bwr-asheville\\.md$ /race/bwr-north-carolina.md [R=301,L]
RewriteRule ^race/bwr-asheville/(.*)$ /race/bwr-north-carolina/$1 [R=301,L]
# Head-to-head pages that named a retired duplicate (e.g. the self-comparison
# bwr-california-vs-bwr-san-diego) go to the canonical race page.
RewriteRule ^race/garmin-gravel-worlds-vs-[a-z0-9-]+/?$ /race/gravel-worlds/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-garmin-gravel-worlds/?$ /race/gravel-worlds/ [R=301,L]
RewriteRule ^race/gravel-worlds-amateur-vs-[a-z0-9-]+/?$ /race/gravel-worlds/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-gravel-worlds-amateur/?$ /race/gravel-worlds/ [R=301,L]
RewriteRule ^race/bwr-san-diego-vs-[a-z0-9-]+/?$ /race/bwr-california/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-bwr-san-diego/?$ /race/bwr-california/ [R=301,L]
RewriteRule ^race/bwr-utah-vs-[a-z0-9-]+/?$ /race/bwr-cedar-city/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-bwr-utah/?$ /race/bwr-cedar-city/ [R=301,L]
RewriteRule ^race/bwr-asheville-vs-[a-z0-9-]+/?$ /race/bwr-north-carolina/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-bwr-asheville/?$ /race/bwr-north-carolina/ [R=301,L]
# Gravel Earth Series ended after 2026 (The Traka World Series replaced it).
# The /race/gravel-earth/ profile reviewed the series itself; its sub-pages
# (tires, training plan, prep kit), .md and head-to-head pages go to the series
# history page. Profile in race-data-archived/ended-series/.
RewriteRule ^race/gravel-earth/?$ /race/series/gravel-earth-series/ [R=301,L]
RewriteRule ^race/gravel-earth\\.md$ /race/series/gravel-earth-series/ [R=301,L]
RewriteRule ^race/gravel-earth/(.*)$ /race/series/gravel-earth-series/ [R=301,L]
RewriteRule ^race/gravel-earth-vs-[a-z0-9-]+/?$ /race/series/gravel-earth-series/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-gravel-earth/?$ /race/series/gravel-earth-series/ [R=301,L]
# No organizer or official event exists under the name Gravel des Flandres.
# The retired page mixed unsupported facts with the old Flanders Gravel Series.
RewriteRule ^race/gravel-des-flandres/?$ /race/calendar/ [R=301,L]
RewriteRule ^race/gravel-des-flandres/(.*)$ /race/calendar/ [R=301,L]
# 66 South Pyrénées was an alternate name for the same Font-Romeu UCI race
# now tracked from current organizer facts as Pyrénées Catalanes Gravel Tour.
RewriteRule ^race/66-south-pyrenees/?$ /race/pyrenees-catalanes-gravel-tour/ [R=301,L]
RewriteRule ^race/66-south-pyrenees/(.*)$ /race/pyrenees-catalanes-gravel-tour/$1 [R=301,L]
# Race-profile decisions, Matt 2026-11-06 (race-history research). Each
# retired slug: page, .md, sub-pages and head-to-head pages go to the final
# destination in one hop. Tombstones: config/tombstones.json.
# Gravel Suisse was rebranded The Majestics (UCI). VS rules first: the old slug
# is a prefix of its VS slugs.
RewriteRule ^race/gravel-suisse-vs-[a-z0-9-]+/?$ /race/the-majestics-gravel/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-gravel-suisse/?$ /race/the-majestics-gravel/ [R=301,L]
RewriteRule ^race/gravel-suisse/?$ /race/the-majestics-gravel/ [R=301,L]
RewriteRule ^race/gravel-suisse\\.md$ /race/the-majestics-gravel.md [R=301,L]
RewriteRule ^race/gravel-suisse/(.*)$ /race/the-majestics-gravel/$1 [R=301,L]
# Its photos live in /race-photos/gravel-suisse/ on the server (photo uploads
# are a laptop step, not part of Publish Site), so serve them at the new
# path from there. A real file at the new path wins.
RewriteCond %{REQUEST_FILENAME} !-f
RewriteRule ^race-photos/the-majestics-gravel/the-majestics-gravel-([a-z0-9.-]+)$ /race-photos/gravel-suisse/gravel-suisse-$1 [L]
# the-mid-south was a legacy prep kit slug for mid-south (tombstoned #554):
# its sub-pages keep their path, so a lead's prep kit link lands on the kit.
RewriteRule ^race/the-mid-south/(.+)$ /race/mid-south/$1 [R=301,L]
# Border Wars was renamed Homegrown Gravel Adventure for 2025 (data/duplicate-merges.json).
RewriteRule ^race/border-wars-vs-[a-z0-9-]+/?$ /race/homegrown-gravel-adventure/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-border-wars/?$ /race/homegrown-gravel-adventure/ [R=301,L]
RewriteRule ^race/border-wars/?$ /race/homegrown-gravel-adventure/ [R=301,L]
RewriteRule ^race/border-wars\\.md$ /race/homegrown-gravel-adventure.md [R=301,L]
RewriteRule ^race/border-wars/(.*)$ /race/homegrown-gravel-adventure/$1 [R=301,L]
RewriteRule ^blog/border-wars-recap/?$ /race/homegrown-gravel-adventure/ [R=301,L]
# No such event, or not a public race: nearest hub (or the calendar).
RewriteRule ^race/ouray-gravel-grinder-vs-[a-z0-9-]+/?$ /race/best-gravel-races-colorado/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-ouray-gravel-grinder/?$ /race/best-gravel-races-colorado/ [R=301,L]
RewriteRule ^race/ouray-gravel-grinder/?$ /race/best-gravel-races-colorado/ [R=301,L]
RewriteRule ^race/ouray-gravel-grinder\\.md$ /race/best-gravel-races-colorado/ [R=301,L]
RewriteRule ^race/ouray-gravel-grinder/(.*)$ /race/best-gravel-races-colorado/ [R=301,L]
RewriteRule ^race/dirty-french-vs-[a-z0-9-]+/?$ /race/calendar/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-dirty-french/?$ /race/calendar/ [R=301,L]
RewriteRule ^race/dirty-french/?$ /race/calendar/ [R=301,L]
RewriteRule ^race/dirty-french\\.md$ /race/calendar/ [R=301,L]
RewriteRule ^race/dirty-french/(.*)$ /race/calendar/ [R=301,L]
RewriteRule ^race/haute-route-gravel-vs-[a-z0-9-]+/?$ /race/calendar/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-haute-route-gravel/?$ /race/calendar/ [R=301,L]
RewriteRule ^race/haute-route-gravel/?$ /race/calendar/ [R=301,L]
RewriteRule ^race/haute-route-gravel\\.md$ /race/calendar/ [R=301,L]
RewriteRule ^race/haute-route-gravel/(.*)$ /race/calendar/ [R=301,L]
RewriteRule ^race/gran-fondo-ozarks-vs-[a-z0-9-]+/?$ /race/best-gravel-races-arkansas/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-gran-fondo-ozarks/?$ /race/best-gravel-races-arkansas/ [R=301,L]
RewriteRule ^race/gran-fondo-ozarks/?$ /race/best-gravel-races-arkansas/ [R=301,L]
RewriteRule ^race/gran-fondo-ozarks\\.md$ /race/best-gravel-races-arkansas/ [R=301,L]
RewriteRule ^race/gran-fondo-ozarks/(.*)$ /race/best-gravel-races-arkansas/ [R=301,L]
RewriteRule ^race/purgatory-road-race-vs-[a-z0-9-]+/?$ /race/best-gravel-races-texas/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-purgatory-road-race/?$ /race/best-gravel-races-texas/ [R=301,L]
RewriteRule ^race/purgatory-road-race/?$ /race/best-gravel-races-texas/ [R=301,L]
RewriteRule ^race/purgatory-road-race\\.md$ /race/best-gravel-races-texas/ [R=301,L]
RewriteRule ^race/purgatory-road-race/(.*)$ /race/best-gravel-races-texas/ [R=301,L]
RewriteRule ^race/switchgrass-vs-[a-z0-9-]+/?$ /race/best-gravel-races-kansas/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-switchgrass/?$ /race/best-gravel-races-kansas/ [R=301,L]
RewriteRule ^race/switchgrass/?$ /race/best-gravel-races-kansas/ [R=301,L]
RewriteRule ^race/switchgrass\\.md$ /race/best-gravel-races-kansas/ [R=301,L]
RewriteRule ^race/switchgrass/(.*)$ /race/best-gravel-races-kansas/ [R=301,L]
RewriteRule ^race/king-of-the-lake-vs-[a-z0-9-]+/?$ /race/best-gravel-races-germany/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-king-of-the-lake/?$ /race/best-gravel-races-germany/ [R=301,L]
RewriteRule ^race/king-of-the-lake/?$ /race/best-gravel-races-germany/ [R=301,L]
RewriteRule ^race/king-of-the-lake\\.md$ /race/best-gravel-races-germany/ [R=301,L]
RewriteRule ^race/king-of-the-lake/(.*)$ /race/best-gravel-races-germany/ [R=301,L]
RewriteRule ^race/tour-de-romandie-cyclosportive-vs-[a-z0-9-]+/?$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-tour-de-romandie-cyclosportive/?$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/tour-de-romandie-cyclosportive/?$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/tour-de-romandie-cyclosportive\\.md$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/tour-de-romandie-cyclosportive/(.*)$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/tour-of-oman-sportive-vs-[a-z0-9-]+/?$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-tour-of-oman-sportive/?$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/tour-of-oman-sportive/?$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/tour-of-oman-sportive\\.md$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/tour-of-oman-sportive/(.*)$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/jamtlandspilen-vs-[a-z0-9-]+/?$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-jamtlandspilen/?$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/jamtlandspilen/?$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/jamtlandspilen\\.md$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/jamtlandspilen/(.*)$ https://roadielabs.com/road-races/ [R=301,L]
RewriteRule ^race/nicolet-hot-days-vs-[a-z0-9-]+/?$ /race/best-gravel-races-wisconsin/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-nicolet-hot-days/?$ /race/best-gravel-races-wisconsin/ [R=301,L]
RewriteRule ^race/nicolet-hot-days/?$ /race/best-gravel-races-wisconsin/ [R=301,L]
RewriteRule ^race/nicolet-hot-days\\.md$ /race/best-gravel-races-wisconsin/ [R=301,L]
RewriteRule ^race/nicolet-hot-days/(.*)$ /race/best-gravel-races-wisconsin/ [R=301,L]
RewriteRule ^race/carpathian-gravel-vs-[a-z0-9-]+/?$ /race/calendar/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-carpathian-gravel/?$ /race/calendar/ [R=301,L]
RewriteRule ^race/carpathian-gravel/?$ /race/calendar/ [R=301,L]
RewriteRule ^race/carpathian-gravel\\.md$ /race/calendar/ [R=301,L]
RewriteRule ^race/carpathian-gravel/(.*)$ /race/calendar/ [R=301,L]
# Road gran fondos left over from the July migration go to their Roadie Labs pages.
RewriteRule ^race/flandrien-ride-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/flandrien-ride/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-flandrien-ride/?$ https://roadielabs.com/race/flandrien-ride/ [R=301,L]
RewriteRule ^race/flandrien-ride/?$ https://roadielabs.com/race/flandrien-ride/ [R=301,L]
RewriteRule ^race/flandrien-ride\\.md$ https://roadielabs.com/race/flandrien-ride.md [R=301,L]
RewriteRule ^race/flandrien-ride/(.*)$ https://roadielabs.com/race/flandrien-ride/ [R=301,L]
RewriteRule ^race/gfny-philippines-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/gfny-philippines/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-gfny-philippines/?$ https://roadielabs.com/race/gfny-philippines/ [R=301,L]
RewriteRule ^race/gfny-philippines/?$ https://roadielabs.com/race/gfny-philippines/ [R=301,L]
RewriteRule ^race/gfny-philippines\\.md$ https://roadielabs.com/race/gfny-philippines.md [R=301,L]
RewriteRule ^race/gfny-philippines/(.*)$ https://roadielabs.com/race/gfny-philippines/ [R=301,L]
RewriteRule ^race/granfondo-gf-do-porto-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/douro-gran-fondo/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-granfondo-gf-do-porto/?$ https://roadielabs.com/race/douro-gran-fondo/ [R=301,L]
RewriteRule ^race/granfondo-gf-do-porto/?$ https://roadielabs.com/race/douro-gran-fondo/ [R=301,L]
RewriteRule ^race/granfondo-gf-do-porto\\.md$ https://roadielabs.com/race/douro-gran-fondo.md [R=301,L]
RewriteRule ^race/granfondo-gf-do-porto/(.*)$ https://roadielabs.com/race/douro-gran-fondo/ [R=301,L]
RewriteRule ^race/granfondo-alpe-adria-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/granfondo-alpe-adria/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-granfondo-alpe-adria/?$ https://roadielabs.com/race/granfondo-alpe-adria/ [R=301,L]
RewriteRule ^race/granfondo-alpe-adria/?$ https://roadielabs.com/race/granfondo-alpe-adria/ [R=301,L]
RewriteRule ^race/granfondo-alpe-adria\\.md$ https://roadielabs.com/race/granfondo-alpe-adria.md [R=301,L]
RewriteRule ^race/granfondo-alpe-adria/(.*)$ https://roadielabs.com/race/granfondo-alpe-adria/ [R=301,L]
RewriteRule ^race/gran-fondo-coimbra-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/gran-fondo-coimbra/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-gran-fondo-coimbra/?$ https://roadielabs.com/race/gran-fondo-coimbra/ [R=301,L]
RewriteRule ^race/gran-fondo-coimbra/?$ https://roadielabs.com/race/gran-fondo-coimbra/ [R=301,L]
RewriteRule ^race/gran-fondo-coimbra\\.md$ https://roadielabs.com/race/gran-fondo-coimbra.md [R=301,L]
RewriteRule ^race/gran-fondo-coimbra/(.*)$ https://roadielabs.com/race/gran-fondo-coimbra/ [R=301,L]
RewriteRule ^race/granfondo-leiria-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/granfondo-leiria/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-granfondo-leiria/?$ https://roadielabs.com/race/granfondo-leiria/ [R=301,L]
RewriteRule ^race/granfondo-leiria/?$ https://roadielabs.com/race/granfondo-leiria/ [R=301,L]
RewriteRule ^race/granfondo-leiria\\.md$ https://roadielabs.com/race/granfondo-leiria.md [R=301,L]
RewriteRule ^race/granfondo-leiria/(.*)$ https://roadielabs.com/race/granfondo-leiria/ [R=301,L]
RewriteRule ^race/gran-fondo-hainan-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/gran-fondo-hainan/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-gran-fondo-hainan/?$ https://roadielabs.com/race/gran-fondo-hainan/ [R=301,L]
RewriteRule ^race/gran-fondo-hainan/?$ https://roadielabs.com/race/gran-fondo-hainan/ [R=301,L]
RewriteRule ^race/gran-fondo-hainan\\.md$ https://roadielabs.com/race/gran-fondo-hainan.md [R=301,L]
RewriteRule ^race/gran-fondo-hainan/(.*)$ https://roadielabs.com/race/gran-fondo-hainan/ [R=301,L]
RewriteRule ^race/gfny-san-juan-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/gfny-san-juan/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-gfny-san-juan/?$ https://roadielabs.com/race/gfny-san-juan/ [R=301,L]
RewriteRule ^race/gfny-san-juan/?$ https://roadielabs.com/race/gfny-san-juan/ [R=301,L]
RewriteRule ^race/gfny-san-juan\\.md$ https://roadielabs.com/race/gfny-san-juan.md [R=301,L]
RewriteRule ^race/gfny-san-juan/(.*)$ https://roadielabs.com/race/gfny-san-juan/ [R=301,L]
RewriteRule ^race/gran-fondo-argentina-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/gran-fondo-argentina/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-gran-fondo-argentina/?$ https://roadielabs.com/race/gran-fondo-argentina/ [R=301,L]
RewriteRule ^race/gran-fondo-argentina/?$ https://roadielabs.com/race/gran-fondo-argentina/ [R=301,L]
RewriteRule ^race/gran-fondo-argentina\\.md$ https://roadielabs.com/race/gran-fondo-argentina.md [R=301,L]
RewriteRule ^race/gran-fondo-argentina/(.*)$ https://roadielabs.com/race/gran-fondo-argentina/ [R=301,L]
RewriteRule ^race/granfondo-bratislava-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/granfondo-bratislava/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-granfondo-bratislava/?$ https://roadielabs.com/race/granfondo-bratislava/ [R=301,L]
RewriteRule ^race/granfondo-bratislava/?$ https://roadielabs.com/race/granfondo-bratislava/ [R=301,L]
RewriteRule ^race/granfondo-bratislava\\.md$ https://roadielabs.com/race/granfondo-bratislava.md [R=301,L]
RewriteRule ^race/granfondo-bratislava/(.*)$ https://roadielabs.com/race/granfondo-bratislava/ [R=301,L]
RewriteRule ^race/pekan-classics-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/pekan-classics/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-pekan-classics/?$ https://roadielabs.com/race/pekan-classics/ [R=301,L]
RewriteRule ^race/pekan-classics/?$ https://roadielabs.com/race/pekan-classics/ [R=301,L]
RewriteRule ^race/pekan-classics\\.md$ https://roadielabs.com/race/pekan-classics.md [R=301,L]
RewriteRule ^race/pekan-classics/(.*)$ https://roadielabs.com/race/pekan-classics/ [R=301,L]
RewriteRule ^race/uci-gran-fondo-hangzhou-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/gran-fondo-hangzhou/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-uci-gran-fondo-hangzhou/?$ https://roadielabs.com/race/gran-fondo-hangzhou/ [R=301,L]
RewriteRule ^race/uci-gran-fondo-hangzhou/?$ https://roadielabs.com/race/gran-fondo-hangzhou/ [R=301,L]
RewriteRule ^race/uci-gran-fondo-hangzhou\\.md$ https://roadielabs.com/race/gran-fondo-hangzhou.md [R=301,L]
RewriteRule ^race/uci-gran-fondo-hangzhou/(.*)$ https://roadielabs.com/race/gran-fondo-hangzhou/ [R=301,L]
RewriteRule ^race/majka-gran-fondo-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/majka-gran-fondo/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-majka-gran-fondo/?$ https://roadielabs.com/race/majka-gran-fondo/ [R=301,L]
RewriteRule ^race/majka-gran-fondo/?$ https://roadielabs.com/race/majka-gran-fondo/ [R=301,L]
RewriteRule ^race/majka-gran-fondo\\.md$ https://roadielabs.com/race/majka-gran-fondo.md [R=301,L]
RewriteRule ^race/majka-gran-fondo/(.*)$ https://roadielabs.com/race/majka-gran-fondo/ [R=301,L]
RewriteRule ^race/race-around-ireland-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/race-around-ireland/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-race-around-ireland/?$ https://roadielabs.com/race/race-around-ireland/ [R=301,L]
RewriteRule ^race/race-around-ireland/?$ https://roadielabs.com/race/race-around-ireland/ [R=301,L]
RewriteRule ^race/race-around-ireland\\.md$ https://roadielabs.com/race/race-around-ireland.md [R=301,L]
RewriteRule ^race/race-around-ireland/(.*)$ https://roadielabs.com/race/race-around-ireland/ [R=301,L]
RewriteRule ^race/veloturk-gran-fondo-cesme-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/veloturk-gran-fondo-cesme/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-veloturk-gran-fondo-cesme/?$ https://roadielabs.com/race/veloturk-gran-fondo-cesme/ [R=301,L]
RewriteRule ^race/veloturk-gran-fondo-cesme/?$ https://roadielabs.com/race/veloturk-gran-fondo-cesme/ [R=301,L]
RewriteRule ^race/veloturk-gran-fondo-cesme\\.md$ https://roadielabs.com/race/veloturk-gran-fondo-cesme.md [R=301,L]
RewriteRule ^race/veloturk-gran-fondo-cesme/(.*)$ https://roadielabs.com/race/veloturk-gran-fondo-cesme/ [R=301,L]
RewriteRule ^race/balatonfondo-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/balatonfondo/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-balatonfondo/?$ https://roadielabs.com/race/balatonfondo/ [R=301,L]
RewriteRule ^race/balatonfondo/?$ https://roadielabs.com/race/balatonfondo/ [R=301,L]
RewriteRule ^race/balatonfondo\\.md$ https://roadielabs.com/race/balatonfondo.md [R=301,L]
RewriteRule ^race/balatonfondo/(.*)$ https://roadielabs.com/race/balatonfondo/ [R=301,L]
RewriteRule ^race/gran-fondo-curacavi-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/gran-fondo-curacavi/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-gran-fondo-curacavi/?$ https://roadielabs.com/race/gran-fondo-curacavi/ [R=301,L]
RewriteRule ^race/gran-fondo-curacavi/?$ https://roadielabs.com/race/gran-fondo-curacavi/ [R=301,L]
RewriteRule ^race/gran-fondo-curacavi\\.md$ https://roadielabs.com/race/gran-fondo-curacavi.md [R=301,L]
RewriteRule ^race/gran-fondo-curacavi/(.*)$ https://roadielabs.com/race/gran-fondo-curacavi/ [R=301,L]
RewriteRule ^race/yangyang-gran-fondo-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/yangyang-gran-fondo/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-yangyang-gran-fondo/?$ https://roadielabs.com/race/yangyang-gran-fondo/ [R=301,L]
RewriteRule ^race/yangyang-gran-fondo/?$ https://roadielabs.com/race/yangyang-gran-fondo/ [R=301,L]
RewriteRule ^race/yangyang-gran-fondo\\.md$ https://roadielabs.com/race/yangyang-gran-fondo.md [R=301,L]
RewriteRule ^race/yangyang-gran-fondo/(.*)$ https://roadielabs.com/race/yangyang-gran-fondo/ [R=301,L]
# Road races Matt moved to Roadie Labs on 2026-11-09 (the rest of the pending list).
RewriteRule ^race/bluewater-gran-fondo-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/bluewater-gran-fondo/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-bluewater-gran-fondo/?$ https://roadielabs.com/race/bluewater-gran-fondo/ [R=301,L]
RewriteRule ^race/bluewater-gran-fondo/?$ https://roadielabs.com/race/bluewater-gran-fondo/ [R=301,L]
RewriteRule ^race/bluewater-gran-fondo\\.md$ https://roadielabs.com/race/bluewater-gran-fondo.md [R=301,L]
RewriteRule ^race/bluewater-gran-fondo/(.*)$ https://roadielabs.com/race/bluewater-gran-fondo/ [R=301,L]
RewriteRule ^race/dartmoor-legend-ultra-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/dartmoor-legend-ultra/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-dartmoor-legend-ultra/?$ https://roadielabs.com/race/dartmoor-legend-ultra/ [R=301,L]
RewriteRule ^race/dartmoor-legend-ultra/?$ https://roadielabs.com/race/dartmoor-legend-ultra/ [R=301,L]
RewriteRule ^race/dartmoor-legend-ultra\\.md$ https://roadielabs.com/race/dartmoor-legend-ultra.md [R=301,L]
RewriteRule ^race/dartmoor-legend-ultra/(.*)$ https://roadielabs.com/race/dartmoor-legend-ultra/ [R=301,L]
RewriteRule ^race/epic-gran-canaria-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/epic-gran-canaria/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-epic-gran-canaria/?$ https://roadielabs.com/race/epic-gran-canaria/ [R=301,L]
RewriteRule ^race/epic-gran-canaria/?$ https://roadielabs.com/race/epic-gran-canaria/ [R=301,L]
RewriteRule ^race/epic-gran-canaria\\.md$ https://roadielabs.com/race/epic-gran-canaria.md [R=301,L]
RewriteRule ^race/epic-gran-canaria/(.*)$ https://roadielabs.com/race/epic-gran-canaria/ [R=301,L]
RewriteRule ^race/etape-du-dales-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/etape-du-dales/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-etape-du-dales/?$ https://roadielabs.com/race/etape-du-dales/ [R=301,L]
RewriteRule ^race/etape-du-dales/?$ https://roadielabs.com/race/etape-du-dales/ [R=301,L]
RewriteRule ^race/etape-du-dales\\.md$ https://roadielabs.com/race/etape-du-dales.md [R=301,L]
RewriteRule ^race/etape-du-dales/(.*)$ https://roadielabs.com/race/etape-du-dales/ [R=301,L]
RewriteRule ^race/gfny-nyc-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/gfny-nyc/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-gfny-nyc/?$ https://roadielabs.com/race/gfny-nyc/ [R=301,L]
RewriteRule ^race/gfny-nyc/?$ https://roadielabs.com/race/gfny-nyc/ [R=301,L]
RewriteRule ^race/gfny-nyc\\.md$ https://roadielabs.com/race/gfny-nyc.md [R=301,L]
RewriteRule ^race/gfny-nyc/(.*)$ https://roadielabs.com/race/gfny-nyc/ [R=301,L]
RewriteRule ^race/gran-fondo-badlands-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/gran-fondo-badlands/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-gran-fondo-badlands/?$ https://roadielabs.com/race/gran-fondo-badlands/ [R=301,L]
RewriteRule ^race/gran-fondo-badlands/?$ https://roadielabs.com/race/gran-fondo-badlands/ [R=301,L]
RewriteRule ^race/gran-fondo-badlands\\.md$ https://roadielabs.com/race/gran-fondo-badlands.md [R=301,L]
RewriteRule ^race/gran-fondo-badlands/(.*)$ https://roadielabs.com/race/gran-fondo-badlands/ [R=301,L]
RewriteRule ^race/gran-fondo-san-diego-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/gran-fondo-san-diego/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-gran-fondo-san-diego/?$ https://roadielabs.com/race/gran-fondo-san-diego/ [R=301,L]
RewriteRule ^race/gran-fondo-san-diego/?$ https://roadielabs.com/race/gran-fondo-san-diego/ [R=301,L]
RewriteRule ^race/gran-fondo-san-diego\\.md$ https://roadielabs.com/race/gran-fondo-san-diego.md [R=301,L]
RewriteRule ^race/gran-fondo-san-diego/(.*)$ https://roadielabs.com/race/gran-fondo-san-diego/ [R=301,L]
RewriteRule ^race/granfondo-nove-colli-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/nove-colli/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-granfondo-nove-colli/?$ https://roadielabs.com/race/nove-colli/ [R=301,L]
RewriteRule ^race/granfondo-nove-colli/?$ https://roadielabs.com/race/nove-colli/ [R=301,L]
RewriteRule ^race/granfondo-nove-colli\\.md$ https://roadielabs.com/race/nove-colli.md [R=301,L]
RewriteRule ^race/granfondo-nove-colli/(.*)$ https://roadielabs.com/race/nove-colli/ [R=301,L]
RewriteRule ^race/granfondo-yunnan-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/granfondo-yunnan/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-granfondo-yunnan/?$ https://roadielabs.com/race/granfondo-yunnan/ [R=301,L]
RewriteRule ^race/granfondo-yunnan/?$ https://roadielabs.com/race/granfondo-yunnan/ [R=301,L]
RewriteRule ^race/granfondo-yunnan\\.md$ https://roadielabs.com/race/granfondo-yunnan.md [R=301,L]
RewriteRule ^race/granfondo-yunnan/(.*)$ https://roadielabs.com/race/granfondo-yunnan/ [R=301,L]
RewriteRule ^race/haervejslobet-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/haervejslobet/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-haervejslobet/?$ https://roadielabs.com/race/haervejslobet/ [R=301,L]
RewriteRule ^race/haervejslobet/?$ https://roadielabs.com/race/haervejslobet/ [R=301,L]
RewriteRule ^race/haervejslobet\\.md$ https://roadielabs.com/race/haervejslobet.md [R=301,L]
RewriteRule ^race/haervejslobet/(.*)$ https://roadielabs.com/race/haervejslobet/ [R=301,L]
RewriteRule ^race/hong-kong-cyclothon-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/hong-kong-cyclothon/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-hong-kong-cyclothon/?$ https://roadielabs.com/race/hong-kong-cyclothon/ [R=301,L]
RewriteRule ^race/hong-kong-cyclothon/?$ https://roadielabs.com/race/hong-kong-cyclothon/ [R=301,L]
RewriteRule ^race/hong-kong-cyclothon\\.md$ https://roadielabs.com/race/hong-kong-cyclothon.md [R=301,L]
RewriteRule ^race/hong-kong-cyclothon/(.*)$ https://roadielabs.com/race/hong-kong-cyclothon/ [R=301,L]
RewriteRule ^race/la-vaujany-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/la-vaujany/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-la-vaujany/?$ https://roadielabs.com/race/la-vaujany/ [R=301,L]
RewriteRule ^race/la-vaujany/?$ https://roadielabs.com/race/la-vaujany/ [R=301,L]
RewriteRule ^race/la-vaujany\\.md$ https://roadielabs.com/race/la-vaujany.md [R=301,L]
RewriteRule ^race/la-vaujany/(.*)$ https://roadielabs.com/race/la-vaujany/ [R=301,L]
RewriteRule ^race/london-edinburgh-london-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/london-edinburgh-london/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-london-edinburgh-london/?$ https://roadielabs.com/race/london-edinburgh-london/ [R=301,L]
RewriteRule ^race/london-edinburgh-london/?$ https://roadielabs.com/race/london-edinburgh-london/ [R=301,L]
RewriteRule ^race/london-edinburgh-london\\.md$ https://roadielabs.com/race/london-edinburgh-london.md [R=301,L]
RewriteRule ^race/london-edinburgh-london/(.*)$ https://roadielabs.com/race/london-edinburgh-london/ [R=301,L]
RewriteRule ^race/mt-fuji-hill-climb-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/mt-fuji-hill-climb/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-mt-fuji-hill-climb/?$ https://roadielabs.com/race/mt-fuji-hill-climb/ [R=301,L]
RewriteRule ^race/mt-fuji-hill-climb/?$ https://roadielabs.com/race/mt-fuji-hill-climb/ [R=301,L]
RewriteRule ^race/mt-fuji-hill-climb\\.md$ https://roadielabs.com/race/mt-fuji-hill-climb.md [R=301,L]
RewriteRule ^race/mt-fuji-hill-climb/(.*)$ https://roadielabs.com/race/mt-fuji-hill-climb/ [R=301,L]
RewriteRule ^race/race-across-france-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/race-across-france/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-race-across-france/?$ https://roadielabs.com/race/race-across-france/ [R=301,L]
RewriteRule ^race/race-across-france/?$ https://roadielabs.com/race/race-across-france/ [R=301,L]
RewriteRule ^race/race-across-france\\.md$ https://roadielabs.com/race/race-across-france.md [R=301,L]
RewriteRule ^race/race-across-france/(.*)$ https://roadielabs.com/race/race-across-france/ [R=301,L]
RewriteRule ^race/race-across-germany-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/race-across-germany/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-race-across-germany/?$ https://roadielabs.com/race/race-across-germany/ [R=301,L]
RewriteRule ^race/race-across-germany/?$ https://roadielabs.com/race/race-across-germany/ [R=301,L]
RewriteRule ^race/race-across-germany\\.md$ https://roadielabs.com/race/race-across-germany.md [R=301,L]
RewriteRule ^race/race-across-germany/(.*)$ https://roadielabs.com/race/race-across-germany/ [R=301,L]
RewriteRule ^race/race-across-spain-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/race-across-spain/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-race-across-spain/?$ https://roadielabs.com/race/race-across-spain/ [R=301,L]
RewriteRule ^race/race-across-spain/?$ https://roadielabs.com/race/race-across-spain/ [R=301,L]
RewriteRule ^race/race-across-spain\\.md$ https://roadielabs.com/race/race-across-spain.md [R=301,L]
RewriteRule ^race/race-across-spain/(.*)$ https://roadielabs.com/race/race-across-spain/ [R=301,L]
RewriteRule ^race/race-around-austria-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/race-around-austria/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-race-around-austria/?$ https://roadielabs.com/race/race-around-austria/ [R=301,L]
RewriteRule ^race/race-around-austria/?$ https://roadielabs.com/race/race-around-austria/ [R=301,L]
RewriteRule ^race/race-around-austria\\.md$ https://roadielabs.com/race/race-around-austria.md [R=301,L]
RewriteRule ^race/race-around-austria/(.*)$ https://roadielabs.com/race/race-around-austria/ [R=301,L]
RewriteRule ^race/ring-of-clare-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/ring-of-clare/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-ring-of-clare/?$ https://roadielabs.com/race/ring-of-clare/ [R=301,L]
RewriteRule ^race/ring-of-clare/?$ https://roadielabs.com/race/ring-of-clare/ [R=301,L]
RewriteRule ^race/ring-of-clare\\.md$ https://roadielabs.com/race/ring-of-clare.md [R=301,L]
RewriteRule ^race/ring-of-clare/(.*)$ https://roadielabs.com/race/ring-of-clare/ [R=301,L]
RewriteRule ^race/seorak-granfondo-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/seorak-granfondo/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-seorak-granfondo/?$ https://roadielabs.com/race/seorak-granfondo/ [R=301,L]
RewriteRule ^race/seorak-granfondo/?$ https://roadielabs.com/race/seorak-granfondo/ [R=301,L]
RewriteRule ^race/seorak-granfondo\\.md$ https://roadielabs.com/race/seorak-granfondo.md [R=301,L]
RewriteRule ^race/seorak-granfondo/(.*)$ https://roadielabs.com/race/seorak-granfondo/ [R=301,L]
RewriteRule ^race/sierra-nevada-limite-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/sierra-nevada-limite/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-sierra-nevada-limite/?$ https://roadielabs.com/race/sierra-nevada-limite/ [R=301,L]
RewriteRule ^race/sierra-nevada-limite/?$ https://roadielabs.com/race/sierra-nevada-limite/ [R=301,L]
RewriteRule ^race/sierra-nevada-limite\\.md$ https://roadielabs.com/race/sierra-nevada-limite.md [R=301,L]
RewriteRule ^race/sierra-nevada-limite/(.*)$ https://roadielabs.com/race/sierra-nevada-limite/ [R=301,L]
RewriteRule ^race/struggle-dales-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/struggle-dales/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-struggle-dales/?$ https://roadielabs.com/race/struggle-dales/ [R=301,L]
RewriteRule ^race/struggle-dales/?$ https://roadielabs.com/race/struggle-dales/ [R=301,L]
RewriteRule ^race/struggle-dales\\.md$ https://roadielabs.com/race/struggle-dales.md [R=301,L]
RewriteRule ^race/struggle-dales/(.*)$ https://roadielabs.com/race/struggle-dales/ [R=301,L]
RewriteRule ^race/tour-of-the-peak-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/tour-of-the-peak/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-tour-of-the-peak/?$ https://roadielabs.com/race/tour-of-the-peak/ [R=301,L]
RewriteRule ^race/tour-of-the-peak/?$ https://roadielabs.com/race/tour-of-the-peak/ [R=301,L]
RewriteRule ^race/tour-of-the-peak\\.md$ https://roadielabs.com/race/tour-of-the-peak.md [R=301,L]
RewriteRule ^race/tour-of-the-peak/(.*)$ https://roadielabs.com/race/tour-of-the-peak/ [R=301,L]
RewriteRule ^race/tour-of-thekkady-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/tour-of-thekkady/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-tour-of-thekkady/?$ https://roadielabs.com/race/tour-of-thekkady/ [R=301,L]
RewriteRule ^race/tour-of-thekkady/?$ https://roadielabs.com/race/tour-of-thekkady/ [R=301,L]
RewriteRule ^race/tour-of-thekkady\\.md$ https://roadielabs.com/race/tour-of-thekkady.md [R=301,L]
RewriteRule ^race/tour-of-thekkady/(.*)$ https://roadielabs.com/race/tour-of-thekkady/ [R=301,L]
RewriteRule ^race/velothon-berlin-vs-[a-z0-9-]+/?$ https://roadielabs.com/race/velothon-berlin/ [R=301,L]
RewriteRule ^race/[a-z0-9-]+-vs-velothon-berlin/?$ https://roadielabs.com/race/velothon-berlin/ [R=301,L]
RewriteRule ^race/velothon-berlin/?$ https://roadielabs.com/race/velothon-berlin/ [R=301,L]
RewriteRule ^race/velothon-berlin\\.md$ https://roadielabs.com/race/velothon-berlin.md [R=301,L]
RewriteRule ^race/velothon-berlin/(.*)$ https://roadielabs.com/race/velothon-berlin/ [R=301,L]
# Country hubs that fall below the MIN_RACES=3 floor once their road races leave.
RewriteRule ^race/best-gravel-races-argentina/?$ /gravel-races/ [R=301,L]
RewriteRule ^race/best-gravel-races-austria/?$ /gravel-races/ [R=301,L]
RewriteRule ^race/best-gravel-races-china/?$ /gravel-races/ [R=301,L]
RewriteRule ^race/best-gravel-races-portugal/?$ /gravel-races/ [R=301,L]
RewriteRule ^race/best-gravel-races-denmark/?$ /gravel-races/ [R=301,L]
RewriteRule ^race/best-gravel-races-japan/?$ /gravel-races/ [R=301,L]
RewriteRule ^race/best-gravel-races-usa/?$ /gravel-races/ [R=301,L]
RewriteRule ^race/dreilaendergiro/?$ https://roadielabs.com/race/dreilander-giro/ [R=301,L]
RewriteRule ^race/dreilaendergiro/(.*)$ https://roadielabs.com/race/dreilander-giro/$1 [R=301,L]
RewriteRule ^race/gran-fondo-felice-gimondi/?$ https://roadielabs.com/race/granfondo-felice-gimondi/ [R=301,L]
RewriteRule ^race/gran-fondo-felice-gimondi/(.*)$ https://roadielabs.com/race/granfondo-felice-gimondi/$1 [R=301,L]
RewriteRule ^race/gran-fondo-guadeloupe/?$ https://roadielabs.com/race/granfondo-la-guadeloupe/ [R=301,L]
RewriteRule ^race/gran-fondo-guadeloupe/(.*)$ https://roadielabs.com/race/granfondo-la-guadeloupe/$1 [R=301,L]
RewriteRule ^race/gran-fondo-novi-sad/?$ https://roadielabs.com/race/granfondo-novi-sad/ [R=301,L]
RewriteRule ^race/gran-fondo-novi-sad/(.*)$ https://roadielabs.com/race/granfondo-novi-sad/$1 [R=301,L]
RewriteRule ^race/gran-fondo-via-del-sale/?$ https://roadielabs.com/race/granfondo-via-del-sale/ [R=301,L]
RewriteRule ^race/gran-fondo-via-del-sale/(.*)$ https://roadielabs.com/race/granfondo-via-del-sale/$1 [R=301,L]
RewriteRule ^race/gran-fondo-vosges/?$ https://roadielabs.com/race/gran-fondo-vosges/ [R=301,L]
RewriteRule ^race/gran-fondo-vosges/(.*)$ https://roadielabs.com/race/gran-fondo-vosges/$1 [R=301,L]
RewriteRule ^race/granfondo-strade-bianche/?$ https://roadielabs.com/race/strade-bianche-gran-fondo/ [R=301,L]
RewriteRule ^race/granfondo-strade-bianche/(.*)$ https://roadielabs.com/race/strade-bianche-gran-fondo/$1 [R=301,L]
RewriteRule ^race/istria-gran-fondo/?$ https://roadielabs.com/race/istria-granfondo/ [R=301,L]
RewriteRule ^race/istria-gran-fondo/(.*)$ https://roadielabs.com/race/istria-granfondo/$1 [R=301,L]
RewriteRule ^race/oetztaler-radmarathon/?$ https://roadielabs.com/race/otztaler-radmarathon/ [R=301,L]
RewriteRule ^race/oetztaler-radmarathon/(.*)$ https://roadielabs.com/race/otztaler-radmarathon/$1 [R=301,L]
RewriteRule ^race/tour-de-tucson/?$ https://roadielabs.com/race/el-tour-de-tucson/ [R=301,L]
RewriteRule ^race/tour-de-tucson/(.*)$ https://roadielabs.com/race/el-tour-de-tucson/$1 [R=301,L]
RewriteRule ^race/gran-fondo-greece-loutraki/?$ https://roadielabs.com/race/gran-fondo-loutraki/ [R=301,L]
RewriteRule ^race/gran-fondo-greece-loutraki/(.*)$ https://roadielabs.com/race/gran-fondo-loutraki/$1 [R=301,L]
RewriteRule ^race/granfondo-stelvio-santini/?$ https://roadielabs.com/race/la-stelvio-santini/ [R=301,L]
RewriteRule ^race/granfondo-stelvio-santini/(.*)$ https://roadielabs.com/race/la-stelvio-santini/$1 [R=301,L]
RewriteRule ^race/hotternhell-hundred/?$ https://roadielabs.com/race/hottern-hell-hundred/ [R=301,L]
RewriteRule ^race/hotternhell-hundred/(.*)$ https://roadielabs.com/race/hottern-hell-hundred/$1 [R=301,L]
# Greece hub retired (greek-gravel removal dropped Greece below the floor)
RewriteRule ^race/best-gravel-races-greece/?$ /gravel-races/ [R=301,L]

# /race/{utility} duplicate copies removed 2026-07-23 (deploy-parity review:
# sync_pages ships every flat output/*.html under /race/, duplicating pages
# whose canonical is the site root). 301 to the root originals.
RewriteRule ^gravel-tv/?$ /gravel-weekly/ [R=301,L]
RewriteRule ^race/gravel-tv/?$ /gravel-weekly/ [R=301,L]
RewriteRule ^race/(about|articles|coaching|consulting|cookies|course|gravel-weekly|guide|insights|privacy|terms|training-plans)/?$ /$1/ [R=301,L]
RewriteRule ^race/homepage/?$ / [R=301,L]

# Tire guides withdrawn from MTB/bikepacking races (see TIRE_GUIDES_WITHDRAWN).
""" + TIRE_GUIDES_WITHDRAWN_RULE + """
# specialized-pathfinder-pro-47 was a duplicate entry for the 47mm Pathfinder
# Pro, merged into specialized-pathfinder-pro (Nov 2026). Its page and the VS
# pages built from it go to the one tire page.
RewriteRule ^tire/(?:[a-z0-9-]+-vs-)?specialized-pathfinder-pro-47(?:-vs-[a-z0-9-]+)?/?$ /tire/specialized-pathfinder-pro/ [R=301,L]

"""

_REDIRECT_RULES_FALLBACKS = """\
# Dead-reference self-healing (2026-07-22 link audit: 215 stale /tires/ +
# 24 undeployed VS URLs sat in the sitemap 404ing). If the page exists on
# disk these rules never fire; if it doesn't, 301 to the parent race page
# (or the races hub) instead of 404ing. MUST stay after the specific VS
# rename rules above — those pages also don't exist on disk and would be
# misrouted by these generic fallbacks.
RewriteCond %{DOCUMENT_ROOT}/race/$1/tires/index.html !-f
RewriteRule ^race/([^/]+)/tires/?$ /race/$1/ [R=301,L]
RewriteCond %{DOCUMENT_ROOT}/tire/$1-vs-$2/index.html !-f
RewriteCond %{DOCUMENT_ROOT}/tire/$1/index.html -f
RewriteRule ^tire/([a-z0-9-]+?)-vs-([a-z0-9-]+?)/?$ /tire/$1/ [R=301,L]
RewriteCond %{DOCUMENT_ROOT}/race/$1-vs-$2/index.html !-f
RewriteCond %{DOCUMENT_ROOT}/race/$1/index.html -f
RewriteRule ^race/([^/]+?)-vs-([^/]+?)/?$ /race/$1/ [R=301,L]
RewriteCond %{DOCUMENT_ROOT}/race/$1-vs-$2/index.html !-f
RewriteRule ^race/([^/]+?)-vs-([^/]+?)/?$ /gravel-races/ [R=301,L]

# Fabricated-race blog previews pulled 2026-07-22 (stale deploys of pre-S3
# template previews; race pages were already 301'd in SITE-SYNC S3).
RewriteRule ^blog/balkan-gravel/?$ /blog/ [R=301,L]
RewriteRule ^blog/flint-hills-death-ride/?$ /blog/ [R=301,L]
RewriteRule ^blog/grasslands-100/?$ /blog/ [R=301,L]
RewriteRule ^blog/greek-gravel/?$ /blog/ [R=301,L]
RewriteRule ^blog/natchez-trace-gran-fondo/?$ /blog/ [R=301,L]

# 2024 recaps whose winners could not be verified (unverified or ambiguous
# category; every winner field cleared in data/corrections/2026-10-09-winners.json,
# PR #449). Approved by Matt 2026-10-09: recap -> race page, not the blog index.
# Placed above the /blog/ self-healing rule; the recap files stay on the server.
# Recaps re-verified in data/corrections/2026-10-09-recaps.json ("publish") are
# live again and deliberately absent here.
RewriteRule ^blog/camp-michaux-gravel-grinder-recap/?$ /race/camp-michaux-gravel-grinder/ [R=301,L]
RewriteRule ^blog/crusher-in-the-tushar-recap/?$ /race/crusher-in-the-tushar/ [R=301,L]
RewriteRule ^blog/galactic-grinder-recap/?$ /race/galactic-grinder/ [R=301,L]
RewriteRule ^blog/grasshopper-series-recap/?$ /race/grasshopper-series/ [R=301,L]
RewriteRule ^blog/grassroots-gravel-recap/?$ /race/grassroots-gravel/ [R=301,L]
RewriteRule ^blog/gravel-earth-recap/?$ /race/series/gravel-earth-series/ [R=301,L]
RewriteRule ^blog/gravel-revival-recap/?$ /race/gravel-revival/ [R=301,L]
RewriteRule ^blog/gravel-roll-pecan-shaker-recap/?$ /race/gravel-roll-pecan-shaker/ [R=301,L]
RewriteRule ^blog/grinduro-recap/?$ /race/grinduro/ [R=301,L]
RewriteRule ^blog/grinduro-canada-recap/?$ /race/grinduro-canada/ [R=301,L]
RewriteRule ^blog/grinduro-france-recap/?$ /race/grinduro-france/ [R=301,L]
RewriteRule ^blog/jeroboam-recap/?$ /race/jeroboam/ [R=301,L]
RewriteRule ^blog/karukinka-recap/?$ /race/karukinka/ [R=301,L]
RewriteRule ^blog/king-of-the-lake-recap/?$ /race/best-gravel-races-germany/ [R=301,L]
RewriteRule ^blog/marys-mayhem-recap/?$ /race/marys-mayhem/ [R=301,L]
RewriteRule ^blog/pirinexus-360-recap/?$ /race/pirinexus-360/ [R=301,L]
RewriteRule ^blog/rasputitsa-recap/?$ /race/rasputitsa/ [R=301,L]
RewriteRule ^blog/salty-lizard-recap/?$ /race/salty-lizard/ [R=301,L]
RewriteRule ^blog/thunder-bay-thriller-recap/?$ /race/thunder-bay-thriller/ [R=301,L]
RewriteRule ^blog/tor-divide-recap/?$ /race/tor-divide/ [R=301,L]
RewriteRule ^blog/torino-nice-rally-recap/?$ /race/torino-nice-rally/ [R=301,L]
RewriteRule ^blog/wild-gravel-recap/?$ /race/wild-gravel/ [R=301,L]

# Recaps that fail the publish rule in data/corrections/2026-10-09-recaps.json
# ("redirect" list). Retired/archived race pages point straight at their final
# destination so the recap is a single 301, not a chain.
RewriteRule ^blog/colorado-trail-race-recap/?$ /race/colorado-trail-race/ [R=301,L]
RewriteRule ^blog/uci-gravel-worlds-recap/?$ /race/uci-gravel-worlds/ [R=301,L]
RewriteRule ^blog/turnhout-gravel-recap/?$ /race/turnhout-gravel/ [R=301,L]
RewriteRule ^blog/gravel-del-fuego-recap/?$ /race/gravel-del-fuego/ [R=301,L]
RewriteRule ^blog/gravel-des-flandres-recap/?$ /race/calendar/ [R=301,L]
RewriteRule ^blog/rad-dirt-fest-recap/?$ /race/the-rad/ [R=301,L]
RewriteRule ^blog/iron-horse-bicycle-classic-recap/?$ https://roadielabs.com/race/iron-horse-bicycle-classic/ [R=301,L]
RewriteRule ^blog/lotoja-classic-recap/?$ https://roadielabs.com/race/lotoja-classic/ [R=301,L]
RewriteRule ^blog/tour-de-okinawa-recap/?$ https://roadielabs.com/race/tour-de-okinawa/ [R=301,L]

# Road-race previews with no race-data/<slug>.json (events that moved to
# Roadie Labs). They cannot be regenerated on the editorial shell and still
# show the old preview design. Matt 2026-10-09: 301 them away; 2026-10-10:
# send each to its live Roadie Labs race page (all 49 have one; whistler uses
# the canonical rbc-granfondo-whistler slug, the old slug is a meta-refresh
# stub) and 66-south-pyrenees (renamed gravel race) to its GG race page.
# Exact-path rules; the preview files stay on the server, so the
# self-healing rule below (dir-missing only) would never catch them.
RewriteRule ^blog/5-mila-marche-gran-fondo/?$ https://roadielabs.com/race/5-mila-marche-gran-fondo/ [R=301,L]
RewriteRule ^blog/66-south-pyrenees/?$ /race/pyrenees-catalanes-gravel-tour/ [R=301,L]
RewriteRule ^blog/alpenbrevet/?$ https://roadielabs.com/race/alpenbrevet/ [R=301,L]
RewriteRule ^blog/amys-gran-fondo/?$ https://roadielabs.com/race/amys-gran-fondo/ [R=301,L]
RewriteRule ^blog/around-the-bay-in-a-day/?$ https://roadielabs.com/race/around-the-bay-in-a-day/ [R=301,L]
RewriteRule ^blog/atlas-gran-fondo/?$ https://roadielabs.com/race/atlas-gran-fondo/ [R=301,L]
RewriteRule ^blog/bike-ms-nyc/?$ https://roadielabs.com/race/bike-ms-nyc/ [R=301,L]
RewriteRule ^blog/bowral-classic/?$ https://roadielabs.com/race/bowral-classic/ [R=301,L]
RewriteRule ^blog/cycle-oregon/?$ https://roadielabs.com/race/cycle-oregon/ [R=301,L]
RewriteRule ^blog/cycling-shimanami/?$ https://roadielabs.com/race/cycling-shimanami/ [R=301,L]
RewriteRule ^blog/cyclotour-du-leman/?$ https://roadielabs.com/race/cyclotour-du-leman/ [R=301,L]
RewriteRule ^blog/el-tour-de-tucson/?$ https://roadielabs.com/race/el-tour-de-tucson/ [R=301,L]
RewriteRule ^blog/gfny-cozumel/?$ https://roadielabs.com/race/gfny-cozumel/ [R=301,L]
RewriteRule ^blog/gfny-maryland-cambridge/?$ https://roadielabs.com/race/gfny-maryland-cambridge/ [R=301,L]
RewriteRule ^blog/gfny-miami/?$ https://roadielabs.com/race/gfny-miami/ [R=301,L]
RewriteRule ^blog/gfny-pittsburgh/?$ https://roadielabs.com/race/gfny-pittsburgh/ [R=301,L]
RewriteRule ^blog/gfny-uppsala/?$ https://roadielabs.com/race/gfny-uppsala/ [R=301,L]
RewriteRule ^blog/gran-fondo-baskent/?$ https://roadielabs.com/race/gran-fondo-baskent/ [R=301,L]
RewriteRule ^blog/gran-fondo-hincapie/?$ https://roadielabs.com/race/gran-fondo-hincapie/ [R=301,L]
RewriteRule ^blog/gran-fondo-il-lombardia/?$ https://roadielabs.com/race/gran-fondo-il-lombardia/ [R=301,L]
RewriteRule ^blog/gran-fondo-loutraki/?$ https://roadielabs.com/race/gran-fondo-loutraki/ [R=301,L]
RewriteRule ^blog/gran-fondo-maryland/?$ https://roadielabs.com/race/gran-fondo-maryland/ [R=301,L]
RewriteRule ^blog/granfondo-alberto-contador/?$ https://roadielabs.com/race/granfondo-alberto-contador/ [R=301,L]
RewriteRule ^blog/granfondo-alpi-del-mare/?$ https://roadielabs.com/race/granfondo-alpi-del-mare/ [R=301,L]
RewriteRule ^blog/granfondo-gottardo/?$ https://roadielabs.com/race/granfondo-gottardo/ [R=301,L]
RewriteRule ^blog/granfondo-matildica/?$ https://roadielabs.com/race/granfondo-matildica/ [R=301,L]
RewriteRule ^blog/granfondo-pomerode/?$ https://roadielabs.com/race/granfondo-pomerode/ [R=301,L]
RewriteRule ^blog/granfondo-tre-valli-varesine/?$ https://roadielabs.com/race/granfondo-tre-valli-varesine/ [R=301,L]
RewriteRule ^blog/haute-route-alps/?$ https://roadielabs.com/race/haute-route-alps/ [R=301,L]
RewriteRule ^blog/helsinki-gran-fondo/?$ https://roadielabs.com/race/helsinki-gran-fondo/ [R=301,L]
RewriteRule ^blog/la-ruta-de-los-conquistadores/?$ https://roadielabs.com/race/la-ruta-de-los-conquistadores/ [R=301,L]
RewriteRule ^blog/leroica/?$ https://roadielabs.com/race/leroica/ [R=301,L]
RewriteRule ^blog/letape-brazil/?$ https://roadielabs.com/race/letape-brazil/ [R=301,L]
RewriteRule ^blog/letape-poland/?$ https://roadielabs.com/race/letape-poland/ [R=301,L]
RewriteRule ^blog/letape-slovakia/?$ https://roadielabs.com/race/letape-slovakia/ [R=301,L]
RewriteRule ^blog/letape-turkey/?$ https://roadielabs.com/race/letape-turkey/ [R=301,L]
RewriteRule ^blog/levis-granfondo/?$ https://roadielabs.com/race/levis-granfondo/ [R=301,L]
RewriteRule ^blog/lotoja-classic/?$ https://roadielabs.com/race/lotoja-classic/ [R=301,L]
RewriteRule ^blog/mount-baker-hill-climb/?$ https://roadielabs.com/race/mount-baker-hill-climb/ [R=301,L]
RewriteRule ^blog/munsterland-giro/?$ https://roadielabs.com/race/munsterland-giro/ [R=301,L]
RewriteRule ^blog/otztaler-radmarathon/?$ https://roadielabs.com/race/otztaler-radmarathon/ [R=301,L]
RewriteRule ^blog/prosecco-cycling/?$ https://roadielabs.com/race/prosecco-cycling/ [R=301,L]
RewriteRule ^blog/ride-across-britain/?$ https://roadielabs.com/race/ride-across-britain/ [R=301,L]
RewriteRule ^blog/sea-otter-ciclobrava/?$ https://roadielabs.com/race/sea-otter-ciclobrava/ [R=301,L]
RewriteRule ^blog/taiwan-kom-challenge/?$ https://roadielabs.com/race/taiwan-kom-challenge/ [R=301,L]
RewriteRule ^blog/trans-pyrenees-race/?$ https://roadielabs.com/race/trans-pyrenees-race/ [R=301,L]
RewriteRule ^blog/turkcell-granfondo-izmir/?$ https://roadielabs.com/race/turkcell-granfondo-izmir/ [R=301,L]
RewriteRule ^blog/uci-gran-fondo-world-championships/?$ https://roadielabs.com/race/uci-gran-fondo-world-championships/ [R=301,L]
RewriteRule ^blog/velo-vietnam-northern-frontier/?$ https://roadielabs.com/race/velo-vietnam-northern-frontier/ [R=301,L]
RewriteRule ^blog/whistler-granfondo/?$ https://roadielabs.com/race/rbc-granfondo-whistler/ [R=301,L]

# Self-healing for stale blog URLs (2026-07-22 reconcile: server /blog/ had
# 109 orphan dirs from older preview generations). A /blog/ URL that exists
# as neither dir nor file 301s to the blog index instead of 404ing.
RewriteCond %{DOCUMENT_ROOT}/blog/$1 !-d
RewriteCond %{DOCUMENT_ROOT}/blog/$1 !-f
RewriteRule ^blog/([^/]+?)/?$ /blog/ [R=301,L]

# WP's default blog feed is 403-blocked; send /feed/ to the maintained race
# RSS instead of a dead end. Anchored so /feed/races.xml itself is untouched.
RewriteRule ^feed/?$ /feed/races.xml [R=301,L]
</IfModule>
# END Gravel God Redirects
"""

RETIRED_RACE_REDIRECT_SECTION = generate_retired_race_section(
    _REDIRECT_RULES_HAND_WRITTEN + _REDIRECT_RULES_FALLBACKS)
REDIRECT_BLOCK = (_REDIRECT_RULES_HAND_WRITTEN + RETIRED_RACE_REDIRECT_SECTION
                  + "\n" + _REDIRECT_RULES_FALLBACKS)

REDIRECT_MARKER = "# BEGIN Gravel God Redirects"


def check_retired_races():
    """Fail if the server still serves a page for a race that isn't in
    race-data/ and that no redirect rule catches.

    The deploy only adds files, so deleting race-data/{slug}.json without a
    tombstone leaves /race/{slug}/ live with stale content (eight races sat
    like that from Aug to Nov 2026). Lists each race's fingerprints on the
    server (.md mirror and sub-page folders) and checks them against
    REDIRECT_BLOCK. Read-only.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return False
    host, user, port = ssh
    remote_base = "~/www/gravelgodcycling.com/public_html/race"
    subs = " ".join(f"*/{s}" for s in retired_races.SUB_PAGES)
    listing = subprocess.run(
        ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
         f"cd {remote_base} && {{ ls -1d *.md {subs} 2>/dev/null; true; }}"],
        capture_output=True, text=True, timeout=60)
    entries = listing.stdout.split()
    if listing.returncode != 0 or len(entries) < 100:
        print(f"✗ Retired-race check could not list /race/ "
              f"(rc={listing.returncode}, {len(entries)} entries)")
        return False
    orphans = retired_races.server_orphans(
        listing.stdout, retired_races.published_slugs(),
        retired_races.unconditional_rules(REDIRECT_BLOCK))
    if orphans:
        print(f"✗ {len(orphans)} live URLs belong to races no longer in race-data/ "
              "and no redirect catches them. Add each race to config/tombstones.json "
              "with a redirect, then --sync-redirects:")
        for path in orphans:
            print(f"   {path}")
        return False
    print(f"✓ No retired race serves a page ({len(entries)} race files checked)")
    return True


def sync_redirects():
    """Add redirect rules to the root .htaccess on SiteGround.

    Reads the current .htaccess, prepends our redirect block if not already
    present, and uploads the updated file. Safe: never touches the WordPress
    section or SGO directives.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return False
    host, user, port = ssh

    remote_htaccess = "~/www/gravelgodcycling.com/public_html/.htaccess"

    # Read current .htaccess
    try:
        result = subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"cat {remote_htaccess}",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        current = result.stdout
        # A failed read must NEVER be treated as an empty .htaccess — the
        # write below would erase the WordPress/SGO directives (sol review
        # 2026-07-22). Require a clean exit AND recognizable content.
        if result.returncode != 0 or "# BEGIN WordPress" not in current:
            print("✗ Refusing to write: remote .htaccess read failed or "
                  f"content unrecognized (rc={result.returncode}, "
                  f"{len(current)} bytes)")
            return False
    except Exception as e:
        print(f"✗ Failed to read remote .htaccess: {e}")
        return False

    # Keep a dated remote backup so a bad block is one `cp` from reverted.
    backup = subprocess.run(
        [
            "ssh", "-i", str(SSH_KEY), "-p", port,
            f"{user}@{host}",
            f"cp {remote_htaccess} {remote_htaccess}.bak-$(date +%Y%m%d-%H%M%S)",
        ],
        capture_output=True, text=True, timeout=15,
    )
    if backup.returncode != 0:
        print(f"✗ Refusing to write: remote .htaccess backup failed: "
              f"{backup.stderr.strip()}")
        return False

    # Check if our block already exists
    if REDIRECT_MARKER in current:
        # Replace existing block
        import re
        pattern = r"# BEGIN Gravel God Redirects.*?# END Gravel God Redirects\n?"
        updated = re.sub(pattern, "", current, flags=re.DOTALL)
        updated = REDIRECT_BLOCK + "\n" + updated
        print("  Updating existing redirect block...")
    else:
        # Prepend our block before WordPress rules
        updated = REDIRECT_BLOCK + "\n" + current
        print("  Adding new redirect block...")

    # Upload via stdin to avoid temp file issues
    try:
        proc = subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"cat > {remote_htaccess}",
            ],
            input=updated,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode != 0:
            print(f"✗ Failed to write .htaccess: {proc.stderr.strip()}")
            return False
        print("✓ Redirect rules deployed to .htaccess")
        road_delta = len((ROAD_MIGRATION_REDIRECT_SECTION + "\n").encode("utf-8"))
        print(
            f"  {len(ROAD_MIGRATION_REDIRECT_RULES)} generated road-migration "
            f"redirects; estimated .htaccess delta {road_delta:,} bytes "
            f"({road_delta / 1024:.1f} KiB)"
        )
        return True
    except Exception as e:
        print(f"✗ Failed to upload .htaccess: {e}")
        return False


def build_sitemap_index(today: str, has_blog_sitemap: bool) -> str:
    """Build the root index from known-indexable sitemap files only."""
    entries = ["race-sitemap.xml"]
    if has_blog_sitemap:
        entries.append("blog-sitemap.xml")
    entries.append("post-sitemap.xml")

    sitemap_entries = "".join(
        f"""  <sitemap>
    <loc>https://gravelgodcycling.com/{filename}</loc>
    <lastmod>{today}</lastmod>
  </sitemap>
"""
        for filename in entries
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
{sitemap_entries}</sitemapindex>
"""


def sync_favicons(favicon_dir: str = "web"):
    """Upload the favicon set (+ gg-logo.svg) to the public_html root.

    Safari doesn't reliably use SVG favicons, so it fell back to a generic
    letter monogram in the tab bar. The SVG (web/gg-logo.svg) and the
    generated ICO/PNG fallbacks it references (get_favicon_head_snippet() in
    brand_tokens.py) all live flat in web/ and all ship here.

    None of these files had a sync flag before — like gg-training-form.php
    once did, they'd only ever been uploaded by hand. gg-logo.svg has been
    live since Jul 2026 with no script that could redeploy it if it were
    ever lost locally; this closes that gap for the whole set.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return False
    host, user, port = ssh

    src_dir = Path(favicon_dir)
    filenames = [
        "gg-logo.svg",
        "favicon.ico",
        "favicon-32.png",
        "favicon-16.png",
        "apple-touch-icon.png",
        "icon-192.png",
        "icon-512.png",
    ]
    remote_root = "~/www/gravelgodcycling.com/public_html"

    missing = [name for name in filenames if not (src_dir / name).exists()]
    if missing:
        print(f"✗ Missing favicon file(s) in {src_dir}/: {', '.join(missing)}")
        return False

    uploaded = []
    for name in filenames:
        local_path = src_dir / name
        try:
            subprocess.run(
                [
                    "scp", "-i", str(SSH_KEY), "-P", port,
                    str(local_path),
                    f"{user}@{host}:{remote_root}/{name}",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            uploaded.append(name)
        except subprocess.CalledProcessError as e:
            print(f"✗ SCP failed for {name}: {e.stderr.strip()}")

    if len(uploaded) == len(filenames):
        print(f"✓ Uploaded {len(uploaded)} favicon files")
        return True
    print(f"⚠ {len(uploaded)}/{len(filenames)} favicon files uploaded")
    return False


def sync_sitemap():
    """Deploy race-sitemap.xml and a sitemap index to the server.

    Uploads the generated race sitemap as race-sitemap.xml, then creates a
    sitemap index at sitemap.xml that references the generated race/blog
    sitemaps plus the live indexable post sitemap. Indexable WordPress pages
    are emitted by the generated race sitemap; noindex page and category
    sitemaps are deliberately excluded.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return False
    host, user, port = ssh

    project_root = Path(__file__).resolve().parent.parent
    race_sitemap = project_root / "web" / "sitemap.xml"
    if not race_sitemap.exists():
        print(f"✗ Race sitemap not found: {race_sitemap}")
        print("  Run: python scripts/generate_sitemap.py")
        return False

    remote_root = "~/www/gravelgodcycling.com/public_html"
    today = date.today().isoformat()

    # 1. Upload race sitemap as race-sitemap.xml
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(race_sitemap),
                f"{user}@{host}:{remote_root}/race-sitemap.xml",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        print("✓ Uploaded race-sitemap.xml")
    except Exception as e:
        print(f"✗ Failed to upload race-sitemap.xml: {e}")
        return False

    # 1b. Upload blog sitemap if it exists
    blog_sitemap = project_root / "web" / "blog-sitemap.xml"
    has_blog_sitemap = blog_sitemap.exists()
    if has_blog_sitemap:
        try:
            subprocess.run(
                [
                    "scp", "-i", str(SSH_KEY), "-P", port,
                    str(blog_sitemap),
                    f"{user}@{host}:{remote_root}/blog-sitemap.xml",
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            print("✓ Uploaded blog-sitemap.xml")
        except Exception as e:
            print(f"  WARN: Failed to upload blog-sitemap.xml: {e}")
            has_blog_sitemap = False

    # 2. Create an index without the AIOSEO page/category sitemaps. Those
    # advertise pages carrying noindex, which violates sitemap parity.
    sitemap_index = build_sitemap_index(today, has_blog_sitemap)

    # 3. Upload sitemap index as sitemap.xml
    try:
        proc = subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"cat > {remote_root}/sitemap.xml",
            ],
            input=sitemap_index,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode != 0:
            print(f"✗ Failed to write sitemap.xml: {proc.stderr.strip()}")
            return False
        # Count actual page URLs (exclude image:loc entries)
        try:
            import re as _re
            sitemap_text = race_sitemap.read_text()
            # Count <url> elements, not <loc> (which includes image entries)
            race_url_count = len(_re.findall(r'<url>', sitemap_text))
        except Exception:
            race_url_count = '?'
        print("✓ Deployed sitemap index (sitemap.xml)")
        print(f"  → race-sitemap.xml ({race_url_count} URLs)")
        if has_blog_sitemap:
            print("  → blog-sitemap.xml (blog content)")
        print("  → post-sitemap.xml (AIOSEO blog posts)")
        return True
    except Exception as e:
        print(f"✗ Failed to upload sitemap.xml: {e}")
        return False


def sync_noindex():
    """Deploy the noindex mu-plugin to WordPress.

    Uploads gg-noindex.php to wp-content/mu-plugins/ via SCP.
    This adds <meta name="robots" content="noindex, follow"> to junk pages
    (date archives, pagination, categories, WooCommerce, LearnDash, feeds).
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return False
    host, user, port = ssh

    project_root = Path(__file__).resolve().parent.parent
    plugin_file = project_root / "wordpress" / "mu-plugins" / "gg-noindex.php"
    if not plugin_file.exists():
        print(f"✗ mu-plugin not found: {plugin_file}")
        return False

    remote_path = "~/www/gravelgodcycling.com/public_html/wp-content/mu-plugins"

    # Ensure mu-plugins directory exists
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_path}",
            ],
            capture_output=True, text=True, timeout=15, check=True,
        )
    except Exception:
        pass  # Directory likely already exists

    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(plugin_file),
                f"{user}@{host}:{remote_path}/gg-noindex.php",
            ],
            capture_output=True, text=True, timeout=15, check=True,
        )
        print("✓ Deployed gg-noindex.php mu-plugin")
        print("  Noindex: date archives, pagination, categories, feeds, search")
        print("  Noindex: WooCommerce (cart, my-account), LearnDash (lessons, courses)")
        print("  Noindex: dashboard, xAPI content, WC-AJAX endpoints")
        return True
    except Exception as e:
        print(f"✗ Failed to deploy mu-plugin: {e}")
        return False


def sync_headings():
    """Deploy the server-rendered H1 normalizer mu-plugin to WordPress."""
    ssh = get_ssh_credentials()
    if not ssh:
        return False
    host, user, port = ssh

    project_root = Path(__file__).resolve().parent.parent
    plugin_file = project_root / "wordpress" / "mu-plugins" / "gg-heading-normalizer.php"
    if not plugin_file.exists():
        print(f"✗ mu-plugin not found: {plugin_file}")
        return False

    remote_path = "~/www/gravelgodcycling.com/public_html/wp-content/mu-plugins"
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(plugin_file),
                f"{user}@{host}:{remote_path}/gg-heading-normalizer.php",
            ],
            capture_output=True, text=True, timeout=15, check=True,
        )
        print("✓ Deployed gg-heading-normalizer.php mu-plugin")
        return True
    except Exception as e:
        print(f"✗ Failed to deploy heading normalizer mu-plugin: {e}")
        return False


def sync_meta_descriptions():
    """Deploy meta description mu-plugin + JSON data to WordPress.

    Uploads:
      1. gg-meta-descriptions.php → wp-content/mu-plugins/
      2. meta-descriptions.json → wp-content/uploads/gg-meta-descriptions.json

    The mu-plugin reads the JSON and overrides AIOSEO meta descriptions
    via filter hooks for all WordPress pages and posts.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return False
    host, user, port = ssh

    project_root = Path(__file__).resolve().parent.parent
    plugin_file = project_root / "wordpress" / "mu-plugins" / "gg-meta-descriptions.php"
    json_file = project_root / "seo" / "meta-descriptions.json"

    if not plugin_file.exists():
        print(f"✗ mu-plugin not found: {plugin_file}")
        return False
    if not json_file.exists():
        print(f"✗ JSON data not found: {json_file}")
        print("  Run: python scripts/generate_meta_descriptions.py")
        return False

    # Validate JSON before uploading
    try:
        data = json.loads(json_file.read_text())
        count = len(data.get("entries", []))
        if count < 100:
            print(f"✗ Only {count} entries in JSON (expected 131+)")
            return False
    except json.JSONDecodeError as e:
        print(f"✗ Invalid JSON: {e}")
        return False

    mu_plugins_path = "~/www/gravelgodcycling.com/public_html/wp-content/mu-plugins"
    uploads_path = "~/www/gravelgodcycling.com/public_html/wp-content/uploads"

    # Ensure directories exist
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {mu_plugins_path} {uploads_path}",
            ],
            capture_output=True, text=True, timeout=15, check=True,
        )
    except Exception:
        pass  # Directories likely already exist

    # Upload JSON data FIRST — mu-plugin reads it on activation, so data
    # must be present before the PHP file arrives to avoid a race condition.
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(json_file),
                f"{user}@{host}:{uploads_path}/gg-meta-descriptions.json",
            ],
            capture_output=True, text=True, timeout=15, check=True,
        )
    except Exception as e:
        print(f"✗ Failed to upload JSON data: {e}")
        return False

    # Upload mu-plugin
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(plugin_file),
                f"{user}@{host}:{mu_plugins_path}/gg-meta-descriptions.php",
            ],
            capture_output=True, text=True, timeout=15, check=True,
        )
    except Exception as e:
        print(f"✗ Failed to upload mu-plugin: {e}")
        return False

    # Set file permissions (644 = owner rw, group/others read)
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"chmod 644 {mu_plugins_path}/gg-meta-descriptions.php "
                f"{uploads_path}/gg-meta-descriptions.json",
            ],
            capture_output=True, text=True, timeout=10, check=True,
        )
    except Exception:
        pass  # Non-fatal — SCP usually sets sane defaults

    print(f"✓ Deployed meta descriptions ({count} entries)")
    print("  → gg-meta-descriptions.json (data file, uploaded first)")
    print("  → gg-meta-descriptions.php (mu-plugin)")
    return True


def sync_ctas():
    """Deploy the race CTA mu-plugin to WordPress.

    Uploads gg-race-ctas.php to wp-content/mu-plugins/ via SCP.
    This appends race profile + prep kit CTAs to blog posts that reference
    specific races in the database.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return False
    host, user, port = ssh

    project_root = Path(__file__).resolve().parent.parent
    plugin_file = project_root / "wordpress" / "mu-plugins" / "gg-race-ctas.php"
    if not plugin_file.exists():
        print(f"✗ mu-plugin not found: {plugin_file}")
        return False

    remote_path = "~/www/gravelgodcycling.com/public_html/wp-content/mu-plugins"

    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(plugin_file),
                f"{user}@{host}:{remote_path}/gg-race-ctas.php",
            ],
            capture_output=True, text=True, timeout=15, check=True,
        )
        print("✓ Deployed gg-race-ctas.php mu-plugin")
        print("  Race CTAs: 14 race posts + 1 hydration post → race profiles + prep kits")
        return True
    except Exception as e:
        print(f"✗ Failed to deploy CTA mu-plugin: {e}")
        return False


def sync_training_form():
    """Deploy the training-form mu-plugin to WordPress.

    Uploads gg-training-form.php to wp-content/mu-plugins/ via SCP.
    Enqueues training-plans-form.js on the questionnaire page (ID 5017);
    without it the Submit & Pay button does nothing. The JS itself deploys
    separately via --sync-training.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return False
    host, user, port = ssh

    project_root = Path(__file__).resolve().parent.parent
    plugin_file = project_root / "wordpress" / "mu-plugins" / "gg-training-form.php"
    if not plugin_file.exists():
        print(f"✗ mu-plugin not found: {plugin_file}")
        return False

    remote_path = "~/www/gravelgodcycling.com/public_html/wp-content/mu-plugins"

    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(plugin_file),
                f"{user}@{host}:{remote_path}/gg-training-form.php",
            ],
            capture_output=True, text=True, timeout=15, check=True,
        )
        print("✓ Deployed gg-training-form.php mu-plugin")
        print("  Questionnaire page JS loader (Submit & Pay path)")
        return True
    except Exception as e:
        print(f"✗ Failed to deploy training-form mu-plugin: {e}")
        return False


def sync_newsletter_report():
    """Deploy the private newsletter report and welcome-link mu-plugin."""
    ssh = get_ssh_credentials()
    if not ssh:
        return False
    host, user, port = ssh
    plugin = Path(__file__).resolve().parent.parent / "wordpress/mu-plugins/gg-newsletter-report.php"
    remote = "~/www/gravelgodcycling.com/public_html/wp-content/mu-plugins"
    try:
        subprocess.run(
            ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}", f"mkdir -p {remote}"],
            capture_output=True, text=True, timeout=15, check=True,
        )
        subprocess.run(
            ["scp", "-i", str(SSH_KEY), "-P", port, str(plugin), f"{user}@{host}:{remote}/gg-newsletter-report.php"],
            capture_output=True, text=True, timeout=15, check=True,
        )
        print("✓ Deployed newsletter report mu-plugin")
        return True
    except Exception as error:
        print(f"✗ Failed to deploy newsletter report: {error}")
        return False


def sync_ga4():
    """Deploy the GA4 analytics mu-plugin to WordPress.

    Uploads gg-ga4.php to wp-content/mu-plugins/ via SCP.
    Lightweight replacement for MonsterInsights Pro + 6 addons.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return False
    host, user, port = ssh

    project_root = Path(__file__).resolve().parent.parent
    plugin_file = project_root / "wordpress" / "mu-plugins" / "gg-ga4.php"
    if not plugin_file.exists():
        print(f"✗ mu-plugin not found: {plugin_file}")
        return False

    remote_path = "~/www/gravelgodcycling.com/public_html/wp-content/mu-plugins"

    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(plugin_file),
                f"{user}@{host}:{remote_path}/gg-ga4.php",
            ],
            capture_output=True, text=True, timeout=15, check=True,
        )
        print("✓ Deployed gg-ga4.php mu-plugin")
        print("  GA4 tracking: G-EJJZ9T6M52 (replaces MonsterInsights)")
        return True
    except Exception as e:
        print(f"✗ Failed to deploy GA4 mu-plugin: {e}")
        return False


def sync_header():
    """Deploy the shared header mu-plugin to WordPress.

    Uploads gg-header.php to wp-content/mu-plugins/ via SCP.
    Injects dropdown nav on WordPress-managed pages (e.g. /gravel-races/).
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return False
    host, user, port = ssh

    project_root = Path(__file__).resolve().parent.parent
    plugin_file = project_root / "wordpress" / "mu-plugins" / "gg-header.php"
    if not plugin_file.exists():
        print(f"✗ mu-plugin not found: {plugin_file}")
        return False

    remote_path = "~/www/gravelgodcycling.com/public_html/wp-content/mu-plugins"

    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(plugin_file),
                f"{user}@{host}:{remote_path}/gg-header.php",
            ],
            capture_output=True, text=True, timeout=15, check=True,
        )
        print("✓ Deployed gg-header.php mu-plugin (shared dropdown header)")
        return True
    except Exception as e:
        print(f"✗ Failed to deploy header mu-plugin: {e}")
        return False


def sync_ab():
    """Deploy A/B test assets: JS (hashed + unhashed), config JSON, and mu-plugin.

    Uploads:
      - web/gg-ab-tests.js       → /ab/gg-ab-tests.js (for mu-plugin)
      - web/gg-ab-tests.js       → /ab/gg-ab-tests.{hash}.js (for static pages)
      - web/ab/experiments.json   → /ab/experiments.json
      - wordpress/mu-plugins/gg-ab.php → wp-content/mu-plugins/gg-ab.php
    """
    import hashlib

    ssh = get_ssh_credentials()
    if not ssh:
        return False
    host, user, port = ssh

    project_root = Path(__file__).resolve().parent.parent
    js_file = project_root / "web" / "gg-ab-tests.js"
    config_file = project_root / "web" / "ab" / "experiments.json"
    plugin_file = project_root / "wordpress" / "mu-plugins" / "gg-ab.php"

    for f, label in [(js_file, "gg-ab-tests.js"), (config_file, "experiments.json"),
                     (plugin_file, "gg-ab.php")]:
        if not f.exists():
            print(f"✗ A/B file not found: {f}")
            print(f"  Run: python wordpress/ab_experiments.py first")
            return False

    # Compute content hash for cache-busted JS filename
    js_content = js_file.read_text()
    js_hash = hashlib.md5(js_content.encode()).hexdigest()[:8]
    hashed_js_name = f"gg-ab-tests.{js_hash}.js"

    remote_base = "~/www/gravelgodcycling.com/public_html"
    remote_ab = f"{remote_base}/ab"
    remote_mu = f"{remote_base}/wp-content/mu-plugins"

    # Create /ab/. Old hashed bundles are KEPT: every static generator embeds
    # the hash current at its own generation time, so a page not regenerated
    # in this deploy (guide, tire, prep-kit, plan pages, …) still references
    # the previous file. Deleting it 404'd the A/B script on those pages
    # (2026-09-10 review). Prune by hand once no live page references a hash.
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_ab} && chmod 755 {remote_ab}",
            ],
            check=True, capture_output=True, text=True, timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create /ab/ directory: {e.stderr.strip()}")
        return False

    # Upload: unhashed (for mu-plugin) + hashed (for static pages) + config + plugin
    uploads = [
        (js_file, f"{remote_ab}/gg-ab-tests.js"),
        (js_file, f"{remote_ab}/{hashed_js_name}"),
        (config_file, f"{remote_ab}/experiments.json"),
        (plugin_file, f"{remote_mu}/gg-ab.php"),
    ]
    for local, remote in uploads:
        try:
            subprocess.run(
                [
                    "scp", "-i", str(SSH_KEY), "-P", port,
                    str(local),
                    f"{user}@{host}:{remote}",
                ],
                capture_output=True, text=True, timeout=15, check=True,
            )
        except Exception as e:
            print(f"✗ Failed to upload {local.name}: {e}")
            return False

    print("✓ Deployed A/B testing assets:")
    print(f"  /ab/gg-ab-tests.js (unhashed, for mu-plugin)")
    print(f"  /ab/{hashed_js_name} (cache-busted, for static pages)")
    print("  /ab/experiments.json")
    print("  wp-content/mu-plugins/gg-ab.php")
    return True


def purge_cache():
    """Purge all SiteGround caches via wp-cli (static, dynamic, memcached, opcache)."""
    ssh = get_ssh_credentials()
    if not ssh:
        return False
    host, user, port = ssh

    wp_path = "$HOME/www/gravelgodcycling.com/public_html"
    try:
        result = subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"wp --path={wp_path} sg purge 2>&1",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        output = result.stdout.strip()
        if result.returncode == 0:
            print(f"✓ SiteGround cache purged (static, dynamic, memcached, opcache)")
            return True
        else:
            print(f"✗ Cache purge failed: {output}")
            return False
    except subprocess.TimeoutExpired:
        print("✗ Cache purge timed out (30s)")
        return False
    except Exception as e:
        print(f"✗ Cache purge error: {e}")
        return False




def sync_photos(photos_dir: str):
    """Upload race photos to /race-photos/ on SiteGround via tar+ssh.

    Uploads {slug}/ directories containing optimized JPG photos.
    Photos are served from /race-photos/{slug}/{filename}.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    photos_path = Path(photos_dir)
    if not photos_path.exists():
        print(f"✗ Photos directory not found: {photos_path}")
        return None

    # Find slug directories that contain photos
    slug_dirs = [d for d in sorted(photos_path.iterdir())
                 if d.is_dir() and any(d.glob("*.jpg"))]
    if not slug_dirs:
        print(f"✗ No photo directories found in {photos_path}")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/race-photos"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # tar+ssh pipe: upload all slug directories
    items = [d.name for d in slug_dirs]
    total_photos = sum(len(list(d.glob("*.jpg"))) for d in slug_dirs)
    print(f"  Uploading {total_photos} photos from {len(slug_dirs)} races via tar+ssh...")

    try:
        tar_cmd = ["tar", "-cf", "-", "-C", str(photos_path)] + items
        ssh_cmd = [
            "ssh", "-i", str(SSH_KEY), "-p", port,
            f"{user}@{host}",
            f"tar -xf - -C {remote_base}",
        ]

        tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
        ssh_proc = subprocess.Popen(ssh_cmd, stdin=tar_proc.stdout,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        tar_proc.stdout.close()
        stdout, stderr = ssh_proc.communicate(timeout=300)

        if ssh_proc.returncode != 0:
            print(f"✗ tar+ssh failed: {stderr.decode().strip()}")
            return None
    except subprocess.TimeoutExpired:
        print("✗ Upload timed out (300s)")
        tar_proc.kill()
        ssh_proc.kill()
        return None
    except Exception as e:
        print(f"✗ Error uploading photos: {e}")
        return None

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded {total_photos} photos ({len(slug_dirs)} races) to {wp_url}/race-photos/")
    return f"{wp_url}/race-photos/"


def sync_prep_kits(prep_kit_dir: str, dry_run: bool = False, force_unlock: bool = False):
    """Upload prep kit pages to /race/{slug}/prep-kit/ on SiteGround,
    atomically (see _atomic_tar_deploy): staged and verified on the server
    before anything live changes.

    Converts flat {slug}.html files to {slug}/prep-kit/index.html directory
    structure under /race/. Same staging pattern as sync_pages().
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    pk_path = Path(prep_kit_dir)
    if not pk_path.exists():
        print(f"✗ Prep kit directory not found: {pk_path}")
        return None

    html_files = sorted(pk_path.glob("*.html"))
    if not html_files:
        print(f"✗ No .html files found in {pk_path}")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/race"

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        page_count = 0
        for html_file in html_files:
            slug = html_file.stem
            pk_dir = tmpdir / slug / "prep-kit"
            pk_dir.mkdir(parents=True)
            shutil.copy2(html_file, pk_dir / "index.html")
            page_count += 1

        print(f"  Staging {page_count} prep kit pages for atomic upload...")

        ok = _atomic_tar_deploy(
            host=host, user=user, port=port,
            local_root=tmpdir, remote_base=remote_base,
            kind="prep-kits", chmod_remote_base=False,
            dry_run=dry_run, force_unlock=force_unlock, verbose_label="prep kit pages",
        )

    if not ok:
        return None
    if dry_run:
        return True

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded {page_count} prep kit pages to {wp_url}/race/*/prep-kit/")
    return f"{wp_url}/race/"

def sync_plan_pages(plan_dir: str):
    """Upload training-plan pages to /race/{slug}/training-plan/ on SiteGround via tar+ssh.

    Converts flat {slug}.html files to {slug}/training-plan/index.html directory
    structure under /race/. Same tar+ssh pattern as sync_pages().
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    plan_path = Path(plan_dir)
    if not plan_path.exists():
        print(f"✗ Prep kit directory not found: {plan_path}")
        return None

    html_files = sorted(plan_path.glob("*.html"))
    if not html_files:
        print(f"✗ No .html files found in {plan_path}")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/race"

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        page_count = 0
        for html_file in html_files:
            slug = html_file.stem
            plan_dir_tmp = tmpdir / slug / "training-plan"
            plan_dir_tmp.mkdir(parents=True)
            shutil.copy2(html_file, plan_dir_tmp / "index.html")
            page_count += 1

        print(f"  Uploading {page_count} training-plan pages via tar+ssh...")

        try:
            items = [p.name for p in sorted(tmpdir.iterdir())]
            tar_cmd = ["tar", "-cf", "-", "-C", str(tmpdir)] + items
            ssh_cmd = [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"tar -xf - -C {remote_base}",
            ]

            tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
            ssh_proc = subprocess.Popen(ssh_cmd, stdin=tar_proc.stdout,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            tar_proc.stdout.close()
            stdout, stderr = ssh_proc.communicate(timeout=300)

            if ssh_proc.returncode != 0:
                print(f"✗ tar+ssh failed: {stderr.decode().strip()}")
                return None
        except subprocess.TimeoutExpired:
            print("✗ Upload timed out (300s)")
            tar_proc.kill()
            ssh_proc.kill()
            return None
        except Exception as e:
            print(f"✗ Error uploading training-plan pages: {e}")
            return None

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded {page_count} training-plan pages to {wp_url}/race/*/training-plan/")
    return f"{wp_url}/race/"


def sync_tire_pages(tire_pages_dir: str):
    """Deploy /tire/ review + comparison pages from a FRESH staging tree and
    RECONCILE: after upload, remote dirs not present in the staging set are
    deleted. tar+ssh alone only adds — stale trees caused three incidents on
    2026-07-22 (sitemap tires/VS, /blog/, /tire/ fabricated mentions).

    Staging tree layout: {slug}/index.html per page (as emitted by
    generate_tire_pages.py / generate_tire_vs_pages.py --output-dir).
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    src = Path(tire_pages_dir)
    dirs = sorted(d.name for d in src.iterdir()
                  if d.is_dir() and (d / "index.html").exists()) if src.exists() else []
    if not dirs:
        print(f"✗ No page dirs with index.html in {src}")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/tire"

    print(f"  Uploading {len(dirs)} /tire/ pages via tar+ssh...")
    try:
        root_files = ["index.html"] if (src / "index.html").exists() else []  # /tire/ index
        tar_cmd = ["tar", "-cf", "-", "-C", str(src)] + dirs + root_files
        ssh_cmd = ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
                   f"mkdir -p {remote_base} && tar -xf - -C {remote_base}"]
        tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
        ssh_proc = subprocess.Popen(ssh_cmd, stdin=tar_proc.stdout,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        tar_proc.stdout.close()
        _, err = ssh_proc.communicate(timeout=300)
        if ssh_proc.returncode != 0:
            print(f"✗ Upload failed: {err.decode().strip()}")
            return None
    except Exception as e:  # noqa: BLE001
        print(f"✗ Upload failed: {e}")
        return None

    # Reconcile: delete remote orphan dirs (bounded to /tire/, name-validated).
    try:
        result = subprocess.run(
            ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
             f"ls {remote_base}"],
            capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            print("  (reconcile skipped: could not list remote /tire/)")
        else:
            import re as _re
            remote = set(result.stdout.split())
            orphans = sorted(d for d in remote - set(dirs)
                             if _re.fullmatch(r"[a-z0-9][a-z0-9-]*", d))
            if orphans:
                # names are regex-validated ([a-z0-9-]) so no quoting needed;
                # quoting the ~-path would suppress tilde expansion and no-op.
                rm_names = " ".join(orphans)
                rm = subprocess.run(
                    ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
                     f"cd {remote_base} && rm -rf {rm_names} && ls | wc -l"],
                    capture_output=True, text=True, timeout=60)
                if rm.returncode != 0:
                    print(f"✗ Reconcile rm FAILED: {rm.stderr.strip()}")
                else:
                    print(f"  Reconciled: removed {len(orphans)} stale remote dirs "
                          f"(remote now has {rm.stdout.strip()} entries): "
                          f"{' '.join(orphans[:6])}{' …' if len(orphans) > 6 else ''}")
            else:
                print("  Reconciled: no stale remote dirs")
    except Exception as e:  # noqa: BLE001
        print(f"  (reconcile skipped: {e})")

    print(f"✓ Uploaded {len(dirs)} pages to https://gravelgodcycling.com/tire/")
    return len(dirs)


STALE_TIRE_GUIDE_LIMIT = 30


def stale_tire_guide_slugs(remote_listing: str, staged: set) -> list:
    """Race slugs with a /race/{slug}/tires/ on the server but no guide in this
    build. `remote_listing` is `ls -d */tires` output run inside /race/."""
    slugs = set()
    for line in remote_listing.split():
        slug = line.rstrip("/").removesuffix("/tires")
        if re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug):
            slugs.add(slug)
    return sorted(slugs - set(staged))


def sync_tire_guides(tire_guide_dir: str):
    """Upload tire guide pages to /race/{slug}/tires/ on SiteGround via tar+ssh.

    Converts flat {slug}.html files to {slug}/tires/index.html directory
    structure under /race/. Same tar+ssh pattern as sync_prep_kits().
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    tg_path = Path(tire_guide_dir)
    if not tg_path.exists():
        print(f"✗ Tire guide directory not found: {tg_path}")
        return None

    html_files = sorted(tg_path.glob("*.html"))
    if not html_files:
        print(f"✗ No .html files found in {tg_path}")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/race"

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        page_count = 0
        for html_file in html_files:
            slug = html_file.stem
            tg_dir = tmpdir / slug / "tires"
            tg_dir.mkdir(parents=True)
            shutil.copy2(html_file, tg_dir / "index.html")
            page_count += 1

        print(f"  Uploading {page_count} tire guide pages via tar+ssh...")

        try:
            items = [p.name for p in sorted(tmpdir.iterdir())]
            tar_cmd = ["tar", "-cf", "-", "-C", str(tmpdir)] + items
            ssh_cmd = [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"tar -xf - -C {remote_base}",
            ]

            tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
            ssh_proc = subprocess.Popen(ssh_cmd, stdin=tar_proc.stdout,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            tar_proc.stdout.close()
            stdout, stderr = ssh_proc.communicate(timeout=300)

            if ssh_proc.returncode != 0:
                print(f"✗ tar+ssh failed: {stderr.decode().strip()}")
                return None
        except subprocess.TimeoutExpired:
            print("✗ Upload timed out (300s)")
            tar_proc.kill()
            ssh_proc.kill()
            return None
        except Exception as e:
            print(f"✗ Error uploading tire guide pages: {e}")
            return None

    # Reconcile: a race that lost its picks (MTB, road, removed) keeps a stale
    # /race/{slug}/tires/ on the server until its folder is deleted. Once it's
    # gone, the .htaccess fallback 301s /tires/ to the race page.
    try:
        listing = subprocess.run(
            ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
             f"cd {remote_base} && ls -d */tires"],
            capture_output=True, text=True, timeout=30)
        stale = stale_tire_guide_slugs(listing.stdout, {f.stem for f in html_files})
        if listing.returncode != 0:
            print("  (tire guide reconcile skipped: could not list remote)")
        elif len(stale) > STALE_TIRE_GUIDE_LIMIT:
            print(f"✗ Tire guide reconcile refused: {len(stale)} stale guides "
                  f"(limit {STALE_TIRE_GUIDE_LIMIT}); check the build: {' '.join(stale)}")
        elif stale:
            # slugs are regex-validated ([a-z0-9-]) so no quoting needed.
            targets = " ".join(f"{s}/tires" for s in stale)
            rm = subprocess.run(
                ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
                 f"cd {remote_base} && rm -rf {targets}"],
                capture_output=True, text=True, timeout=60)
            if rm.returncode != 0:
                print(f"✗ Tire guide reconcile rm FAILED: {rm.stderr.strip()}")
            else:
                print(f"  Removed {len(stale)} stale tire guides: {' '.join(stale)}")
    except Exception as e:  # noqa: BLE001
        print(f"  (tire guide reconcile skipped: {e})")

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded {page_count} tire guide pages to {wp_url}/race/*/tires/")
    return f"{wp_url}/race/"


def sync_series(series_dir: str):
    """Upload series hub pages to /race/series/{slug}/ on SiteGround via tar+ssh.

    Each series hub is already structured as {slug}/index.html under the
    series output directory. Deploys to /race/series/ on the server.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    series_path = Path(series_dir)
    if not series_path.exists():
        print(f"✗ Series directory not found: {series_path}")
        return None

    # Find all series hub directories with index.html
    series_dirs = sorted([
        d for d in series_path.iterdir()
        if d.is_dir() and (d / "index.html").exists()
    ])
    if not series_dirs:
        print(f"✗ No series hub pages found in {series_path}")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/race/series"

    # Create remote directory with correct permissions
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base} && chmod 755 {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    page_count = len(series_dirs)
    print(f"  Uploading {page_count} series hub pages via tar+ssh...")

    try:
        items = [d.name for d in series_dirs]
        if (series_path / "index.html").exists():
            items.append("index.html")  # /race/series/ index
        tar_cmd = ["tar", "-cf", "-", "-C", str(series_path)] + items
        ssh_cmd = [
            "ssh", "-i", str(SSH_KEY), "-p", port,
            f"{user}@{host}",
            f"tar -xf - -C {remote_base}",
        ]

        tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
        ssh_proc = subprocess.Popen(ssh_cmd, stdin=tar_proc.stdout,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        tar_proc.stdout.close()
        stdout, stderr = ssh_proc.communicate(timeout=300)

        if ssh_proc.returncode != 0:
            print(f"✗ tar+ssh failed: {stderr.decode().strip()}")
            return None
    except subprocess.TimeoutExpired:
        print("✗ Upload timed out (300s)")
        tar_proc.kill()
        ssh_proc.kill()
        return None
    except Exception as e:
        print(f"✗ Error uploading series hub pages: {e}")
        return None

    # Fix permissions
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"chmod 755 {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError:
        print("⚠️  Warning: could not fix /race/series/ permissions — verify manually")

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded {page_count} series hub pages to {wp_url}/race/series/")
    return f"{wp_url}/race/series/"


def sync_blog_index(index_page: str, index_json: str):
    """Upload blog index page and JSON to /blog/ on SiteGround via SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    page_path = Path(index_page)
    json_path = Path(index_json)

    if not page_path.exists():
        print(f"✗ Blog index page not found: {page_path}")
        print("  Run: python wordpress/generate_blog_index_page.py first")
        return None
    if not json_path.exists():
        print(f"✗ Blog index JSON not found: {json_path}")
        print("  Run: python scripts/generate_blog_index.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/blog"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create /blog/ directory: {e.stderr.strip()}")
        return None

    # Upload index.html
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(page_path),
                f"{user}@{host}:{remote_base}/index.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        print("✓ Uploaded blog index.html")
    except Exception as e:
        print(f"✗ SCP failed for blog index.html: {e}")
        return None

    # Upload blog-index.json
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(json_path),
                f"{user}@{host}:{remote_base}/blog-index.json",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        print("✓ Uploaded blog-index.json")
    except Exception as e:
        print(f"✗ SCP failed for blog-index.json: {e}")
        return None

    # Fix permissions
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"chmod 755 {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception:
        pass  # Non-critical

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Blog index live at {wp_url}/blog/")
    return f"{wp_url}/blog/"


def sync_blog(blog_dir: str):
    """Upload blog preview pages to /blog/{slug}/ on SiteGround via tar+ssh.

    Converts flat {slug}.html files to {slug}/index.html directory
    structure under /blog/. Same tar+ssh pattern as sync_prep_kits().
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    blog_path = Path(blog_dir)
    if not blog_path.exists():
        print(f"✗ Blog directory not found: {blog_path}")
        return None

    html_files = sorted(blog_path.glob("*.html"))
    if not html_files:
        print(f"✗ No .html files found in {blog_path}")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/blog"

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        page_count = 0
        for html_file in html_files:
            slug = html_file.stem
            slug_dir = tmpdir / slug
            slug_dir.mkdir(parents=True)
            shutil.copy2(html_file, slug_dir / "index.html")
            page_count += 1

        print(f"  Uploading {page_count} blog pages via tar+ssh...")

        try:
            items = [p.name for p in sorted(tmpdir.iterdir())]
            tar_cmd = ["tar", "-cf", "-", "-C", str(tmpdir)] + items
            ssh_cmd = [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base} && tar -xf - -C {remote_base} && chmod 755 {remote_base}",
            ]

            tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
            ssh_proc = subprocess.Popen(ssh_cmd, stdin=tar_proc.stdout,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            tar_proc.stdout.close()
            stdout, stderr = ssh_proc.communicate(timeout=300)

            if ssh_proc.returncode != 0:
                print(f"✗ tar+ssh failed: {stderr.decode().strip()}")
                return None
        except subprocess.TimeoutExpired:
            print("✗ Upload timed out (300s)")
            tar_proc.kill()
            ssh_proc.kill()
            return None
        except Exception as e:
            print(f"✗ Error uploading blog pages: {e}")
            return None

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded {page_count} blog pages to {wp_url}/blog/")
    return f"{wp_url}/blog/"


def sync_courses(course_dir: str):
    """Upload course pages to /course/ on SiteGround via tar+ssh.

    Course output is already structured as:
      course/index.html                            (course index)
      course/{slug}/index.html                     (landing page)
      course/{slug}/lesson/{lesson-id}/index.html  (lesson pages)

    Deploys entire directory tree to /course/ on the server.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    course_path = Path(course_dir)
    if not course_path.exists():
        print(f"✗ Course directory not found: {course_path}")
        return None

    # Count pages
    html_files = list(course_path.rglob("index.html"))
    if not html_files:
        print(f"✗ No index.html files found in {course_path}")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/course"

    # Create remote directory with correct permissions
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True, capture_output=True, text=True, timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    print(f"  Uploading {len(html_files)} course pages via tar+ssh...")

    try:
        items = [p.name for p in sorted(course_path.iterdir())]
        tar_cmd = ["tar", "-cf", "-", "-C", str(course_path)] + items
        ssh_cmd = [
            "ssh", "-i", str(SSH_KEY), "-p", port,
            f"{user}@{host}",
            f"tar -xf - -C {remote_base} && find {remote_base} -type d -exec chmod 755 {{}} \\;",
        ]

        tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
        ssh_proc = subprocess.Popen(ssh_cmd, stdin=tar_proc.stdout,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        tar_proc.stdout.close()
        stdout, stderr = ssh_proc.communicate(timeout=300)

        if ssh_proc.returncode != 0:
            print(f"✗ tar+ssh failed: {stderr.decode().strip()}")
            return None
    except subprocess.TimeoutExpired:
        print("✗ Upload timed out (300s)")
        tar_proc.kill()
        ssh_proc.kill()
        return None
    except Exception as e:
        print(f"✗ Error uploading course pages: {e}")
        return None

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded {len(html_files)} course pages to {wp_url}/course/")
    return f"{wp_url}/course/"


def sync_mission_control(mc_file: str):
    """Upload mission-control/index.html to /mission-control/ on SiteGround via SSH+SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    html_path = Path(mc_file)
    if not html_path.exists():
        print(f"✗ Mission Control HTML not found: {html_path}")
        print("  Run: python3 wordpress/generate_mission_control.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/mission-control"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # Upload mission-control/index.html
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(html_path),
                f"{user}@{host}:{remote_base}/index.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed for mission control: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading mission control: {e}")
        return None

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded mission control: {wp_url}/mission-control/")
    return f"{wp_url}/mission-control/"


def sync_insights(insights_file: str):
    """Upload insights.html to /insights/index.html on SiteGround via SSH+SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    html_path = Path(insights_file)
    if not html_path.exists():
        print(f"✗ Insights page HTML not found: {html_path}")
        print("  Run: python3 wordpress/generate_insights.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/insights"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # Upload insights.html as index.html
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(html_path),
                f"{user}@{host}:{remote_base}/index.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed for insights page: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading insights page: {e}")
        return None

    # Upload shared CSS/JS assets (insights page references them via /race/assets/)
    assets_dir = html_path.parent / "assets"
    remote_assets = "~/www/gravelgodcycling.com/public_html/race/assets"
    for pattern in ("gg-styles.*.css", "gg-scripts.*.js"):
        for asset in assets_dir.glob(pattern):
            try:
                subprocess.run(
                    [
                        "scp", "-i", str(SSH_KEY), "-P", port,
                        str(asset),
                        f"{user}@{host}:{remote_assets}/{asset.name}",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            except subprocess.CalledProcessError:
                pass  # Asset may already exist

    # Fix permissions
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"chmod 755 {remote_base} && chmod 644 {remote_base}/index.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError:
        pass

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded insights page: {wp_url}/insights/")
    return f"{wp_url}/insights/"


def sync_latest(latest_file: str):
    """Upload /latest/, its RSS feed, and the notifier's race-intel source."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh
    page = Path(latest_file)
    project_root = Path(__file__).resolve().parent.parent
    uploads = [
        (page, "latest/index.html"),
        (project_root / "web" / "feed" / "latest.xml", "feed/latest.xml"),
        (project_root / "web" / "race-intel.json", "race-intel.json"),
    ]
    missing = [str(path) for path, _ in uploads if not path.exists()]
    if missing:
        print(f"✗ Latest artifacts missing: {', '.join(missing)}")
        print("  Run: python3 wordpress/generate_latest.py first")
        return None
    remote_root = "~/www/gravelgodcycling.com/public_html"
    try:
        subprocess.run(
            ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
             f"mkdir -p {remote_root}/latest {remote_root}/feed"],
            check=True, capture_output=True, text=True, timeout=15,
        )
        for local, remote in uploads:
            subprocess.run(
                ["scp", "-i", str(SSH_KEY), "-P", port, str(local),
                 f"{user}@{host}:{remote_root}/{remote}"],
                check=True, capture_output=True, text=True, timeout=30,
            )
    except subprocess.CalledProcessError as exc:
        print(f"✗ Latest sync failed: {exc.stderr.strip()}")
        return None
    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded latest wire bundle: {wp_url}/latest/")
    return f"{wp_url}/latest/"


def sync_surge_check(surge_check_dir: str):
    """Upload the Surge Check page (index.html, its scripts, vendor/) to /surge-check/ on SiteGround via SSH+SCP.

    The page's shared CSS lives under /race/assets/ like the white paper's;
    those hashed files go up too. Run wordpress/generate_surge_check.py first.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    page_dir = Path(surge_check_dir)
    if not (page_dir / "index.html").exists():
        print(f"✗ Surge Check page not found: {page_dir}/index.html")
        print("  Run: python3 wordpress/generate_surge_check.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/surge-check"
    try:
        subprocess.run(
            ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}", f"mkdir -p {remote_base}/vendor"],
            check=True, capture_output=True, text=True, timeout=15,
        )
        files = [f for f in sorted(page_dir.rglob("*")) if f.is_file()]
        for f in files:
            rel = f.relative_to(page_dir).as_posix()
            subprocess.run(
                ["scp", "-i", str(SSH_KEY), "-P", port, str(f), f"{user}@{host}:{remote_base}/{rel}"],
                check=True, capture_output=True, text=True, timeout=60,
            )
    except subprocess.CalledProcessError as e:
        print(f"✗ Surge Check upload failed: {(e.stderr or '').strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading Surge Check page: {e}")
        return None

    assets_dir = page_dir.parent / "assets"
    remote_assets = "~/www/gravelgodcycling.com/public_html/race/assets"
    for pattern in ("gg-styles.*.css", "gg-scripts.*.js"):
        for asset in assets_dir.glob(pattern):
            try:
                subprocess.run(
                    ["scp", "-i", str(SSH_KEY), "-P", port, str(asset), f"{user}@{host}:{remote_assets}/{asset.name}"],
                    check=True, capture_output=True, text=True, timeout=30,
                )
            except subprocess.CalledProcessError as e:
                # The page's styles live in these files: without them it renders unstyled, so this fails the deploy.
                print(f"✗ Shared asset upload failed ({asset.name}): {(e.stderr or '').strip()}")
                return None

    try:
        subprocess.run(
            ["ssh", "-i", str(SSH_KEY), "-p", port, f"{user}@{host}",
             f"chmod 755 {remote_base} {remote_base}/vendor && find {remote_base} -type f -exec chmod 644 {{}} +"],
            check=True, capture_output=True, text=True, timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"⚠ Permission fix failed: {e}")

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded Surge Check ({len(files)} files): {wp_url}/surge-check/")
    return f"{wp_url}/surge-check/"


def sync_whitepaper(whitepaper_file: str):
    """Upload whitepaper-fueling.html to /fueling-methodology/index.html on SiteGround via SSH+SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    html_path = Path(whitepaper_file)
    if not html_path.exists():
        print(f"✗ White paper HTML not found: {html_path}")
        print("  Run: python3 wordpress/generate_whitepaper_fueling.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/fueling-methodology"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # Upload whitepaper-fueling.html as index.html
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(html_path),
                f"{user}@{host}:{remote_base}/index.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed for white paper page: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading white paper page: {e}")
        return None

    # Upload shared CSS/JS assets (white paper page references them via /race/assets/)
    assets_dir = html_path.parent / "assets"
    remote_assets = "~/www/gravelgodcycling.com/public_html/race/assets"
    for pattern in ("gg-styles.*.css", "gg-scripts.*.js"):
        for asset in assets_dir.glob(pattern):
            try:
                subprocess.run(
                    [
                        "scp", "-i", str(SSH_KEY), "-P", port,
                        str(asset),
                        f"{user}@{host}:{remote_assets}/{asset.name}",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            except subprocess.CalledProcessError as e:
                print(f"⚠ Asset upload skipped ({asset.name}): {e}")

    # Fix permissions
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"chmod 755 {remote_base} && chmod 644 {remote_base}/index.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"⚠ Permission fix failed: {e}")

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded white paper page: {wp_url}/fueling-methodology/")
    return f"{wp_url}/fueling-methodology/"


def sync_embed():
    """Upload embed widget files (JS, data JSON, demo) to /embed/ on SiteGround via SSH+SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    embed_dir = Path("web/embed")
    if not embed_dir.exists():
        print(f"✗ Embed directory not found: {embed_dir}")
        print("  Run: python3 scripts/generate_embed_widget.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/embed"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # Upload all embed files
    files = list(embed_dir.glob("*"))
    for fpath in files:
        if fpath.is_file():
            try:
                subprocess.run(
                    [
                        "scp", "-i", str(SSH_KEY), "-P", port,
                        str(fpath),
                        f"{user}@{host}:{remote_base}/{fpath.name}",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                print(f"✓ Uploaded embed: /embed/{fpath.name}")
            except subprocess.CalledProcessError as e:
                print(f"✗ SCP failed for {fpath.name}: {e.stderr.strip()}")
            except Exception as e:
                print(f"✗ Error uploading {fpath.name}: {e}")

    # Fix permissions
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"chmod 755 {remote_base} && chmod 644 {remote_base}/*",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError:
        pass

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Embed widget deployed: {wp_url}/embed/demo.html")
    return f"{wp_url}/embed/"


def sync_rss():
    """Upload RSS feed to /feed/ on SiteGround via SSH+SCP."""
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    feed_file = Path("web/feed/races.xml")
    if not feed_file.exists():
        print(f"✗ RSS feed not found: {feed_file}")
        print("  Run: python3 scripts/generate_rss_feed.py first")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/feed"

    # Create remote directory
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"mkdir -p {remote_base}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ Failed to create remote directory: {e.stderr.strip()}")
        return None

    # Upload RSS feed
    try:
        subprocess.run(
            [
                "scp", "-i", str(SSH_KEY), "-P", port,
                str(feed_file),
                f"{user}@{host}:{remote_base}/races.xml",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.CalledProcessError as e:
        print(f"✗ SCP failed for RSS feed: {e.stderr.strip()}")
        return None
    except Exception as e:
        print(f"✗ Error uploading RSS feed: {e}")
        return None

    # Fix permissions
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"chmod 755 {remote_base} && chmod 644 {remote_base}/races.xml",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError:
        pass

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ RSS feed deployed: {wp_url}/feed/races.xml")
    return f"{wp_url}/feed/races.xml"


def sync_llms_txt():
    """Regenerate then upload llms.txt, llms-full.txt, the llms-repo.txt
    AIOSEO-override copy, and the IndexNow key file to site root on
    SiteGround via SCP.

    Regenerating here (rather than trusting whatever's on disk) keeps the
    "Last generated" date in llms.txt at deploy time instead of going stale
    between manual `generate_llms_txt.py` runs.

    llms-repo.txt is a second copy of llms.txt's content uploaded under a
    filename AIOSEO doesn't touch. All in One SEO v4.9 writes its own
    physical llms.txt to this same webroot path on its own schedule,
    clobbering ours in a last-write-wins race — the .htaccess rule added by
    sync_redirects() (REDIRECT_BLOCK) rewrites public /llms.txt requests to
    /llms-repo.txt so our content wins regardless of which file was written
    most recently.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    try:
        subprocess.run(
            [sys.executable, "scripts/generate_llms_txt.py"],
            check=True, capture_output=True, text=True, timeout=150,
        )
        print("  Regenerated llms.txt + llms-full.txt")
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or e.stdout or "").strip()
        print(f"✗ llms.txt regeneration failed; refusing stale upload: {detail}")
        return False
    except Exception as e:
        print(f"✗ llms.txt regeneration failed; refusing stale upload: {e}")
        return False

    remote_base = "~/www/gravelgodcycling.com/public_html"
    uploaded = 0

    # /llms.txt is deliberately left chmod 444 on the server (see below) so
    # AIOSEO's daily physical-file regeneration fails instead of clobbering
    # our content — SiteGround's nginx serves existing static files directly,
    # so the .htaccess rewrite alone never gets consulted while a physical
    # llms.txt exists. Unlock it before our own upload.
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"chmod 644 {remote_base}/llms.txt 2>/dev/null || true; "
                f"mkdir -p {remote_base}/.well-known",
            ],
            check=False, capture_output=True, text=True, timeout=30,
        )
    except Exception as e:
        print(f"⚠ Could not pre-unlock llms.txt (continuing): {e}")

    # (local_filename, remote_filename) — llms-repo.txt is llms.txt's content
    # uploaded a second time under the AIOSEO-immune filename (see docstring).
    uploads = [("llms.txt", "llms.txt"), ("llms-full.txt", "llms-full.txt"), ("llms.txt", "llms-repo.txt"),
               ("llms-full.txt", "llms-full-repo.txt")]
    # RFC 9116 contact for security reports (sweep ALL-09). Ships with the
    # llms files because Publish Site already runs --sync-llms-txt.
    uploads.append((".well-known/security.txt", ".well-known/security.txt"))
    filenames = [remote for _, remote in uploads]
    try:
        import indexnow_ping
        key_filename = f"{indexnow_ping.INDEXNOW_KEY}.txt"
        key_path = Path("web") / key_filename
        if key_path.exists():
            uploads.append((key_filename, key_filename))
            filenames.append(key_filename)
        else:
            print(f"⚠ IndexNow key file not found, skipping: {key_path}")
    except Exception as e:
        print(f"⚠ Could not resolve IndexNow key filename, skipping: {e}")

    failed_uploads = []
    for local_filename, remote_filename in uploads:
        local_path = Path("web") / local_filename
        if not local_path.exists():
            print(f"✗ {local_filename} not found: {local_path}")
            if local_filename in ("llms.txt", "llms-full.txt"):
                print(f"  Run: python3 scripts/generate_llms_txt.py first")
            failed_uploads.append(remote_filename)
            continue

        try:
            subprocess.run(
                [
                    "scp", "-i", str(SSH_KEY), "-P", port,
                    str(local_path),
                    f"{user}@{host}:{remote_base}/{remote_filename}",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            uploaded += 1
        except subprocess.CalledProcessError as e:
            print(f"✗ SCP failed for {remote_filename}: {e.stderr.strip()}")
            failed_uploads.append(remote_filename)
        except Exception as e:
            print(f"✗ Error uploading {remote_filename}: {e}")
            failed_uploads.append(remote_filename)

    required_uploads = {"llms.txt", "llms-full.txt", "llms-repo.txt", "llms-full-repo.txt",
                        ".well-known/security.txt"}
    required_failures = required_uploads.intersection(failed_uploads)
    if required_failures:
        print("✗ Required uploads failed: "
              + ", ".join(sorted(required_failures)))
        return False

    # Fix permissions (only the files this function targets, not the whole
    # root). llms.txt is then RE-LOCKED to 444: AIOSEO regenerates its own
    # physical llms.txt daily and nginx serves physical files before Apache
    # ever consults the .htaccess rewrite — read-only is what actually makes
    # our content durable. The pre-unlock above pairs with this.
    remote_targets = " ".join(f"{remote_base}/{f}" for f in filenames)
    try:
        subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY), "-p", port,
                f"{user}@{host}",
                f"chmod 644 {remote_targets} 2>/dev/null; "
                f"chmod 444 {remote_base}/llms.txt 2>/dev/null",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError:
        pass

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded {uploaded} text files to {wp_url}/")
    return f"{wp_url}/llms.txt"


def sync_markdown(markdown_dir: str, dry_run: bool = False, force_unlock: bool = False):
    """Upload markdown race profiles to /race/{slug}.md on SiteGround,
    atomically (see _atomic_tar_deploy): staged and verified on the server
    before anything live changes.

    Files are already named {slug}.md in markdown_dir, so they upload as flat
    files straight into the existing /race/ directory tree (alongside the
    {slug}/ page directories) — this is what makes them resolvable at
    https://gravelgodcycling.com/race/{slug}.md.

    Returns the list of uploaded .md URLs on success (for IndexNow pinging),
    True on a successful --dry-run (nothing was actually uploaded, so there's
    nothing to ping), or None on failure.
    """
    ssh = get_ssh_credentials()
    if not ssh:
        return None
    host, user, port = ssh

    md_path = Path(markdown_dir)
    if not md_path.exists():
        print(f"✗ Markdown directory not found: {md_path}")
        print("  Run: python3 scripts/generate_markdown_profiles.py first")
        return None

    md_files = sorted(md_path.glob("*.md"))
    if not md_files:
        print(f"✗ No .md files found in {md_path}")
        return None

    remote_base = "~/www/gravelgodcycling.com/public_html/race"

    # Stage only the .md files (not anything else that might live alongside
    # them in markdown_dir) into a fresh tempdir, same pattern as sync_pages.
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        for f in md_files:
            shutil.copy2(f, tmpdir / f.name)

        print(f"  Staging {len(md_files)} markdown profiles for atomic upload...")

        ok = _atomic_tar_deploy(
            host=host, user=user, port=port,
            local_root=tmpdir, remote_base=remote_base,
            kind="markdown", chmod_remote_base=False,
            dry_run=dry_run, force_unlock=force_unlock, verbose_label="markdown profiles",
        )

    if not ok:
        return None
    if dry_run:
        return True

    wp_url = os.environ.get("WP_URL", "https://gravelgodcycling.com")
    print(f"✓ Uploaded {len(md_files)} markdown profiles to {wp_url}/race/*.md")
    return [f"{wp_url}/race/{f.stem}.md" for f in md_files]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Push race pages or sync race index to WordPress"
    )
    parser.add_argument("--json", help="Path to landing page JSON")
    parser.add_argument(
        "--sync-index", action="store_true",
        help="Upload race-index.json to WP uploads via SCP"
    )
    parser.add_argument(
        "--index-file", default="web/race-index.json",
        help="Path to index file (default: web/race-index.json)"
    )
    parser.add_argument(
        "--sync-widget", action="store_true",
        help="Upload search widget HTML to WP uploads via SCP"
    )
    parser.add_argument(
        "--widget-file", default="web/gravel-race-search.html",
        help="Path to widget file (default: web/gravel-race-search.html)"
    )
    parser.add_argument(
        "--sync-training", action="store_true",
        help="Upload training-plans.js to WP uploads via SCP"
    )
    parser.add_argument(
        "--training-file", default="web/training-plans.js",
        help="Path to training plans JS (default: web/training-plans.js)"
    )
    parser.add_argument(
        "--sync-guide", action="store_true",
        help="Upload training guide (monolith) to /guide/ via SCP"
    )
    parser.add_argument(
        "--guide-dir", default="wordpress/output",
        help="Path to guide output directory (default: wordpress/output)"
    )
    parser.add_argument(
        "--sync-guide-cluster", action="store_true",
        help="Upload guide cluster pages (pillar + 8 chapters) to /guide/ via tar+ssh"
    )
    parser.add_argument(
        "--guide-cluster-dir", default="wordpress/output/guide",
        help="Path to guide cluster directory (default: wordpress/output/guide)"
    )
    parser.add_argument(
        "--sync-og", action="store_true",
        help="Upload OG images to /og/ via tar+ssh"
    )
    parser.add_argument(
        "--og-dir", default="wordpress/output/og",
        help="Path to OG image directory (default: wordpress/output/og)"
    )
    parser.add_argument(
        "--sync-tp", action="store_true",
        help="Upload TP-listing images (header + includes-grid) to /tp/ via tar+ssh"
    )
    parser.add_argument(
        "--tp-dir", default="wordpress/output/tp",
        help="Path to TP-listing image directory (default: wordpress/output/tp)"
    )
    parser.add_argument(
        "--sync-gravel-weekly", action="store_true",
        help="Upload Gravel Weekly latest page and dated issue archive"
    )
    parser.add_argument(
        "--gravel-weekly-file", default="wordpress/output/gravel-weekly.html",
        help="Path to Gravel Weekly latest HTML"
    )
    parser.add_argument(
        "--gravel-weekly-archive-dir", default="wordpress/output/gravel-weekly",
        help="Path to Gravel Weekly dated issue output"
    )
    parser.add_argument(
        "--sync-homepage", action="store_true",
        help="Upload homepage to /homepage/ via SCP"
    )
    parser.add_argument(
        "--homepage-file", default="wordpress/output/homepage.html",
        help="Path to homepage HTML (default: wordpress/output/homepage.html)"
    )
    parser.add_argument(
        "--sync-about", action="store_true",
        help="Upload about page to /about/ via SCP"
    )
    parser.add_argument(
        "--about-file", default="wordpress/output/about.html",
        help="Path to about page HTML (default: wordpress/output/about.html)"
    )
    parser.add_argument(
        "--sync-athletes", action="store_true",
        help="Upload the /athletes/ page and its media (built from the private receipts ledger). "
             "Not part of --deploy-all: it refuses synthetic or unwritten-copy builds"
    )
    parser.add_argument(
        "--athletes-file", default="wordpress/output/athletes.html",
        help="Path to athletes page HTML (default: wordpress/output/athletes.html)"
    )
    parser.add_argument(
        "--sync-coaching", action="store_true",
        help="Upload coaching page to /coaching/ via SCP"
    )
    parser.add_argument(
        "--coaching-file", default="wordpress/output/coaching.html",
        help="Path to coaching page HTML (default: wordpress/output/coaching.html)"
    )
    parser.add_argument(
        "--sync-season-review", action="store_true",
        help="Upload season review questionnaire(s) to /coaching/season-review/"
    )
    parser.add_argument(
        "--season-review-variants", default="athlete",
        help="Comma-separated variant slugs to upload (default: athlete; e.g. exit for /coaching/exit/)"
    )
    parser.add_argument(
        "--sync-plan-intake", action="store_true",
        help="Upload the two-step questionnaire's step 2 to /training-plans/details/ via SCP"
    )
    parser.add_argument(
        "--sync-season-plan", action="store_true",
        help="Upload the Season Plan intake to /season-plan/ via SCP"
    )
    parser.add_argument(
        "--sync-coaching-apply", action="store_true",
        help="Upload coaching apply page to /coaching/apply/ via SCP"
    )
    parser.add_argument(
        "--coaching-apply-file", default="wordpress/output/coaching-apply.html",
        help="Path to coaching apply HTML (default: wordpress/output/coaching-apply.html)"
    )
    parser.add_argument(
        "--sync-consulting", action="store_true",
        help="Upload consulting page to /consulting/ via SCP"
    )
    parser.add_argument(
        "--consulting-file", default="wordpress/output/consulting.html",
        help="Path to consulting page HTML (default: wordpress/output/consulting.html)"
    )
    parser.add_argument(
        "--sync-consult-intake", action="store_true",
        help="Upload consulting intake page to /consulting/intake/ via SCP"
    )
    parser.add_argument(
        "--consult-intake-file", default="wordpress/output/consult-intake.html",
        help="Path to consulting intake HTML (default: wordpress/output/consult-intake.html)"
    )
    parser.add_argument(
        "--sync-legal", action="store_true",
        help="Upload legal pages (privacy, terms, cookies) via SCP"
    )
    parser.add_argument(
        "--sync-consent", action="store_true",
        help="Upload cookie consent mu-plugin to WordPress"
    )
    parser.add_argument(
        "--sync-insights", action="store_true",
        help="Upload insights page to /insights/ via SCP"
    )
    parser.add_argument(
        "--insights-file", default="wordpress/output/insights.html",
        help="Path to insights page HTML (default: wordpress/output/insights.html)"
    )
    parser.add_argument(
        "--sync-latest", action="store_true",
        help="Upload /latest/, /feed/latest.xml, and /race-intel.json via SCP"
    )
    parser.add_argument(
        "--latest-file", default="wordpress/output/latest/index.html",
        help="Path to latest page HTML (default: wordpress/output/latest/index.html)"
    )
    parser.add_argument(
        "--sync-surge-check", action="store_true",
        help="Upload the Surge Check page to /surge-check/ via SCP"
    )
    parser.add_argument(
        "--surge-check-dir", default="wordpress/output/surge-check",
        help="Path to the generated Surge Check folder (default: wordpress/output/surge-check)"
    )
    parser.add_argument(
        "--sync-whitepaper", action="store_true",
        help="Upload white paper page to /fueling-methodology/ via SCP"
    )
    parser.add_argument(
        "--whitepaper-file", default="wordpress/output/whitepaper-fueling.html",
        help="Path to white paper HTML (default: wordpress/output/whitepaper-fueling.html)"
    )
    parser.add_argument(
        "--sync-training-plans", action="store_true",
        help="Upload training plans page to /products/training-plans/ via SCP"
    )
    parser.add_argument(
        "--training-plans-file", default="wordpress/output/training-plans/index.html",
        help="Path to training plans page HTML (default: wordpress/output/training-plans/index.html)"
    )
    parser.add_argument(
        "--sync-success", action="store_true",
        help="Upload success pages (training-plans/success, coaching/welcome, consulting/confirmed)"
    )
    parser.add_argument(
        "--success-dir", default="wordpress/output",
        help="Path to success pages output directory (default: wordpress/output)"
    )
    parser.add_argument(
        "--sync-pages", action="store_true",
        help="Upload race pages to /race/ via tar+ssh (with correct permissions)"
    )
    parser.add_argument(
        "--pages-dir", default="wordpress/output",
        help="Path to race pages directory (default: wordpress/output)"
    )
    parser.add_argument(
        "--sync-sitemap", action="store_true",
        help="Deploy race-sitemap.xml + sitemap index to server"
    )
    parser.add_argument(
        "--sync-favicons", action="store_true",
        help="Deploy favicon.ico/PNGs + gg-logo.svg to the public_html root"
    )
    parser.add_argument(
        "--favicon-dir", default="web",
        help="Path to favicon source files (default: web)"
    )
    parser.add_argument(
        "--sync-redirects", action="store_true",
        help="Deploy redirect rules to .htaccess"
    )
    parser.add_argument(
        "--check-retired-races", action="store_true",
        help="Fail if the server serves a page for a race not in race-data/ "
             "that no redirect catches (read-only)"
    )
    parser.add_argument(
        "--sync-noindex", action="store_true",
        help="Deploy noindex mu-plugin to wp-content/mu-plugins/"
    )
    parser.add_argument(
        "--sync-headings", action="store_true",
        help="Deploy H1 normalizer mu-plugin to wp-content/mu-plugins/"
    )
    parser.add_argument(
        "--sync-ctas", action="store_true",
        help="Deploy race CTA mu-plugin to wp-content/mu-plugins/"
    )
    parser.add_argument(
        "--sync-training-form", action="store_true",
        help="Deploy training-form mu-plugin (questionnaire JS loader) to wp-content/mu-plugins/"
    )
    parser.add_argument(
        "--sync-ga4", action="store_true",
        help="Deploy GA4 analytics mu-plugin to wp-content/mu-plugins/"
    )
    parser.add_argument(
        "--sync-newsletter-report", action="store_true",
        help="Deploy the private newsletter report and tracked welcome links"
    )
    parser.add_argument(
        "--sync-header", action="store_true",
        help="Deploy shared header mu-plugin to wp-content/mu-plugins/"
    )
    parser.add_argument(
        "--sync-photos", action="store_true",
        help="Upload race photos to /race-photos/ via tar+ssh"
    )
    parser.add_argument(
        "--photos-dir", default="race-photos",
        help="Path to race photos directory (default: race-photos)"
    )
    parser.add_argument(
        "--sync-prep-kits", action="store_true",
        help="Upload prep kit pages to /race/{slug}/prep-kit/ via tar+ssh"
    )
    parser.add_argument(
        "--no-prep-kit-gate", action="store_true",
        help="Escape hatch (#122): ship race pages even when their prep kits are "
             "missing or not synced. Default: --sync-pages refuses to push if any "
             "race page's /prep-kit/ would 404, and auto-adds --sync-prep-kits"
    )
    parser.add_argument(
        "--no-markdown-gate", action="store_true",
        help="Escape hatch: ship race pages even when their Markdown mirrors are "
             "missing or not synced. Default: --sync-pages refuses to push if any "
             "race page's /race/{slug}.md would 404, and auto-adds --sync-markdown"
    )
    parser.add_argument(
        "--sync-plan-pages", action="store_true",
        help="Upload training-plan pages to /race/{slug}/training-plan/ via tar+ssh"
    )
    parser.add_argument(
        "--prep-kit-dir", default="wordpress/output/prep-kit",
        help="Path to prep kit directory (default: wordpress/output/prep-kit)"
    )
    parser.add_argument(
        "--plan-dir", default="wordpress/output/training-plan",
        help="Path to training-plan pages dir (default: wordpress/output/training-plan)"
    )
    parser.add_argument(
        "--sync-tire-pages", action="store_true",
        help="Deploy /tire/ review+comparison pages from --tire-pages-dir (fresh staging) with remote reconcile")
    parser.add_argument(
        "--tire-pages-dir", default=None,
        help="Fresh staging dir of {slug}/index.html trees for --sync-tire-pages")
    parser.add_argument(
        "--sync-tire-guides", action="store_true",
        help="Upload tire guide pages to /race/{slug}/tires/ via tar+ssh"
    )
    parser.add_argument(
        "--tire-guide-dir", default="wordpress/output/tires",
        help="Path to tire guide directory (default: wordpress/output/tires)"
    )
    parser.add_argument(
        "--sync-series", action="store_true",
        help="Upload series hub pages to /race/series/{slug}/ via tar+ssh"
    )
    parser.add_argument(
        "--series-dir", default="wordpress/output/race/series",
        help="Path to series hub directory (default: wordpress/output/race/series)"
    )
    parser.add_argument(
        "--sync-blog", action="store_true",
        help="Upload blog preview pages to /blog/{slug}/ via tar+ssh"
    )
    parser.add_argument(
        "--blog-dir", default="wordpress/output/blog",
        help="Path to blog directory (default: wordpress/output/blog)"
    )
    parser.add_argument(
        "--sync-blog-index", action="store_true",
        help="Upload blog index page + JSON to /blog/ via SCP"
    )
    parser.add_argument(
        "--blog-index-page", default="wordpress/output/blog-index.html",
        help="Path to blog index HTML (default: wordpress/output/blog-index.html)"
    )
    parser.add_argument(
        "--blog-index-json", default="web/blog-index.json",
        help="Path to blog index JSON (default: web/blog-index.json)"
    )
    parser.add_argument(
        "--sync-courses", action="store_true",
        help="Upload course pages to /course/ via tar+ssh"
    )
    parser.add_argument(
        "--course-dir", default="wordpress/output/course",
        help="Path to course output directory (default: wordpress/output/course)"
    )
    parser.add_argument(
        "--sync-embed", action="store_true",
        help="Upload embed widget files (JS, data JSON, demo) to /embed/"
    )
    parser.add_argument(
        "--sync-rss", action="store_true",
        help="Upload RSS feed to /feed/"
    )
    parser.add_argument(
        "--sync-llms-txt", action="store_true",
        help="Upload llms.txt + llms-full.txt to site root"
    )
    parser.add_argument(
        "--sync-markdown", action="store_true",
        help="Upload markdown race profiles to /race/{slug}.md via tar+ssh"
    )
    parser.add_argument(
        "--markdown-dir", default="web/markdown",
        help="Path to markdown profiles directory (default: web/markdown)"
    )
    parser.add_argument(
        "--ping-indexnow", action="store_true",
        help="After a successful --sync-markdown, POST the synced .md URLs to IndexNow "
             "(never fails the deploy — a ping failure only prints a warning)"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Global: nothing touches the server. --sync-pages/--sync-prep-kits/"
             "--sync-markdown print what would be staged and moved; every other "
             "--sync-*/--purge-cache/--json flag in the same invocation is skipped "
             "with a printed notice instead of running for real (--ping-indexnow is "
             "also skipped, since --sync-markdown never actually uploaded anything)"
    )
    parser.add_argument(
        "--force-unlock", action="store_true",
        help="For --sync-pages/--sync-prep-kits/--sync-markdown: if the remote deploy "
             "lock (~/deploy-staging/.lock) is held but looks stale (older than 30 "
             "minutes — almost certainly a crashed previous run), clear it and proceed "
             "instead of refusing"
    )
    parser.add_argument(
        "--sync-meta-descriptions", action="store_true",
        help="Deploy meta description mu-plugin + JSON data to WordPress"
    )
    parser.add_argument(
        "--sync-ab", action="store_true",
        help="Deploy A/B test assets (JS, config, mu-plugin) to /ab/"
    )
    parser.add_argument(
        "--sync-mission-control", action="store_true",
        help="Upload mission control dashboard to /mission-control/ via SCP"
    )
    parser.add_argument(
        "--mission-control-file",
        default="wordpress/output/mission-control/index.html",
        help="Path to mission control HTML (default: wordpress/output/mission-control/index.html)"
    )
    parser.add_argument(
        "--purge-cache", action="store_true",
        help="Purge all SiteGround caches (static, dynamic, memcached, opcache)"
    )
    parser.add_argument(
        "--deploy-content", action="store_true",
        help="Shortcut: --sync-pages --sync-index --sync-widget --purge-cache"
    )
    parser.add_argument(
        "--deploy-all", action="store_true",
        help="Shortcut: all --sync-* flags + --purge-cache"
    )
    args = parser.parse_args()

    # Expand composite flags
    if args.deploy_content:
        args.sync_pages = True
        args.sync_index = True
        args.sync_widget = True
        args.sync_llms_txt = True
        args.sync_markdown = True
        # preflight --deploy regenerates the sitemap right before this; ship it
        # (it was --deploy-all only, so the live sitemap went stale).
        args.sync_sitemap = True
        args.purge_cache = True
    if args.deploy_all:
        args.sync_pages = True
        args.sync_index = True
        args.sync_widget = True
        args.sync_og = True
        args.sync_tp = True
        args.sync_homepage = True
        args.sync_gravel_weekly = True
        args.sync_about = True
        args.sync_coaching = True
        args.sync_coaching_apply = True
        args.sync_consulting = True
        args.sync_consult_intake = True
        args.sync_training_plans = True
        args.sync_success = True
        args.sync_sitemap = True
        args.sync_favicons = True
        args.sync_redirects = True
        args.sync_noindex = True
        args.sync_headings = True
        args.sync_ctas = True
        args.sync_training_form = True
        args.sync_ga4 = True
        args.sync_newsletter_report = True
        args.sync_prep_kits = True
        args.sync_tire_guides = True
        args.sync_series = True
        args.sync_blog = True
        args.sync_blog_index = True
        args.sync_photos = True
        args.sync_ab = True
        args.sync_header = True
        args.sync_courses = True
        args.sync_meta_descriptions = True
        args.sync_insights = True
        args.sync_whitepaper = True
        args.sync_embed = True
        args.sync_rss = True
        args.sync_llms_txt = True
        args.sync_markdown = True
        args.sync_guide_cluster = True
        args.sync_legal = True
        args.sync_consent = True
        args.purge_cache = True

    # --dry-run must be globally safe: NOTHING remote runs. sync_pages/
    # sync_prep_kits/sync_markdown understand --dry-run directly (they
    # print the atomic-upload staging preview and touch nothing). Every
    # other --sync-*/--purge-cache/--json flag in this file still hits the
    # server for real, so a combined invocation like
    # `--deploy-content --dry-run` would otherwise silently push part of
    # the deploy for real. Skip them all here instead, with a printed
    # notice, rather than run them. --ping-indexnow is left alone — it
    # already has its own --dry-run check right where it's dispatched
    # below (it has nothing to ping in dry-run mode anyway).
    _DRY_RUN_AWARE_SYNCS = {"sync_pages", "sync_prep_kits", "sync_markdown"}
    if args.dry_run:
        _dry_run_skipped = []
        for _attr in vars(args):
            if (_attr.startswith("sync_") and _attr not in _DRY_RUN_AWARE_SYNCS
                    and _attr != "ping_indexnow" and getattr(args, _attr) is True):
                setattr(args, _attr, False)
                _dry_run_skipped.append("--" + _attr.replace("_", "-"))
        if args.purge_cache:
            args.purge_cache = False
            _dry_run_skipped.append("--purge-cache")
        if args.check_retired_races:
            args.check_retired_races = False
            _dry_run_skipped.append("--check-retired-races")
        if args.json:
            _dry_run_skipped.append(f"--json {args.json}")
            args.json = None
        if _dry_run_skipped:
            print(f"⚠ --dry-run: skipping (would touch the server for real): "
                  f"{', '.join(_dry_run_skipped)}")

    has_action = any([args.json, args.sync_index, args.sync_widget, args.sync_training,
                      args.sync_guide, args.sync_guide_cluster,
                      args.sync_og, args.sync_tp, args.sync_homepage, args.sync_gravel_weekly, args.sync_about,
                      args.sync_athletes, args.sync_coaching, args.sync_coaching_apply, args.sync_season_review,
                      args.sync_season_plan, args.sync_plan_intake,
                      args.sync_consulting,
                      args.sync_consult_intake,
                      args.sync_training_plans, args.sync_success, args.sync_pages,
                      args.sync_sitemap, args.sync_favicons, args.sync_redirects,
                      args.sync_noindex, args.sync_headings, args.sync_ctas, args.sync_training_form, args.sync_ga4, args.sync_newsletter_report, args.sync_header, args.sync_prep_kits, args.sync_plan_pages, args.sync_tire_guides,
                      args.sync_series, args.sync_blog,
                      args.sync_blog_index, args.sync_photos, args.sync_ab, args.sync_courses,
                      args.sync_meta_descriptions, args.sync_mission_control,
                      args.sync_insights, args.sync_whitepaper, args.sync_surge_check, args.sync_embed, args.sync_rss,
                      args.sync_llms_txt, args.sync_markdown, args.ping_indexnow,
                      args.sync_legal, args.sync_consent, args.sync_tire_pages,
                      args.sync_latest, args.purge_cache, args.check_retired_races])
    if not has_action:
        parser.error("Provide a sync flag (--sync-pages, --sync-index, etc.), --deploy-content, or --deploy-all")

    # Prep-kit gate (#122): decided BEFORE any sync runs so a refusal pushes nothing.
    apply_prep_kit_gate(args)
    apply_markdown_gate(args)

    # Any sync returning falsy marks the whole run failed — a deploy that
    # half-happens must exit non-zero so CI cannot report silent success.
    _failures: list = []

    def _run(name, fn, *fn_args):
        # Falsy (False OR None) = failure: several sync_* functions return
        # None on failure paths (sol-caught: sync_consent, sync_markdown) —
        # `is False` alone let those report silent success.
        if not fn(*fn_args):
            _failures.append(name)

    if args.json:
        _run("json", push_to_wordpress, args.json)
    if args.sync_index:
        _run("sync-index", sync_index, args.index_file)
    if args.sync_widget:
        _run("sync-widget", sync_widget, args.widget_file)
    if args.sync_training:
        _run("sync-training", sync_training, args.training_file)
    if args.sync_guide:
        _run("sync-guide", sync_guide, args.guide_dir)
    if args.sync_guide_cluster:
        _run("sync-guide-cluster", sync_guide_cluster, args.guide_cluster_dir)
    if args.sync_og:
        _run("sync-og", sync_og, args.og_dir)
    if args.sync_tp:
        _run("sync-tp", sync_tp, args.tp_dir)
    if args.sync_homepage:
        _run("sync-homepage", sync_homepage, args.homepage_file)
    if args.sync_gravel_weekly:
        _run("sync-gravel-weekly", sync_gravel_weekly, args.gravel_weekly_file, args.gravel_weekly_archive_dir)
    if args.sync_about:
        _run("sync-about", sync_about, args.about_file)
    if args.sync_athletes:
        _run("sync-athletes", sync_athletes, args.athletes_file)
    if args.sync_coaching:
        _run("sync-coaching", sync_coaching, args.coaching_file)
    if args.sync_season_review:
        _run("sync-season-review", sync_season_review, args.season_review_variants)
    if args.sync_season_plan:
        _run("sync-season-plan", sync_season_plan)
    if args.sync_plan_intake:
        _run("sync-plan-intake", sync_plan_intake)

    if args.sync_coaching_apply:
        _run("sync-coaching-apply", sync_coaching_apply, args.coaching_apply_file)
    if args.sync_consulting:
        _run("sync-consulting", sync_consulting, args.consulting_file)
    if args.sync_consult_intake:
        _run("sync-consult-intake", sync_consult_intake, args.consult_intake_file)
    if args.sync_legal:
        _run("sync-legal", sync_legal, "wordpress/output")
    if args.sync_consent:
        _run("sync-consent", sync_consent)
    if args.sync_training_plans:
        _run("sync-training-plans", sync_training_plans, args.training_plans_file)
    if args.sync_success:
        _run("sync-success", sync_success, args.success_dir)
    if args.sync_pages:
        _run("sync-pages", sync_pages, args.pages_dir, args.dry_run, args.force_unlock)
    if args.sync_sitemap:
        _run("sync-sitemap", sync_sitemap)
    if args.sync_favicons:
        _run("sync-favicons", sync_favicons, args.favicon_dir)
    if args.sync_redirects:
        _run("sync-redirects", sync_redirects)
    if args.check_retired_races:
        _run("check-retired-races", check_retired_races)
    if args.sync_noindex:
        _run("sync-noindex", sync_noindex)
    if args.sync_headings:
        _run("sync-headings", sync_headings)
    if args.sync_ctas:
        _run("sync-ctas", sync_ctas)
    if args.sync_training_form:
        _run("sync-training-form", sync_training_form)
    if args.sync_ga4:
        _run("sync-ga4", sync_ga4)
    if args.sync_newsletter_report:
        _run("sync-newsletter-report", sync_newsletter_report)
    if args.sync_header:
        _run("sync-header", sync_header)
    if args.sync_photos:
        _run("sync-photos", sync_photos, args.photos_dir)
    if args.sync_prep_kits:
        _run("sync-prep-kits", sync_prep_kits, args.prep_kit_dir, args.dry_run, args.force_unlock)
    if args.sync_plan_pages:
        _run("sync-plan-pages", sync_plan_pages, args.plan_dir)
    if args.sync_tire_guides:
        _run("sync-tire-guides", sync_tire_guides, args.tire_guide_dir)
    if args.sync_tire_pages:
        if not args.tire_pages_dir:
            print("✗ --sync-tire-pages requires --tire-pages-dir (fresh staging tree)")
        else:
            _run("sync-tire-pages", sync_tire_pages, args.tire_pages_dir)
    if args.sync_series:
        _run("sync-series", sync_series, args.series_dir)
    if args.sync_blog:
        _run("sync-blog", sync_blog, args.blog_dir)
    if args.sync_blog_index:
        _run("sync-blog-index", sync_blog_index, args.blog_index_page, args.blog_index_json)
    if args.sync_ab:
        _run("sync-ab", sync_ab)
    if args.sync_meta_descriptions:
        _run("sync-meta-descriptions", sync_meta_descriptions)
    if args.sync_courses:
        _run("sync-courses", sync_courses, args.course_dir)
    if args.sync_mission_control:
        _run("sync-mission-control", sync_mission_control, args.mission_control_file)
    if args.sync_insights:
        _run("sync-insights", sync_insights, args.insights_file)
    if args.sync_latest:
        _run("sync-latest", sync_latest, args.latest_file)
    if args.sync_whitepaper:
        _run("sync-whitepaper", sync_whitepaper, args.whitepaper_file)
    if args.sync_surge_check:
        _run("sync-surge-check", sync_surge_check, args.surge_check_dir)
    if args.sync_embed:
        _run("sync-embed", sync_embed)
    if args.sync_rss:
        _run("sync-rss", sync_rss)
    if args.sync_llms_txt:
        _run("sync-llms-txt", sync_llms_txt)
    synced_markdown_urls = None
    if args.sync_markdown:
        synced_markdown_urls = sync_markdown(args.markdown_dir, args.dry_run, args.force_unlock)
        if not synced_markdown_urls:
            _failures.append("sync-markdown")
    if args.ping_indexnow:
        if args.dry_run:
            print("⚠ --ping-indexnow skipped (--dry-run: nothing was actually synced)")
        elif synced_markdown_urls:
            try:
                import indexnow_ping
                indexnow_ping.ping(synced_markdown_urls)
            except Exception as e:
                print(f"⚠ IndexNow ping failed (non-fatal): {e}")
        else:
            print("⚠ --ping-indexnow had no synced URLs to ping (did --sync-markdown succeed?)")
    if args.purge_cache:
        _run("purge-cache", purge_cache)

    # sync_pages/sync_prep_kits/sync_markdown share one multiplexed ssh
    # connection across this whole run instead of closing it after each one
    # (see _ssh_multiplex_opts) — close it exactly once, here, at the end.
    _close_shared_ssh_connection_if_used()

    if _failures:
        print(f"\n✗ DEPLOY FAILED — {len(_failures)} step(s): {', '.join(_failures)}")
        sys.exit(1)
