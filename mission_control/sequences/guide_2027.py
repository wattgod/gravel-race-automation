"""2027 guide follow-up: one friend-register note after a guide read.

DRAFT, wattgod/endurelabs#6449 slice B. All three are `active: False` and
nothing enrolls into them yet: no intake source maps to `guide_2027_read`
in `routers/webhooks.py`, and the guide pages are unpublished drafts in
docs/drafts/guides-2027/. Copy is pending Matti's read
(docs/specs/friend-register-copy*.md, "guide_2027" sections).

Doctrine holds (docs/email-voice-model.md): the email does not pitch. It
says which guide the person read, offers a read on their race, and ends on
one question. Endure is offered in Matti's reply
(docs/specs/guide-2027-reply-drafts.md), never here.

To switch on after Matti approves the copy: publish the guides with the
end-of-guide email form (source `guide_2027`, field `guide_kind` = "pick"
or "dates"), map that source to this trigger in webhooks.py so enrollment
sets `guide_dates` only for the dates guide, then flip `active`.
"""

TRIGGER = "guide_2027_read"

GG = {
    "id": "guide_2027_v1",
    "name": "2027 Guide Follow-up (Gravel God)",
    "description": "One check-in two days after someone leaves their email on a 2027 guide.",
    "trigger": TRIGGER,
    "active": False,
    "variants": {"A": {"weight": 100, "name": "Friend register", "steps": [
        {"delay_days": 2, "template": "guide_2027_followup", "subject": "which race is it?"},
    ]}},
}

ROAD = {
    **GG,
    "id": "road_guide_2027_v1",
    "name": "2027 Guide Follow-up (Roadie Labs)",
    "brand": "roadielabs",
    "variants": {"A": {"weight": 100, "name": "Deadpan", "steps": [
        {"delay_days": 2, "template": "road_guide_2027_followup", "subject": "which event?"},
    ]}},
}

# XC's 2027 races are this winter, so the subject says so.
XC = {
    **GG,
    "id": "xc_guide_2027_v1",
    "name": "2027 Guide Follow-up (XC Ski Labs)",
    "brand": "xcskilabs",
    "variants": {"A": {"weight": 100, "name": "Friend register", "steps": [
        {"delay_days": 2, "template": "xc_guide_2027_followup", "subject": "which race this winter?"},
    ]}},
}
