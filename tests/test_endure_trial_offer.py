"""Subscription terms stay separate from the existing purchased-product ladder."""
import importlib.util
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "wordpress/endure_offer.py"
spec = importlib.util.spec_from_file_location("endure_offer", MODULE)
offer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(offer)

def test_signup_has_source_campaign_and_no_entitlement_bypass():
    url = urlparse(offer.SIGNUP_URL)
    assert url.scheme == "https" and url.netloc == "endurelabs.app"
    assert url.path == "/sign-up"
    query = parse_qs(url.query)
    assert query["utm_campaign"] == ["endure_plan"]
    assert query["utm_medium"] == ["site-footer"]
    assert query["source"] == ["ggc"]
    assert query["intent"] == ["training"]
    assert query["interval"] == ["year"]
    assert set(query) == {"source", "intent", "interval", "utm_source", "utm_medium", "utm_campaign", "utm_content"}


def test_footer_signup_anchor_emits_r1_ga4_attributes():
    text = offer.get_endure_offer_html()
    assert 'data-ga="endure_plan_click"' in text
    assert 'data-ga-surface="site-footer"' in text
    assert 'data-ga-discipline="gravel"' in text
    assert "endure_trial_click" not in text

def test_offer_discloses_card_conversion_cancellation_and_eligibility():
    text = offer.get_endure_offer_html()
    for disclosure in ["Card required.", "bills automatically unless you cancel", "Cancel online", "eligible new subscribers", "https://endurelabs.app/help"]:
        assert disclosure in text
    assert 'aria-label="Endure training app"' in text
    assert "min-height:44px" in text
    assert "focus-visible" in text
    assert "&amp;utm_medium" in text

def test_generators_emit_offer_without_replacing_purchased_product_links():
    import sys
    sys.path.insert(0, str(ROOT / "wordpress"))
    from shared_footer import get_mega_footer_html
    footer = get_mega_footer_html()
    assert footer.count('class="endure-trial-offer"') == 1
    assert "Custom Training Plans" in footer
    assert "Coaching" in footer


def test_legacy_cms_footer_has_readable_colors_without_design_token_variables():
    text = offer.get_endure_offer_html()
    # The live Elementor footer predates the shared --gg-color-* token sheet.
    assert "color:var(--gg-color-tan,#d4c5b9)" in text
    assert "background:var(--gg-color-dark-brown,#3a2e25)" in text
    assert ".endure-trial-offer h4 {color:inherit;" in text
    assert ".endure-trial-offer nav {color:inherit;" in text


def test_standard_trial_length_matches_endure_card_trial_policy():
    text = offer.get_endure_offer_html()
    assert "Try Endure for 14 days" in text
    assert "14 days free. Card required." in text
    assert "7 days free" not in text


def test_footer_links_free_race_guides_and_second_opinion_wedges():
    text = offer.get_endure_offer_html()
    assert "https://endurelabs.app/race-guides?" in text
    assert "https://endurelabs.app/second-opinion?" in text
    assert offer.endure_race_guide_url("unbound-200").startswith(
        "https://endurelabs.app/race-guides/unbound-200?"
    )
    assert offer.endure_race_guide_url("").startswith(
        "https://endurelabs.app/race-guides?"
    )
