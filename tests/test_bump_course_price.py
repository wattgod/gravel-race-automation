import json
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bump_course_price as bcp


def _seed_repo(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    (repo / "data" / "courses" / "gravel-hydration-mastery").mkdir(parents=True)
    (repo / "data" / "courses" / "gravel-hydration-mastery" / "course.json").write_text(
        json.dumps(
            {
                "id": "gravel-hydration-mastery",
                "title": "Gravel Hydration Mastery",
                "price_usd": 19,
                "stripe_price_id": "price_old_19",
                "stripe_payment_link": "https://buy.stripe.com/old19",
                "meta_description": "8 interactive lessons for $19.",
                "status": "active",
            }
        ),
        encoding="utf-8",
    )
    (repo / "data" / "stripe-course-products.json").write_text(
        json.dumps(
            {
                "products": [{"id": "prod_UgF2MMiWRvJWdQ", "name": "Gravel Hydration Mastery"}],
                "prices": [{"id": "price_old_19", "course_id": "gravel-hydration-mastery", "amount": 1900}],
                "payment_links": [
                    {
                        "id": "plink_old_19",
                        "url": "https://buy.stripe.com/old19",
                        "course_id": "gravel-hydration-mastery",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    brand_sites = tmp_path / "brand_sites"
    page = brand_sites / "content" / "gravelgod" / "pages" / "course" / "gravel-hydration-mastery" / "index.html"
    page.parent.mkdir(parents=True)
    page.write_text(
        '<meta property="product:price:amount" content="19"><div class="gg-course-hero-price">$19</div>'
        '<a href="https://buy.stripe.com/old19">ENROLL FOR $19</a>',
        encoding="utf-8",
    )
    return repo, brand_sites


def test_bump_retires_old_records_and_patches_course_and_html(tmp_path: Path):
    repo, brand_sites = _seed_repo(tmp_path)
    res = bcp.apply_course_price_bump(
        repo_root=repo,
        course_id="gravel-hydration-mastery",
        new_price_usd=49,
        new_price_id="price_new_49",
        new_payment_link_url="https://buy.stripe.com/new49",
        new_payment_link_id="plink_new_49",
        brand_sites_dir=brand_sites,
        today="2026-12-14",
        dry_run=False,
    )
    assert res["new_price_usd"] == 49
    assert len(res["patched_html_files"]) == 1

    course = json.loads((repo / "data" / "courses" / "gravel-hydration-mastery" / "course.json").read_text())
    assert course["price_usd"] == 49
    assert course["stripe_price_id"] == "price_new_49"
    assert course["stripe_payment_link"] == "https://buy.stripe.com/new49"
    assert "$49" in course["meta_description"]

    manifest = json.loads((repo / "data" / "stripe-course-products.json").read_text())
    old_p = [p for p in manifest["prices"] if p["id"] == "price_old_19"][0]
    assert old_p["retired"] == "2026-12-14"
    assert any(p["id"] == "price_new_49" and p["amount"] == 4900 for p in manifest["prices"])

    html = (brand_sites / "content" / "gravelgod" / "pages" / "course" / "gravel-hydration-mastery" / "index.html").read_text()
    assert 'content="49"' in html
    assert ">$49<" in html
    assert "https://buy.stripe.com/new49" in html
    assert "old19" not in html


def test_refuses_test_stripe_key_by_default():
    with pytest.raises(ValueError, match="sk_test_"):
        bcp.create_stripe_price_and_link(
            api_key="sk_test_fake123",
            product_id="prod_1",
            course_id="gravel-hydration-mastery",
            course_title="Gravel Hydration Mastery",
            price_usd=49,
        )


def test_dry_run_leaves_files_untouched(tmp_path: Path):
    repo, brand_sites = _seed_repo(tmp_path)
    res = bcp.apply_course_price_bump(
        repo_root=repo,
        course_id="gravel-hydration-mastery",
        new_price_usd=49,
        new_price_id="price_dry",
        new_payment_link_url="https://buy.stripe.com/dry",
        brand_sites_dir=brand_sites,
        dry_run=True,
    )
    assert res["dry_run"] is True
    course = json.loads((repo / "data" / "courses" / "gravel-hydration-mastery" / "course.json").read_text())
    assert course["price_usd"] == 19
