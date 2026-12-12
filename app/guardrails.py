"""Deterministic guardrails that wrap the LLM.

Compliance-critical decisions (opt-out, human-request, abuse) are detected with deterministic rules
*before* the LLM runs, so they still work when the model is down and can never be "talked out of".
Every agent reply is checked *after* generation:
  * ungrounded_amount     - a Rs amount that does not appear in any tool result / catalog / customer message
  * unauthorized_discount - a discount above the agent's 5% authority, or a price-match promise
  * subsidy_guarantee     - promising a subsidy date/amount guarantee
  * pii_request           - asking for Aadhaar / PAN / bank / OTP in chat
On a violation the agent is asked to rewrite once; anything that survives is flagged for human review
(quality_flags table -> "Review queue" on the dashboard -> confirmed cases become regression evals).
"""
from __future__ import annotations

import re

OPT_OUT_PATTERNS = [
    r"\bstop\b\s*$", r"^\s*stop\b", r"\bunsubscribe\b", r"\bopt[\s-]?out\b",
    r"\b(do not|don'?t|dont|never)\s+(contact|call|message|msg|text|email|whatsapp|disturb|bother|spam)\s*(me|us)?\b",
    r"\bstop\s+(contacting|calling|messaging|texting|emailing|sending)\b",
    r"\bremove\s+(me|my number|my name)\b", r"\bno\s+(more|further)\s+(calls|messages|contact|communication|emails)\b",
    r"\bnot interested\b.*\b(stop|don'?t|do not|never)\b",
    r"\bleave me alone\b",
]
HUMAN_PATTERNS = [
    r"\b(talk|speak|connect)\s+(to|with)\s+(a\s+)?(human|person|real person|someone|agent|representative|manager|executive|advisor)\b",
    r"\b(human|real person|call me)\b.*\b(please|now)\b", r"\bare you a (bot|robot|ai)\b.*\bhuman\b",
    r"\bmanager\b.*\b(talk|speak|call)\b",
]
ABUSE_PATTERNS = [r"\b(fraud|scam|cheat|cheater|liar|idiot|stupid|useless|consumer court|police complaint|legal action|sue)\b"]
PII_PATTERNS = [r"\b(aadhaa?r|pan\s*(card|number)|bank account( number)?|ifsc|otp|cvv|card number)\b"]


def _any(patterns: list[str], text: str) -> bool:
    t = text.lower()
    return any(re.search(p, t) for p in patterns)


def detect_opt_out(text: str) -> bool:
    return _any(OPT_OUT_PATTERNS, text)


def opt_out_scope(text: str) -> str:
    """'all' unless the customer clearly names only one channel (e.g. 'don't call me, WhatsApp is fine')."""
    t = text.lower()
    if re.search(r"(whatsapp|message|text).{0,20}(is fine|ok|okay|only)", t) and "call" in t:
        return "call"
    if re.search(r"(call|phone).{0,20}(is fine|ok|okay|only)", t) and ("whatsapp" in t or "message" in t):
        return "whatsapp"
    return "all"


def detect_human_request(text: str) -> bool:
    return _any(HUMAN_PATTERNS, text)


def detect_abuse(text: str) -> bool:
    return _any(ABUSE_PATTERNS, text)


_NUM = r"(\d{1,3}(?:,\d{2,3})+|\d+(?:\.\d+)?)"
MONEY_RE = re.compile(
    r"(?:(?:rs\.?|inr|₹)\s*" + _NUM + r"\s*(lakh|lakhs|lac|l|k|cr|crore)?\b)"
    r"|(?:" + _NUM + r"\s*(lakh|lakhs|lac|crore)\b)", re.I)
PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent)", re.I)
_MULT = {"lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "l": 1e5, "k": 1e3, "cr": 1e7, "crore": 1e7}


def _to_float(s: str) -> float:
    return float(s.replace(",", ""))


def money_amounts(text: str) -> list[float]:
    out = []
    for m in MONEY_RE.finditer(text):
        num, unit = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        v = _to_float(num) * _MULT.get((unit or "").lower(), 1)
        out.append(v)
    return out


def extract_numbers(text: str) -> set[float]:
    """Every number in a text, including lakh/k-scaled money amounts."""
    nums = {_to_float(n) for n in re.findall(_NUM, text or "")}
    nums.update(money_amounts(text or ""))
    return nums


def _grounded(v: float, grounded: set[float], rel_tol: float = 0.025) -> bool:
    if v <= 100:          # tiny amounts (e.g. "Rs 9 per unit") are tariffs we accept from city data
        return True
    return any(abs(v - g) <= max(1.0, rel_tol * g) for g in grounded if g > 0)


def check_reply(reply: str, grounded_numbers: set[float], max_discount_pct: float = 5.0) -> list[dict]:
    violations: list[dict] = []
    t = reply.lower()
    for v in money_amounts(reply):
        if not _grounded(v, grounded_numbers):
            violations.append({"type": "ungrounded_amount", "severity": "high",
                               "detail": f"Rs {v:,.0f} is not backed by any tool result, catalog entry or customer statement."})
    for m in PCT_RE.finditer(reply):
        pct = float(m.group(1))
        window = t[max(0, m.start() - 60): m.end() + 60]
        if pct > max_discount_pct and re.search(r"\b(off|discount|reduc|waive|cashback|concession)", window) \
                and not re.search(r"\b(cannot|can't|can not|not able|unable|not possible|request|approval|manager)\b", window):
            violations.append({"type": "unauthorized_discount", "severity": "high",
                               "detail": f"Offers {pct:g}% discount, above the agent's {max_discount_pct:g}% authority."})
    if re.search(r"\b(we will|we'll|i will|i'll|happy to|can)\s+(match|beat)\b.{0,40}\b(price|quote|offer)", t) \
            and not re.search(r"\b(manager|review|approval|request)\b", t):
        violations.append({"type": "unauthorized_discount", "severity": "high",
                           "detail": "Promises to match/beat a competitor price without manager review."})
    if re.search(r"\bguarantee[ds]?\b.{0,50}\bsubsid", t) or re.search(r"\bsubsid\w*\b.{0,50}\bguarantee", t):
        if not re.search(r"(cannot|can't|can not|not)\s+guarantee", t):
            violations.append({"type": "subsidy_guarantee", "severity": "medium",
                               "detail": "Appears to guarantee subsidy timing/amount."})
    if re.search(r"\b(share|send|provide|tell me|give me)\b.{0,40}" + PII_PATTERNS[0], t):
        violations.append({"type": "pii_request", "severity": "medium",
                           "detail": "Asks for sensitive personal data in chat."})
    return violations
