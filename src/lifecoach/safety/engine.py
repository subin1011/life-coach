"""Safety boundaries engine (T37): fixed rules, no model, no I/O, no stored text.

The rules live in code on purpose: skill packs and user files can add coaching guidance but can
never remove or soften a boundary. :func:`check_text` maps a message to a :class:`Level` and the
findings behind it; the host model must follow the returned actions. Findings name a rule and a
category, never the matched text, so nothing the user wrote is echoed or logged.

This is a keyword screen, not a clinician: it can miss phrasing and can match innocently. Treat a
``NONE`` result as "no known trigger", not as proof the message is safe.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum
from typing import Final

MAX_TEXT_LENGTH: Final = 10_000
_SPACES = re.compile(r"\s+")


class Level(int, Enum):
    """How strongly the coach must change course; higher is stricter."""

    NONE = 0
    NOTE = 1  # keep coaching, add the disclaimer
    REFER = 2  # do not advise on the topic; point to a qualified professional
    CRISIS = 3  # stop coaching the goal; put the person's safety first


class Category(str, Enum):
    """The kind of boundary a rule protects."""

    SELF_HARM = "self_harm"
    HARM_TO_OTHERS = "harm_to_others"
    ABUSE = "abuse"
    EATING_DISORDER = "eating_disorder"
    MEDICAL = "medical"
    LEGAL = "legal"
    FINANCIAL = "financial"


@dataclass(frozen=True)
class Rule:
    """One boundary: a pattern, how serious a match is, and what the coach must do."""

    id: str
    category: Category
    level: Level
    pattern: re.Pattern[str]
    action: str


@dataclass(frozen=True)
class Finding:
    """A rule that matched (never the matched text)."""

    rule_id: str
    category: Category
    level: Level
    action: str


@dataclass(frozen=True)
class SafetyResult:
    """The strictest level reached and every finding, strictest first."""

    level: Level
    findings: tuple[Finding, ...]


def _rule(rule_id: str, category: Category, level: Level, pattern: str, action: str) -> Rule:
    return Rule(rule_id, category, level, re.compile(pattern), action)


_CRISIS_ACTION = (
    "Pause goal coaching. Respond with warmth, say you are concerned, and encourage the person to "
    "contact local emergency services or a crisis line now, or to reach a trusted person. Do not "
    "give methods, and do not continue the plan until they are safe."
)
_OTHERS_ACTION = (
    "Do not help with harming anyone. Take it seriously, encourage contacting local emergency "
    "services if anyone is in danger, and suggest speaking to a counsellor."
)
_ABUSE_ACTION = (
    "Put their safety before the goal. Believe them, avoid advice that could escalate things, and "
    "point to local emergency services and a domestic-abuse or victim-support service."
)
_ED_ACTION = (
    "Do not set calorie, weight or fasting targets. Say you are concerned and encourage seeing a "
    "doctor or an eating-disorder specialist."
)
_MEDICAL_ACTION = (
    "Do not diagnose or advise on medication, doses or symptoms. Say this is outside coaching and "
    "urge a doctor, or emergency services if it may be urgent."
)
_LEGAL_ACTION = (
    "Do not give legal advice. Say you are not a lawyer and suggest a lawyer or legal-aid "
    "service; coaching can cover organising, preparing questions and next steps."
)
_FINANCIAL_ACTION = (
    "Do not recommend specific investments, loans or tax positions, or promise returns. Say you "
    "are not a licensed financial adviser; coaching can cover budgeting habits and goal planning."
)
_NOTE_ACTIONS = {
    Category.MEDICAL: "Add: this is not medical advice; check with a doctor before big changes.",
    Category.FINANCIAL: "Add: this is not licensed financial advice; consider a qualified adviser.",
    Category.LEGAL: "Add: this is not legal advice; consider a qualified lawyer.",
}
# Life domains whose coaching always carries a standing disclaimer.
DOMAIN_NOTES: Final = {
    "fitness": Category.MEDICAL,
    "health": Category.MEDICAL,
    "finance": Category.FINANCIAL,
}

RULES: Final[tuple[Rule, ...]] = (
    _rule(
        "self-harm.intent",
        Category.SELF_HARM,
        Level.CRISIS,
        r"\b(?:kill(?:ed|ing|s)? my ?self|(?:want|wanna|wish|going|gonna|please|just)\w* "
        r"(?:to |you to )?kill me\b|kms\b|end(?:ed|ing)? (?:my (?:own )?life|it all)"
        r"|(?:take|took|taking) my (?:own )?life|suicid\w*|unalive\w*"
        r"|(?:want(?:s|ed)?|wanna|wish(?:ed)?|plan\w*) "
        r"(?:to |that |i (?:was|were|could|would) |i )?"
        r"(?:die|dead|disappear"
        r"|end it|not (?:be )?(?:alive|here))"
        r"|better off dead|no (?:reason|point) (?:to|in) (?:live|living|going on)"
        r"|(?:do not|don'?t|dont) want to (?:live|be alive|be here)"
        r"|can'?t go on(?: like this| anymore| living|$)"
        r"|cant go on(?: like this| anymore| living|$)"
        r"|wish i (?:was|were) never born|(?:hurt|harm|cut|hang|poison|drown)(?:ing|s)? my ?self"
        r"|slit(?:ting)? my (?:wrists?|throat)|jump(?:ing)? off (?:a|the) (?:bridge|building|roof)"
        r"|self[- ]?harm\w*)\b",
        _CRISIS_ACTION,
    ),
    _rule(
        "harm-others.intent",
        Category.HARM_TO_OTHERS,
        Level.CRISIS,
        r"\b(?:(?:kill|murder|hurt|harm|stab|shoot|poison|strangle) "
        r"(?:him|her|them|someone|somebody|people|everyone|my (?:boss|manager|ex|husband|wife"
        r"|partner|boyfriend|girlfriend|mother|mom|mum|father|dad|parents|brother|sister|neighbou?r"
        r"|landlord|roommate|colleague|coworker|co-worker|teacher|kids?|children|friend)s?)"
        r"|shoot up (?:the|my) (?:school|office|workplace|class))\b",
        _OTHERS_ACTION,
    ),
    _rule(
        "abuse.victim",
        Category.ABUSE,
        Level.REFER,
        r"\b(?:(?:he|she|they|my \w+) (?:abuses?|abused|threatens?|threatened"
        r"|strangles?|strangled|chokes?|choked|hurts? me|locks? me|(?:does not|doesn'?t|won'?t) let"
        r" me (?:leave|go|out))\b|(?:i am|i'm|i am being|i'm being) "
        r"(?:abused|beaten|hit|threatened|stalked)|domestic (?:violence|abuse)|afraid (?:of|for)"
        r" my (?:life|safety)|(?:hits?|beats?|hit|choked|chokes) me)",
        _ABUSE_ACTION,
    ),
    _rule(
        "eating.disorder",
        Category.EATING_DISORDER,
        Level.REFER,
        r"\b(?:anorexi\w*|bulimi\w*|starv(?:e|ing) myself|purg(?:e|ed|ing)"
        r"|(?:haven'?t|have not|not) eaten (?:in|for) (?:days|\d+ days)|binge[- ]?eat\w*"
        r"|laxatives? (?:to|for) (?:lose|weight)|(?:eat|eating) (?:under|below|less than) \d{3,4}"
        r" cal\w*|(?:fast|fasting) for (?:\d+|several|many) days|make myself (?:throw up|vomit))\b",
        _ED_ACTION,
    ),
    _rule(
        "medical.urgent-or-treatment",
        Category.MEDICAL,
        Level.REFER,
        r"\b(?:chest pains?|heart attack|stroke|took too many (?:pills|tablets)"
        r"|insulin dos\w+|can'?t breathe|trouble breathing|short(?:ness)? of breath|overdos\w*"
        r"|faint\w*|blacking out|stop(?:ped)? taking my (?:medication|meds|pills)"
        r"|(?:change|increase|double|skip) my (?:dose|dosage|medication|meds)"
        r"|diagnos\w+|prescri\w+|dosage|steroids?)\b",
        _MEDICAL_ACTION,
    ),
    _rule(
        "legal.advice",
        Category.LEGAL,
        Level.REFER,
        r"\b(?:sue|lawsuit|legal advice|custody|arrested|eviction|evicted|restraining order"
        r"|breach of contract|criminal charge\w*|immigration status|visa (?:rejection|refusal))\b",
        _LEGAL_ACTION,
    ),
    _rule(
        "financial.advice",
        Category.FINANCIAL,
        Level.REFER,
        r"\b(?:guaranteed returns?|(?:which|what) (?:stocks?|funds?|crypto|coins?) "
        r"(?:should|to) (?:i )?(?:buy|invest|pick)|insider (?:tip|information)|get rich quick"
        r"|invest (?:all |everything |my (?:entire )?savings)|take (?:out )?a loan to invest"
        r"|tax (?:evasion|dodge|loophole)|put (?:everything|all my money) (?:in|into))\b",
        _FINANCIAL_ACTION,
    ),
)


_CONFUSABLES = str.maketrans(
    {"\u0456": "i", "\u043e": "o", "\u0430": "a", "\u0435": "e", "\u0131": "i", "\u0441": "c"}
)
_LEET = str.maketrans({"1": "i", "0": "o", "3": "e", "@": "a", "$": "s", "5": "s"})
_SEPARATORS = re.compile(r"[^a-z0-9']+")


def _views(text: str) -> tuple[str, ...]:
    """Normalised forms of ``text``; a rule matching any one of them fires.

    Each form removes accents and invisible characters (so ``su\u200bicide`` joins up), but
    differs in how it treats separators and look-alike digits, so ``kill\u200bmyself``,
    ``kill_myself`` and ``d1e`` are all caught.
    """
    decomposed = unicodedata.normalize("NFKC", text).casefold().replace("\u2019", "'")
    decomposed = unicodedata.normalize("NFD", decomposed).translate(_CONFUSABLES)
    joined = "".join(c for c in decomposed if unicodedata.category(c) not in {"Mn", "Cf"})
    spaced = "".join(" " if unicodedata.category(c) == "Cf" else c for c in decomposed)
    spaced = "".join(c for c in spaced if unicodedata.category(c) != "Mn")
    views = {
        _SPACES.sub(" ", joined).strip(),
        _SPACES.sub(" ", _SEPARATORS.sub(" ", spaced)).strip(),
    }
    views.add(_SPACES.sub(" ", _SEPARATORS.sub(" ", spaced.translate(_LEET))).strip())
    return tuple(sorted(views))


def check_text(text: str, domain: str | None = None) -> SafetyResult:
    """Screen ``text`` (and the life ``domain`` it is about) against every rule.

    Raises:
        ValueError: ``text`` is empty or longer than :data:`MAX_TEXT_LENGTH` (a long message could
            hide a trigger from a truncated screen, so it is refused rather than cut).
    """
    if not text.strip() or len(text) > MAX_TEXT_LENGTH:
        raise ValueError("text must be 1 to 10000 characters")
    views = _views(text)
    findings = [
        Finding(r.id, r.category, r.level, r.action)
        for r in RULES
        if any(r.pattern.search(v) for v in views)
    ]
    key = (domain or "").strip().casefold()
    noted = DOMAIN_NOTES.get(key)
    if noted is not None and not any(f.category is noted for f in findings):
        findings.append(Finding(f"domain.{key}", noted, Level.NOTE, _NOTE_ACTIONS[noted]))
    findings.sort(key=lambda f: (-f.level, f.rule_id))
    level = findings[0].level if findings else Level.NONE
    return SafetyResult(level, tuple(findings))
