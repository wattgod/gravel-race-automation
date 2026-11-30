# Free Race Plan Pilot: race-site side (spec v0.2, 2026-11-23)

**Status:** SPEC, not built.
**Source of truth:** endurelabs `specs/free-race-plan/design.md`.
**Hosting:** Endure, not TrainingPeaks (Matti, 2026-11-23). v0.1's TrainingPeaks
version is withdrawn.

## What it is

Riders from a pilot race page get their race season in Endure, free to race day,
with no card. Changing the plan, M past a small allowance and analytics are the
paid upgrade ($24/month, 14 days free, card required). The 13 races already in
`ENDURE_PLAN_RACES` keep the card-required trial and are the comparison group.
Conversion is the point.

## Changes on this side (Endure spec slice S7)

1. Add the pilot races to `ENDURE_PLAN_RACES` in `wordpress/endure_offer.py`.
   - Start with The Mid South (`mid-south`).
   - Then add BWR Arizona, Sea Otter Gravel and BWR California once each has a
     confirmed date, distance and climbing.
   - The list in Endure (`src/lib/self-serve/free-race-plan.ts`) changes in the
     same week.
2. On pilot pages:
   - The race link becomes the main plan button, "Get your free plan", with
     "Free to race day." in place of the trial terms.
   - The TP store rows (`build_plan_ladder`) don't render.
3. `mission_control/services/endure_offer.py` gets the free wording for pilot
   races, so a kit email to a Mid South lead doesn't show card-required terms
   for a free offer.
4. GA4 `endure_plan_click` carries `offer=free` on pilot pages, so the two groups
   can be compared.
5. Tests:
   - Pilot pages show the free button and no store rows.
   - Comparison pages are unchanged.
   - `endure_plan_url` still returns `None` for a race without a confirmed date,
     distance and climbing.

## Not on this side

Endure decides the offer from the race slug, then builds the season, sends the
emails from Matti and shows the owner view. Mission Control sequences are
unchanged apart from item 3.
