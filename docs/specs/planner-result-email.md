# Planner result by email

Status: DRAFT, 2026-12-30. The three race sites let a visitor work out their own finish time. This
sends that result to them, and tells the page "Sent" only when it really was.

## Why a new path

- Roadie's "Email My Pacing Card" posts `source=race_profile`. That enrolls the address in the welcome
  emails ("which race?") and never sends a card. Send records for 2026-12-20 and 2026-12-28 confirm it.
- The Worker answers 200 even when Mission Control fails, so the page says "Sent" regardless.
- `enroll()` refuses a second enrollment, so someone already on the list gets nothing.
- `enroll()` plus the 15-minute job cannot tell the page whether the email went.
- `resend_first_step()` has a lifetime cap, so it fails on a second race.

So: one request, one email, sent inside the request.

## Flow

page → Worker (`source=planner_result`) → `POST /webhooks/planner-result` (bearer secret) → Resend.
The Worker answers 200 `{success:true, sent:true}` only when Mission Control answered `sent: true`,
which it does only when Resend returned a message id.

| Case | Mission Control | Worker to page | Page says |
|---|---|---|---|
| sent | 200 `{sent:true}` | 200 `{success:true,sent:true}` | Sent. Check your inbox. |
| bad result, race, request id or email | 400 | 400 `{sent:false}` | That didn't send. Try again in a minute. |
| 5 sent to this address in 24 h | 429 | 429 `{sent:false}` | That address has had five today. Try again tomorrow. |
| Resend failed, not live yet, site-wide cap | 503 | 503 `{sent:false}` | That didn't send. Try again in a minute. |
| Any other failure except a limit | n/a | 503, plus the existing lost-lead alert to Matti | same |

Worker timeout for this source: 28 s (`MC_STORAGE_TIMEOUT_MS`).

## Payload

`{email, source, brand, race_slug, website, request_id, planner_result}`. `planner_result` is an object
of display strings exactly as the page shows them, so the email cannot disagree with the page. Each
key has its own whole-match pattern of digits and fixed units; an unknown key is dropped, a known key
that does not match is a 400. There is no free text. The Origin header can be faked outside a browser,
so without this anyone could send their own words from our domain.

The patterns live once, in `mission_control/planner_result_contract.json`. `endure-brand-sites` keeps a
copy that its tests run every page formatter against.

- `kind`: `gravel` | `road` | `road_climbs` | `road_grades` | `ski`
- gravel: `riding_time` "11:42–13:05"; `finish_time` and `stopped_min` only when stops were typed;
  `effort_if`; `np_w`; `ftp_w`; `carbs_hr`, `carbs_total`, `fluid_hr`, `sodium_hr`; `weight`;
  `climb_start`, `climb_length`, `climb_grade`, `climb_time`, `climb_w`; `hours` rows [hour, where, carbs so far],
  max 40 (the page leaves the table out of a longer ride)
- road (the race has a route): `finish_time` "5h 12m" (includes stops), `avg_speed`, `carbs_hr`,
  `carbs_total`, `stopped_min`, plus everything in road_climbs
- road_climbs (no route, so no finish time is claimed): `climbs_total`, `climb_power`, `vam`, `ftp_w`,
  `weight`, `bike`, `climbs` rows [name, distance and gain, grade, time, speed], max 12
- road_grades (no route, no climbs on file): `climb_power`, `vam`, `grades` rows [grade, speed, time], max 4
- ski: `finish_time`, `avg_speed`, `pace`, `wave`, `carbs_hr`, `carbs_total`, `course`, `flat_speed`,
  `snow`, `stopped_min`

No free words come from the page. The race's name is looked up by slug in the site's own
`race-dates.json`; a slug that is not in it is refused, and nothing sends until the list has loaded once.
A Roadie climb or course name is used only when the site's own page for that race shows it (read from the
planner's settings on that page). Any other climb becomes "Climb 1", "Climb 2"; any other course name is
left out. Both are kept 6 hours, last good copy after that.

`request_id` is required. The page makes one (`crypto.randomUUID()`) for each new request and reuses it when
the visitor tries again after a failure. See "Retries".

## Mission Control

- `mission_control/services/planner_result.py`: validate, store, send, record.
- One registered sequence per brand (`gg_planner_result_v1`, `road_planner_result_v1`,
  `xc_planner_result_v1`), trigger `planner_result`, one step. On once Matti has read the
  emails. With `active: False`, only our own shared mailbox (the brand's `reply_to`, any +tag) can receive.
- One row per person per brand. It starts `paused` with no race on it, which every other email job leaves
  alone. After the email went it becomes `completed` and gets the race slug and headline time; a race on a
  row is what starts the race-date emails. Our own mailbox's row stays paused with no race. While a row is
  waiting (`sequences/planner_result.is_waiting`) it is not a lead and holds nothing else back.
- `next_send_at` is always null, so the 15-minute job never sends one. If a dashboard reset or resume
  requeues a row, the engine closes it unsent, and `resend_first_step` refuses it.
- Repeat submissions update the race and send again. They never change a status of `unsubscribed` and
  never drop an opt-out flag. A bounce no longer turns `unsubscribed` into `paused` (it did for every email).
- `gg_sequence_sends` gets a `sending` row first. Caps count these rows over 24 hours: 5 per address across
  all three brands, 200 overall.
- No email to example.com, .net, .org.
- They asked for this email a second ago, so unsubscribed and do-not-email contacts still get it. It
  carries no pitch. It never adds them back to anything.
- Not enrolled in welcome (WS-E: one opener track per person). The stored race slug means the existing
  16-week, 8-week and after-race emails apply, as they do for a prep-kit sign-up, and an opt-out stops them.
- Same deal record and new-lead alert to Matti as any new lead; neither for our own test mailbox.
- Privacy: weight and FTP go in the email only. The stored record keeps the race and the headline time. A `road_grades`
  result has no time and stores an empty one, because its headline (W and W/kg) gives the weight away.

### Retries

The send token is a hash of request id, address, race and result. It is the row's `reply_token` and
Resend's idempotency key, so the same request is the same email and Resend sends it once in 24 hours.

- Resend refused (4xx except 409): nothing went. The claim is deleted, and the person's row too if it was
  only waiting on this one and nobody has opted out on it meanwhile.
- No answer, 5xx or 409: unknown. The claim stays as `sending`. The page says it did not send; trying again
  uses the same claim and key, so it cannot go twice. After 23 hours the claim is not retried, because
  Resend forgets keys after 24.
- Already sent: the same request again answers `sent: true` without sending.
- Sent but not fully recorded: the visitor is told it went. The send is marked last, so asking again repairs
  the record.

Known and left alone: when someone has several rows with different races, the countdown job follows the
last row it reads, not the newest race. That is true of every sign-up today.

## Pages

- Roadie and ski load with an example rider. The box will not send until the visitor has touched an
  input: "Set your own numbers first."
- Gravel: the box sits inside the result, so it exists only once there is one. The line "nothing you
  type here is sent anywhere" gains "unless you email yourself the result".
- Footer and prep-kit boxes keep their current behaviour.

## Order

1. This PR (Mission Control and Worker). Merge, check `/health`, deploy the Worker by hand from main.
   No page calls it yet and the sequences are off, so nobody can receive anything.
2. Send one of each kind to the shared mailbox through the live Worker, read them, delete the test rows.
3. Page PRs stay open until Matti has read the emails and seen the mocks. A page change in
   `wordpress/planner/` goes live at the next daily sync, so it must not merge early.
4. On his yes: turn the sequences on, then merge the page PRs, then one real submission per site.
