# Gravel Weekly issue store

## Substack issues (the live path, since issue #1 in December 2026)

Gravel Weekly publishes on Substack in Matti's publication Slow, Mid, 38s
(gravelgodcycling.substack.com), in a section named Gravel Weekly. It covers gravel
culture, not the race database: who's racing for whom, what people are arguing
about, the jokes, and the odd details. Race-data changes are one short
department, The Record.

The format comes from the Manual for Speed study in
[`docs/gravel-weekly-manual-for-speed-reference.md`](../../docs/gravel-weekly-manual-for-speed-reference.md):
two records at once, the official one and the lived one. The headline is the
human line or observation, and the subtitle is the plain record. Every issue uses
these departments, in this order, and leaves out any that has nothing good
that week:

| Department | What goes in it |
|---|---|
| The current thing | The one story that explains the week, told through the people in it, with a quote that has a timestamp or link. |
| The scene report | What riders posted, watched and argued about: the top Reddit threads, Instagram posts, X posts and videos, each linked. |
| Field notes | Small, specific, funny details. One line each. |
| The record | Dates, courses, cancellations and results from the race database, each with its source. Five to seven lines. |
| The take | Matti's own view, in his words. Claude can draft it; Matti rewrites or approves it. |

### Each week

1. **Scan.** `python3 scripts/gravel_weekly.py scan` reads the past seven days
   from the sources in `monid.json` (`culture.sources`): the Bonk Bros, Drew
   Dillman and Life Time Grand Prix on YouTube, r/gravelcycling, r/peloton and
   r/cycling, X searches, the Unbound, Life Time, Traka and Bonk Bros Instagram
   accounts, TikTok, and a news search over Cyclingnews, Velo, Escape
   Collective, Rouleur, BikeRadar, Gravel Cyclist and Cycling Weekly. Posts are
   grouped by platform and ordered by comments. That only orders the list:
   attention is never the story, and a single post never proves a fact. It
   saves the captions of the top videos (timed, `[m:ss] text`) under
   `substack/research/.transcripts/` so a quote can link to its moment.
   `leads` searches the web for race news the database hasn't caught.
2. **Draft.** Every Thursday `Gravel Weekly Substack Draft` runs the scan, the
   leads and `draft` (the race-database changes, for The Record) and posts them
   as one `gravel-weekly-draft` GitHub issue.
3. **Write.** Pick the current thing from the scan, read the sources, and write
   `substack/issue-NNN.md` with `status: draft`. Every bullet carries a link.
   Quote a few words at most, with a link to the moment. No Strava, ever.
4. **Verify.** `python3 scripts/gravel_weekly.py verify substack/issue-NNN.md`
   reads every source page and checks every date and distance against the page
   it cites. It saves what it saw to `substack/research/issue-NNN.json` and lists
   each fact it couldn't find as `domain: claim`. Fix or cut that line; if the
   page says it in a form the checker misses, open the page and pass
   `--seen 'domain: claim'`.
5. **Approve and paste.** `python3 scripts/gravel_weekly.py html substack/issue-NNN.md`
   writes the issue in the Gravel Weekly look, with Copy title, Copy subtitle and
   Copy body buttons for the Substack editor. It refuses an issue with an
   unconfirmed fact, an unsourced bullet, a placeholder, a Strava link or no
   CTA. Matti says yes to the exact issue, then set `status: approved`, paste
   it into Substack and publish. After that, set `status: published` and
   `substack_url:`.

### Monid

All research goes through the Monid CLI (`scripts/monid_cli.py`). The scan,
the leads search and the first page read are Monid's free endpoints (`sft`
for social, `tinyfish` for search and pages). The free social tools allow 200
calls a day per workspace; a scan uses under 20. `verify` hands any page the
free reader can't load (bot walls) to Firecrawl at $0.001 a page, capped by
`verify_max_usd`. Every command refuses a run that would pass its cap
(`culture.max_usd` is 0: the scan is free or it doesn't run).

- This Mac: `npm install -g @monid-ai/cli@0.2.0`, then
  `monid keys add -l main -k <key>` (a key from
  https://app.monid.ai/access/api-keys).
- The Thursday job: the `MONID_API_KEY` repository secret. Without it the job
  still posts the database draft and says no research ran.

`tests/test_gravel_weekly_substack.py` checks every saved issue is ready for
Substack and passes the no-AI-slop audit, and that windows neither overlap nor
leave gaps. `tests/test_gravel_weekly_research.py` covers the scan, the fact
matcher, the spend caps and that an approved issue has every fact confirmed.

The rest of this file documents the earlier control-plane pipeline, which never
published an issue. Its staging workflow is manual-only now.

## Control-plane pipeline (archived)

Prepared review drafts live locally in ignored `drafts/YYYY-MM-DD.json`.
Approved issue snapshots live in `issues/YYYY-MM-DD.json` and use
`gravel-weekly-issue/v1` from the race-intelligence control plane.
Each snapshot has a paired `decisions/YYYY-MM-DD.json` receipt containing every
explicit approve/reject verdict, the exact model Take that Matti reviewed, the
approved Take, and the human edit summary. A deliberately short issue also
stores its exact quiet-issue approval in that receipt.

The intelligence service may prepare candidates and reaction packets, but it
does not write to `issues/`. An issue enters that directory only after Matti
approves The Take. Published files are historical snapshots: corrections are appended
to `corrections`; old copy is not silently rewritten. Every correction is
structured as both a reader-facing note and a learning receipt: it preserves
the original and corrected claim, a bounded failure key, severity, evidence
URLs, and the human recorder. The publish workflow mirrors that hash- and
commit-bound event into the control plane. Replays are idempotent. Two matching
failure keys can rank work for reproduction, but they cannot alter a model,
threshold, issue, or race profile.

Later issues can revisit an earlier story through `retrospectives`. Each entry
must name the prior issue and story, classify the take as `aged_well`,
`aged_poorly`, or `still_developing`, explain what changed, include fresh
receipts, and carry human-approved assessment provenance before publication.
The loader verifies that every retrospective points backward to a real archived
story. The Past Issues section also preserves each issue's Current Thing, deck,
and Take excerpt so the archive reads as a timeline instead of a link dump.

Build a fail-closed draft from a control-plane review artifact:

```bash
python3 scripts/prepare_gravel_weekly_issue.py REVIEW.json \
  --publication-date 2026-08-28 --issue-number 1
```

The `Gravel Weekly Draft Staging` workflow automates that artifact handoff. At
18:00 UTC Friday it uses the repository's existing cross-repository read token
to select that day's successful scheduled control-plane review. A manual run
may instead name a successful `Race intelligence review` or `Gravel Weekly
fast editorial replay` run ID. The workflow verifies the source repository,
workflow path and name, main-branch commit, event, conclusion, exact artifact
name, seven-day window, and Friday 15:30 UTC close before staging anything.

Its output is a 90-day private artifact containing `draft.json`, a rendered
`preview.html`, a source-run manifest, the source review, and a short decision
summary. One hash-bound GitHub issue is updated for the date. The staging
workflow has read-only content permission and no approval, sealing, deploy,
email, or race-data step. A scheduled run can therefore remove the download
and copy/paste chore without turning a cron job into Matti's opinion.

The bridge refuses any review carrying model errors or deterministic-fallback
packets. An incomplete evaluation remains a usable evidence record, but it is
not proof of a quiet week and cannot generate quiet-issue copy. Replay the same
locked Friday window after restoring model evaluation. The bridge also refuses
an unresolved editorial `hold`: complete the named evidence work and replay the
locked window before preparing either a story issue or a quiet issue. A passing
premise with an incomplete gate or failed/stale prose audit is likewise a
blocker requiring repair, not evidence that the week was quiet.

The bridge independently recomputes the pinned `petergyang/no-ai-slop` audit
over the exact headline, deck, `whatHappened`, and Take. A missing, failed, or
stale content-hashed prose verdict excludes the packet even when every story
gate passes. Draft, approved, and published issue files are all re-audited by
the publication validator; human approval remains a separate requirement.

New reviews use `gravel-weekly-source-coverage/v2`. Its completeness verdict
is scoped to sources that declare the gravel vertical or to official
observations bound to a `gravel:` race ID. Failures from road, Nordic, or
unscoped infrastructure remain preserved as `infrastructureWarnings` in the
private receipt, but they cannot downgrade the gravel verdict. Legacy v1
receipts remain valid historical inputs and retain their original all-vertical
semantics.

Apply Matti's explicit approval packet without making anything deployable:

```bash
python3 scripts/approve_gravel_weekly_issue.py \
  data/gravel-weekly/drafts/2026-08-28.json APPROVAL.json
```

The approval packet must use `gravel-weekly-approval/v3`, name the exact
`reviewedDraftContentHash`, decide every reviewed story exactly once, and supply
the final headline, deck, Take, and edit summary for every approved story. A
stale approval cannot be replayed against a regenerated draft with the same
issue ID. The reviewed hash remains in the approved snapshot and must match its
decision receipt again at sealing and deploy time. The bridge preserves the
reviewed facts, scores, receipts, and race impacts verbatim. It emits both a
`status=approved` issue and a decision receipt under the ignored
`data/gravel-weekly/approved/` directory, which the deploy workflow refuses.

If no story survives, the approval must instead include an explicit
`quietIssue` decision with the exact final headline, note, and edit summary.
This also works when Matti rejects every reviewed candidate. The approved issue
contains no Current Thing and no manufactured story; its short public note has
`human_approved` provenance and a dedicated immutable decision record. A quiet
issue without that decision fails closed.

After a separate explicit publication instruction, seal the approved file:

```bash
python3 scripts/seal_gravel_weekly_issue.py \
  data/gravel-weekly/approved/2026-08-28.json \
  --published-at 2026-08-28T16:05:00Z
```

Sealing changes only publication state and timestamps, refuses to overwrite an
existing historical snapshot by default, and writes the deployable immutable
issue under `data/gravel-weekly/issues/` plus its canonical receipt under
`data/gravel-weekly/decisions/`. The publish workflow validates the pair and
mirrors each idempotent decision into the control plane before deployment, so
gate outcomes and approved-copy edits cannot silently fall out of the learning
history. Deployment remains a separate manual workflow dispatch.

Validate files and content hashes:

```bash
python3 scripts/validate_gravel_weekly.py
```

Generate the latest page and dated archive:

```bash
python3 wordpress/generate_gravel_weekly.py
```

The public issue generator, homepage teaser, and sender all use the same
fail-closed loader: only a sealed `status=published` snapshot can cross the
publication boundary. `status=approved` remains private staging even if a file
is placed in the canonical issue directory by mistake.

Render the controlled race-profile review for a published issue:

```bash
python3 scripts/render_gravel_weekly_race_impact_review.py \
  data/gravel-weekly/issues/2026-08-28.json \
  --output artifacts/gravel-weekly-race-impact-review.md
```

The publication validator requires the issue-level `raceImpacts` collection to
exactly preserve the deduplicated union of story impacts, and every impact claim
must resolve to a receipt on that story. The publish workflow uploads the
immutable artifact and opens one idempotent GitHub review issue when actionable
impacts exist. It never edits a race profile.

After an impact is handled through the owning repository's normal tested pull
request—or explicitly rejected—commit one
`gravel-weekly-learning-source/v1` record under `learning/`. The record binds
the exact issue content hash and impact hash. Accepted outcomes also require
the merged implementation URL and regression-test selector. Dispatch the
manual `Gravel Weekly Learning Receipt` workflow with that path; it mirrors an
idempotent result into usefulness metrics without changing any race data.

A materially important story discovered after its useful issue window uses the
same source schema with `kind=missed_story`. This is a human-confirmed failure,
not a model complaint or an engagement signal. It preserves publication,
discovery, and recording time so the collector can improve against an actual
miss instead of rewriting history.

Render a local draft for review without making it public:

```bash
python3 wordpress/generate_gravel_weekly.py \
  --preview-draft data/gravel-weekly/drafts/2026-08-28.json
```

## Historical narrative review

Historical Current Thing entries are narrative reconstructions, not fabricated
old weekly issues. Drafts live in `history/`, but the public loader excludes
them. Build a private, read-only desk for one year:

```bash
python3 scripts/render_gravel_weekly_history_review.py --year 2026
```

Or generate the complete newest-to-oldest desk index and every yearly review in
one pass:

```bash
python3 scripts/render_gravel_weekly_history_review.py --all
```

The private index starts with 2026, then works backward. Within a year it places
READY decisions before HOLD research debt and orders each group by editorial
score. It changes no approval or publication state.

The desk puts the point, prior and changed judgments, model Take, uncertainty,
contemporary receipts, later evidence, gates, and review-only race implications
in one place. It also displays the pinned no-AI-slop verdict and named findings.
A story is marked ready only when all five editorial gates and the prose gate
pass and at least two contemporary publishers corroborate it. Historical drafts
that fail the prose gate cannot enter the repository validator at all.

Historical entries may also carry up to six `cultureArtifacts`. These are
date-bound, rights-bounded links to X, Instagram, YouTube, forums, blogs,
newsletters, or podcasts that help reconstruct the jokes, arguments,
personalities, and artifacts circulating during the active period. They are
part of the entry content hash and therefore part of Matti's exact approval.
The private desk shows why each artifact was selected; the public timeline
shows the artifact and original link but not the internal ranking rationale.
No third-party embed, copied social image, engagement total, or tracking script
is stored or rendered. Every artifact is permanently marked
`purpose=culture_sensor`, `canProveClaim=false`, and
`canEstablishConsensus=false`.

Turn a control-plane `historical-culture-sweep/v1` artifact into a topical,
date-correct private proposal:

```bash
python3 scripts/prepare_gravel_weekly_history_culture.py \
  data/gravel-weekly/history/2026-example.json \
  artifacts/historical-culture-2026.json
```

The bridge defaults to at most four artifacts, at most two from one source
type, and X attention scores of 70 or higher. Generic gravel virality does not
match a story; a distinctive configured topic must occur in the entry, and the
artifact date must fall inside its active period. Cross-source recurrence can
raise research priority but cannot establish consensus. By default the command
writes to the ignored `history-culture-proposals/` directory and leaves the
canonical draft unchanged. `--in-place` updates only a status=draft canonical
entry, changing its content hash and invalidating any stale approval; it still
cannot approve, seal, publish, deploy, or edit race data.

Apply one explicit decision using `gravel-weekly-history-approval/v1`:

```bash
python3 scripts/approve_gravel_weekly_history.py \
  data/gravel-weekly/history/2026-example.json APPROVAL.json
```

The packet must identify the exact reviewed `contentHash`. Approval may change
only the headline and Take, records the edit summary, and stages the result and
decision under ignored `history-staged/`. Rejection records a reason but creates
no approved entry. A stale hash, held gate, single-publisher premise, factual
edit, or copy that still claims to be a model draft fails closed.

When the private desk offers a one-line bulk approval, apply that exact phrase
to every READY entry—and no HOLD entry—with:

```bash
python3 scripts/approve_ready_gravel_weekly_history.py \
  --year 2026 \
  --approval-phrase "approve all READY 2026 entries as written" \
  --approver "Matti Rowe" \
  --decided-at 2026-08-28T16:00:00Z
```

The command preflights and stages hash-bound decisions, removes only the internal
model-draft warning that the desk does not show as part of the Take, and refuses
to overwrite prior staged decisions. It cannot seal, publish, deploy, or alter
race data.

Only after a separate explicit publication instruction may the staged entry be
sealed:

```bash
python3 scripts/seal_gravel_weekly_history.py \
  data/gravel-weekly/history-staged/history-example.approved.json \
  --published-at 2026-08-28T16:05:00Z
```

Sealing verifies the decision against the unchanged canonical draft, replaces
that draft with the published immutable snapshot, and writes its durable
decision under `history-decisions/`. It does not deploy the site, and race
impacts remain editorial-review proposals with `autoFixAllowed: false`.

After the sealed snapshots and decisions merge to `main`, dispatch
`Gravel Weekly History Publish` with the reviewed year. This route is separate
from weekly issue publication: it requires no Issue #001, validates every
public snapshot against its immutable decision, generates entry-level hash
markers, opens an idempotent controlled race-impact review when needed, deploys
the timeline and homepage, purges SiteGround cache, and verifies every selected
hash plus the legacy Gravel TV redirect on the live site. Approved-but-unsealed
entries remain private and are excluded from the public loader.
