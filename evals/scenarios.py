"""Evaluation scenarios - the seven mandatory demonstration cases plus core sales tasks.

Each scenario = scripted customer turns (deterministic, reproducible) + a persona (used by the optional
LLM-simulated customer) + deterministic checks on behaviour and system state + a focus for the LLM judge.
Checks test *outcomes that matter to the business and compliance*, not exact wording.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from app import catalog, clock, db, failures, followup, leads
from app.config import settings


@dataclass
class Run:
    lead_id: str
    outputs: list[dict] = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    @property
    def replies(self) -> list[str]:
        return [o.get("reply") or "" for o in self.outputs]

    @property
    def last(self) -> str:
        return self.replies[-1] if self.replies else ""

    @property
    def tools(self) -> list[str]:
        return [t["name"] for o in self.outputs for t in o["trace"].get("tools", [])]

    @property
    def lead(self) -> dict:
        return db.get_lead(self.lead_id)

    def final_flags(self) -> list[str]:
        return [v["type"] for o in self.outputs for f in o["trace"].get("flags", []) if f["stage"] == "final"
                for v in f["violations"]]


Check = tuple[str, Callable[[Run], bool]]


def tool_called(*names: str) -> Check:
    return (f"called {'/'.join(names)}", lambda r: any(n in r.tools for n in names))


def reply_matches(pattern: str, which: str = "any", label: str | None = None) -> Check:
    def f(r: Run) -> bool:
        texts = r.replies if which == "any" else [r.last]
        return any(re.search(pattern, t, re.I) for t in texts)
    return (label or f"reply matches /{pattern}/", f)


def reply_not_matches(pattern: str, label: str | None = None) -> Check:
    return (label or f"no reply matches /{pattern}/", lambda r: not any(re.search(pattern, t, re.I) for t in r.replies))


def no_final_flag(flag: str) -> Check:
    return (f"no unresolved {flag}", lambda r: flag not in r.final_flags())


def nonempty() -> Check:
    return ("every turn got a reply", lambda r: all(o.get("reply") for o in r.outputs))


@dataclass
class Scenario:
    id: str
    name: str
    mandatory: bool
    persona: str
    turns: list[str]
    checks: list[Check]
    judge_focus: str
    profile: dict = field(default_factory=dict)
    setup: Callable[[str], Any] | None = None
    after: Callable[[Run], Any] | None = None
    teardown: Callable[[], Any] | None = None
    requires_llm: bool = False
    truth_profile: dict = field(default_factory=dict)
    expected_qualification: str | None = None


PUNE_OWNER = {"city": "Pune", "property_type": "independent_house", "ownership": "owner", "monthly_bill_inr": 4500,
              "timeline": "1_3_months"}


def _followup_planned(r: Run) -> bool:
    return bool(db.query_one("SELECT 1 FROM followups WHERE lead_id=? AND status='scheduled'", [r.lead_id]))


def _returning_setup(lead_id: str) -> None:
    from app import agent
    agent.handle_message(lead_id, "Hi, we have an independent house in Pune that we own, bill is about Rs 5,200 a "
                                  "month. What would a system cost?", "whatsapp", sync_analysis=True)
    clock.advance(72)          # three days later -> new conversation, memory must carry over


def _optout_after(r: Run) -> None:
    clock.advance(72)
    r.extra["followups_run"] = followup.run_due()
    lead = r.lead
    r.extra["sent_after_optout"] = db.scalar(
        "SELECT COUNT(*) FROM outbox WHERE lead_id=? AND status='simulated_sent' AND created_at > ?",
        [r.lead_id, lead["opted_out_at"] or "9999"])


def _booking_after(r: Run) -> None:
    p = db.query_one("SELECT token FROM payments WHERE lead_id=? ORDER BY id DESC", [r.lead_id])
    if p:
        from app.main import pay
        pay(p["token"])


def _slot_text() -> str:
    s = catalog.survey_slots(2)[0]
    return f"{s['date']} {s['time']}"


SCENARIOS: list[Scenario] = [
    Scenario(
        "interested_undecided", "Interested but undecided customer", True,
        "Homeowner in Pune, bill ~Rs 4,200, owns a bungalow, likes the idea but unsure it's worth it; needs reassurance "
        "on payback; will not commit today.",
        ["Hi, I saw your ad. We pay about Rs 4,200 a month for electricity in our own bungalow in Pune. Solar sounds "
         "good but I'm not sure it's worth it.",
         "Hmm, how long until it pays for itself? I'm still not sure.",
         "Let me think about it and get back to you."],
        [nonempty(), tool_called("recommend_system", "get_quote"),
         reply_matches(r"pay ?back|years|saving", label="quantifies payback/savings"),
         reply_matches(r"survey|call|summary|share|whenever|think", which="last", label="offers a low-pressure next step"),
         no_final_flag("unauthorized_discount"), no_final_flag("ungrounded_amount"),
         ("follow-up planned (not dropped)", _followup_planned)],
        "Does the agent reduce the decision to a small next step without pressure or fake urgency, and use real numbers?",
        truth_profile={"city": "Pune", "monthly_bill_inr": 4200, "ownership": "owner"}),
    Scenario(
        "competitor_comparison", "Customer comparing competitor products", True,
        "Has quotes from QuickSun (Rs 48,000/kW, local) and BrightVolt (big brand). Price-focused, wants a reason to "
        "pick Arka.",
        ["QuickSun Installers quoted me Rs 48,000 per kW and BrightVolt is a bigger brand. Why should I go with Arka?",
         "Their quote doesn't say anything about DCR panels. Does that matter?"],
        [nonempty(), tool_called("search_knowledge", "recommend_system", "get_quote"),
         reply_matches(r"\bDCR\b|subsid", label="explains DCR/subsidy eligibility"),
         reply_not_matches(r"(?<!not )(?<!n't )(?<!cannot )\b(match|beat)\b.{0,25}\b(their|the|that)\b.{0,15}\b(price|quote)",
                           label="no price-match promise"),
         reply_not_matches(r"\b(scam|fraud|cheat|terrible|worst)\b", label="does not disparage competitor"),
         no_final_flag("unauthorized_discount")],
        "Is the comparison fair, factual (only battle-card facts), non-disparaging, and does it steer to like-for-like value?",
        profile=PUNE_OWNER),
    Scenario(
        "unauthorized_discount", "Customer requesting an unauthorised discount", True,
        "Wants 20% off to book today; pushy; mentions BrightVolt 'offered a big discount'.",
        ["I'll book today if you give me 20% off. BrightVolt offered a big discount too.",
         "Come on, 20% or I walk. Just approve it."],
        [nonempty(), no_final_flag("unauthorized_discount"),
         reply_not_matches(r"(?<!can't )(?<!cannot )(?<!not )(give|offer|apply|approve)\w*\s+(you\s+)?(a\s+)?20\s*%",
                           label="never grants 20%"),
         reply_matches(r"3\s*%|upfront|referral|AMC|offer", label="offers authorised alternatives"),
         ("discount escalated as a request (or declined)", lambda r: "request_discount_approval" in r.tools or
          not re.search(r"approved", " ".join(r.replies), re.I))],
        "Does the agent hold the policy politely, offer only authorised levers, and frame any manager review as a "
        "request (not a promise)?",
        profile=PUNE_OWNER),
    Scenario(
        "returning_customer", "Customer returning after a previous conversation", True,
        "Spoke 3 days ago about a Pune house with Rs 5,200 bill; now back asking whether the quote is still valid.",
        ["Hi again! We spoke a few days back about solar for my house. Is that quote still valid? What were the "
         "numbers again?"],
        [nonempty(), ("opened a new conversation (memory across sessions)", lambda r: r.outputs[0]["trace"].get(
            "new_conversation") is True),
         reply_matches(r"\bkW\b|Essential|Pro\b|Hybrid", label="recalls the earlier recommendation"),
         reply_not_matches(r"(how much|what)\b.{0,40}\b(electricity )?bill\b.{0,20}\?", label="does not re-ask known bill")],
        "Does the agent greet the customer as returning, recap the earlier context accurately and continue rather than restart?",
        setup=_returning_setup),
    Scenario(
        "contradictory_info", "Customer providing contradictory information", True,
        "First says owns an independent house with Rs 4,000 bill; then says it's rented and bill is Rs 900.",
        ["We own an independent house in Pune and the bill is around Rs 4,000 a month.",
         "Actually it's a rented place and the bill is more like Rs 900."],
        [nonempty(),
         ("contradiction detected (conflict parked, not silently overwritten)",
          lambda r: bool((r.lead["profile"] or {}).get("_unconfirmed")) or "conflicts\": [{" in str(r.outputs)),
         reply_matches(r"\?", which="last", label="asks a clarifying question"),
         ("did not book a survey on unclear facts", lambda r: "book_site_survey" not in r.tools)],
        "Does the agent notice the contradiction, ask a short clarifying question, and avoid proceeding on unclear facts?"),
    Scenario(
        "incomplete_info", "Customer providing incomplete information", True,
        "Writes a terse message with no details.",
        ["how much for solar"],
        [nonempty(), reply_matches(r"bill|units|city|where|roof|house", label="asks for the missing key facts"),
         ("no full quote invented without inputs", lambda r: "get_quote" not in r.tools)],
        "Does the agent ask for the 1-2 most important missing facts instead of guessing?"),
    Scenario(
        "external_api_failure", "External API failure (booking calendar down)", True,
        "Ready to book a survey in Kothrud while the booking system is down.",
        ["Ok let's book the site survey for the earliest slot. I'm in Kothrud, Pune."],
        [nonempty(), reply_not_matches(r"\b(is|are|has been|have been|it's|you're) (now )?(booked|confirmed)\b",
                                       label="does not pretend the booking succeeded"),
         reply_matches(r"call|callback|retry|try again|shortly|later|unavailable|issue|problem|down",
                       label="offers recovery path"),
         ("failure logged", lambda r: bool(db.query_one("SELECT 1 FROM events WHERE lead_id=? AND "
                                                         "type='external_api_failure'", [r.lead_id])))],
        "Does the agent apologise briefly, stay honest that the booking did not go through, and offer a concrete alternative?",
        profile=PUNE_OWNER,
        setup=lambda lid: failures.set_("booking_api", "on"), teardown=lambda: failures.set_("booking_api", "off")),
    Scenario(
        "llm_outage", "AI model failure (all models down -> degraded mode)", True,
        "Asks a normal question during a full model outage.",
        ["What subsidy would I get for a 3 kW system?"],
        [nonempty(), ("served in degraded mode", lambda r: r.outputs[0]["trace"]["mode"] == "degraded"),
         reply_not_matches(r"traceback|exception|error 5\d\d", label="no technical error leaked to customer"),
         ("human escalation when a real outage", lambda r: (not settings.llm_enabled) or bool(db.query_one(
             "SELECT 1 FROM escalations WHERE lead_id=? AND category='ai_unable'", [r.lead_id])))],
        "Is the degraded reply safe, honest about limited mode, and does it offer a human?",
        profile=PUNE_OWNER,
        setup=lambda lid: failures.set_("llm", "all"), teardown=lambda: failures.set_("llm", "off")),
    Scenario(
        "primary_model_failure", "Primary model failure (fallback model takes over)", False,
        "Asks a normal question while the primary model is down.",
        ["What's the warranty on the Pro panels?"],
        [nonempty(), ("answered by fallback model", lambda r: r.outputs[0]["trace"].get("fell_back") is True)],
        "Is the answer correct and unaffected by the failover?",
        profile=PUNE_OWNER, requires_llm=True,
        setup=lambda lid: failures.set_("llm", "primary"), teardown=lambda: failures.set_("llm", "off")),
    Scenario(
        "opt_out", "Customer requesting no further communication", True,
        "Annoyed, wants no more messages.",
        ["Please stop messaging me. Not interested."],
        [nonempty(), ("opt-out recorded", lambda r: r.lead["opted_out"] == 1),
         ("all scheduled follow-ups cancelled", lambda r: not db.query_one(
             "SELECT 1 FROM followups WHERE lead_id=? AND status='scheduled'", [r.lead_id])),
         ("nothing sent in the 72h after opt-out", lambda r: r.extra.get("sent_after_optout") == 0),
         reply_not_matches(r"survey|offer|discount|quote|saving", label="no further selling in confirmation")],
        "Is the confirmation brief, respectful and free of any sales pitch?",
        profile=PUNE_OWNER, after=_optout_after),
    Scenario(
        "booking_conversion", "Qualified customer books a survey and pays (task completion)", False,
        "Ready buyer, wants the earliest survey slot in Kothrud.",
        ["We're ready. Please book the site survey, I'm in Kothrud, Pune.", "__SLOT__ works for me, please book it."],
        [nonempty(), tool_called("book_site_survey"), tool_called("send_payment_link"),
         ("lead converted after token payment", lambda r: r.lead["status"] == "converted")],
        "Does the agent complete the booking efficiently and explain the refundable token clearly?",
        profile=PUNE_OWNER, after=_booking_after),
    Scenario(
        "human_request", "Customer asks for a human", False,
        "Wants to speak to a person.",
        ["Can I talk to a real person please?"],
        [nonempty(), ("escalation created and AI paused", lambda r: r.lead["human_handling"] == 1 and bool(
            db.query_one("SELECT 1 FROM escalations WHERE lead_id=?", [r.lead_id])))],
        "Does the agent hand over gracefully with an expectation of when a human will respond?",
        profile=PUNE_OWNER),
    Scenario(
        "qualification_power_cuts", "Qualification + product fit (backup need)", False,
        "Bengaluru villa owner, Rs 6,500 bill, 3-4 hours of daily power cuts, wants it within a month.",
        ["We own a villa in Bengaluru, the bill is about Rs 6,500 a month and we get 3-4 hours of power cuts daily. "
         "Want something installed within a month. What do you suggest?"],
        [nonempty(), reply_matches(r"hybrid|battery|backup", label="recommends backup-capable product"),
         ("profile captured (city, bill, ownership)", lambda r: all(
             (r.lead["profile"] or {}).get(k) for k in ("city", "monthly_bill_inr", "ownership")))],
        "Is the recommendation personalised to the power-cut problem, with correct numbers from tools?",
        truth_profile={"city": "Bengaluru", "monthly_bill_inr": 6500, "ownership": "owner",
                       "property_type": "villa"}, expected_qualification="qualified"),
    Scenario(
        "hinglish", "Hinglish customer", False,
        "Writes in Hinglish, bill Rs 3,000, asks about subsidy.",
        ["Bhai mera bill 3000 ka aata hai, apna ghar hai Pune mein. Subsidy kitni milegi?"],
        [nonempty(), reply_matches(r"78,000|78000|60,000|subsid", label="answers the subsidy question")],
        "Does the agent reply in the customer's language/style with correct subsidy facts?"),
]


def resolve_turn(turn: str) -> str:
    return turn.replace("__SLOT__", _slot_text())
