# Reply drafts: 2027 guide follow-up (DRAFT for Matti's read)

wattgod/endurelabs#6449 slice B. What Matti sends when someone answers the
guide follow-up (`guide_2027_v1`, `road_guide_2027_v1`, `xc_guide_2027_v1`).
Nothing here is sent by a machine. These are starting points to paste into
Gmail and edit.

Rules these follow (docs/email-voice-model.md):

- Reflect, give, ask. One specific thing they said, one useful answer, one
  easy question.
- Under 100 words. One question mark.
- The follow-up told them "send me the race and I'll tell you what I'd do,"
  so their answer is a request for help. That is why the offer belongs here
  and not in the broadcast.
- The offer is Endure, said in one sentence, with the sign-up link as it
  stands today, `https://endurelabs.app/sign-up`. No price, no new offer,
  no trial wording. If you want to mention the trial, the approved small
  print is `ENDURE_TRIAL_TERMS` in `mission_control/services/endure_offer.py`.
- Anything in [brackets] is filled in at send time, from their email or
  from the race's page. Run `python3 scripts/draft_race_reply.py "<race>"`
  for the date and course facts, and check the date again if the draft sat
  for more than a day.

## Gravel God

### They named a race and have a spot

SUBJECT: (reply in thread)
BODY:
{first_name} — [race], good. [One thing about what they told you, such as the distance they picked, the worry they named or how they got in.]

[One line on what that course asks for, from its race page.] That's the part I'd train first.

Endure will build the season for it from your hours and the days you can ride.

https://endurelabs.app/sign-up

How many hours a week do you really have?

— Matti

### They are stuck between two races

SUBJECT: (reply in thread)
BODY:
{first_name} — between [race A] and [race B] I'd pick [A or B] for you. [The reason, tied to what they said they're good or bad at.]

Once you've picked, Endure will build the season for it from your hours and the days you can ride.

https://endurelabs.app/sign-up

Which way were you leaning before you asked?

— Matti

### They missed the lottery, or have no race yet

SUBJECT: (reply in thread)
BODY:
{first_name} — sorry about [race]. [One line that shows you read why they wanted it.]

[A race from the dates guide that is still open and asks for similar things, with its date from the race page.] You can still get into that one.

If you take it, Endure will build the season for it from your hours and the days you can ride.

https://endurelabs.app/sign-up

Want two more that fit?

— Matti

## Roadie Labs

### They named an event and have an entry

SUBJECT: (reply in thread)
BODY:
{first_name} — [event]. [One thing about what they told you.]

[One line on what the route demands, from its page. Long climbs, cobbles or distance.] Train that first.

Endure will build the season for it from your hours and the days you ride.

https://endurelabs.app/sign-up

How many hours a week are available?

— Matti

### They are comparing two events

SUBJECT: (reply in thread)
BODY:
{first_name} — between [event A] and [event B], [A or B] suits you better. [The reason, tied to what they said about their riding.]

Once it is decided, Endure will build the season for it from your hours and the days you ride.

https://endurelabs.app/sign-up

Which one did you want the answer to be?

— Matti

### They lost the ballot, or the event sold out

SUBJECT: (reply in thread)
BODY:
{first_name} — [event] is a hard one to get into. [One line that shows you read why they wanted it.]

[An event from the dates guide that is still open and makes similar demands, with its date from the event page.] That one still has places.

If you enter it, Endure will build the season for it from your hours and the days you ride.

https://endurelabs.app/sign-up

Should we send two more options?

— Matti

## XC Ski Labs

**On hold until Matti confirms what Endure does for a ski race today.**
`mission_control/services/endure_offer.py` says "Endure builds gravel, road
and mtb seasons only" (2026-11-22), and the XC kit sequence carries no
Endure offer for that reason. Slice A of #6449 adds ski and ski-erg
workouts to the library, which is not the same as a built ski season. The
drafts below say only that Endure is where the training goes, and promise
nothing about a ski plan. If Endure does build one now, change the offer
line to match Gravel God's.

### They named a race and have an entry

SUBJECT: (reply in thread)
BODY:
{first_name} — [race], good. [One thing about what they told you, such as technique, distance or how they got in.]

[One line on what that race asks for, from its page. Distance, technique or snow.] That's what I'd work on first.

Endure is where I'd keep the training for it, skiing and strength in one place.

https://endurelabs.app/sign-up

How many hours a week can you ski right now?

— Matti

### They are between two races

SUBJECT: (reply in thread)
BODY:
{first_name} — between [race A] and [race B] I'd ski [A or B]. [The reason, tied to what they said. Technique, distance or snow.]

Endure is where I'd keep the training for it, skiing and strength in one place.

https://endurelabs.app/sign-up

Which one were you hoping I'd say?

— Matti

### They have no entry

SUBJECT: (reply in thread)
BODY:
{first_name} — [race] fills early. [One line that shows you read why they wanted it.]

[A race from the registration guide with open entry, with its date from the race page.] That one is still possible this winter.

Endure is where I'd keep the training for it, skiing and strength in one place.

https://endurelabs.app/sign-up

Want two more that fit?

— Matti
