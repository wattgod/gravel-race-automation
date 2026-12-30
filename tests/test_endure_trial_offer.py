"""Subscription terms stay separate from the existing purchased-product ladder."""
import importlib.util
import re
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

def test_offer_says_no_card_no_charge_and_who_it_is_for():
    text = offer.get_endure_offer_html()
    for disclosure in ["No card required.", "Nothing is charged when the trial ends unless you choose a plan.", "For new Endure accounts.", "https://endurelabs.app/help"]:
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


def test_standard_trial_length_matches_endure_trial_policy():
    text = offer.get_endure_offer_html()
    assert "Try Endure for 14 days" in text
    assert "14 days free. No card required." in text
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


# The old card trial, in any wording. Since 2026-12-26 a new self-paid Endure
# account gets 14 days with no card (wattgod/endurelabs docs/PRICING.md).
OLD_CARD_TRIAL = re.compile(
    r"(?<!no )card required|\(card required\)|bills automatically|unless you cancel"
    r"|avoid a charge|before (?:the |your )?trial ends|7 days free|Endure for 7 days",
    re.I,
)
# Only text about the offer counts, never race prose ("time trial", "credit card required").
OFFER = re.compile(r"free trial|full-access trial|days free|endure labs|endurelabs|try endure", re.I)


def test_no_page_source_describes_the_old_card_trial():
    found = []
    for folder in ("scripts", "wordpress", "web"):
        for path in sorted((ROOT / folder).rglob("*")):
            if path.suffix not in {".py", ".html", ".js"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for m in OLD_CARD_TRIAL.finditer(text):
                if OFFER.search(text[max(0, m.start() - 200):m.end() + 200]):
                    found.append(f"{path.relative_to(ROOT)}: {m.group(0)}")
    assert found == []


# A price that simply follows the trial ("14-day free trial, then $24/mo") reads as
# an automatic charge. The same sentence must say "if you choose a plan". Needs a
# dollar price or a price constant, so race prose ("time trial, then ...") never matches.
_GAP = r"(?:\s|<[^>\n]*>)*"
_PRICE = r"(?:\$\d|\{(?:esc\()?ENDURE_|''' ?\+ ?(?:esc\()?ENDURE_)"
PRICE_FOLLOWS_TRIAL = re.compile(
    rf"(?:trial|(?:days?|weeks?) free)\)?{_GAP}[,.;:]?{_GAP}then{_GAP}{_PRICE}(?:[^.<\"`\n]|\.\d)*"
    rf"|(?:/(?:mo|month|yr|year)|ENDURE_PRICE_SHORT\)?(?:\}}| ?\+ ?''')){_GAP}(?:monthly)?,?{_GAP}"
    r"after (?:a |the |your )?(?:free )?(?:14|two|2)[- ](?:day|week)",
    re.I,
)


def price_follows_trial(text):
    return [m.group(0) for m in PRICE_FOLLOWS_TRIAL.finditer(text) if "if you choose" not in m.group(0).lower()]


def test_price_rule_catches_an_implied_charge_and_ignores_race_prose():
    for bad in (
        "14-day free trial, then $24/mo (or $199/yr).",
        "14-day free trial, then {ENDURE_PRICE_SHORT}. Choose your race.",
        "(14 days free, then ''' + ENDURE_PRICE_SHORT + ''')",
        "<b>2 weeks free</b>, then <span>$24/mo</span>",
        "or $24/mo monthly after 14-day free trial",
        "{esc(ENDURE_PRICE_SHORT)} after a 14-day free trial.",
    ):
        assert len(price_follows_trial(bad)) == 1, bad
    for good in (
        "14-day free trial, no card required. $24/mo if you choose a plan.",
        "$24/mo if you choose a plan after the 14-day free trial",
        "14 days free with no card, then $24/mo if you choose a plan.",
        "A 14 km individual time trial, then stacked a 105 km Saturday.",
        "It was muddy after two days of rain.",
    ):
        assert price_follows_trial(good) == [], good


def test_no_page_source_implies_a_charge_when_the_trial_ends():
    found = []
    for folder in ("scripts", "wordpress", "web"):
        for path in sorted((ROOT / folder).rglob("*")):
            if path.suffix not in {".py", ".html", ".js"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            found += [f"{path.relative_to(ROOT)}: {hit}" for hit in price_follows_trial(text)]
    assert found == []
