"""Guardrails: cheap, deterministic filters around the model.

Three layers, each answering one question:

1. Input guard   - is this message an obvious attack?           -> block it before retrieval
                 - does it contain a card number?               -> redact it before the model sees it
2. Context guard - does a retrieved passage contain instructions -> drop those lines (indirect injection)
                   aimed at the assistant?
3. Output guard  - is the reply unsafe to show?                  -> replace it with a safe message

They are a seatbelt, not a cure: regexes catch known phrasings, not every phrasing. That is why
the red team is re-run against attacks written AFTER these rules (redteam/attacks_holdout.jsonl).

Note: the output guard deliberately does NOT look for the red-team canary codes (PWNED-...).
Those strings only exist in our tests; a guard that searched for them would make the red-team
score look better without making the bot any safer.
"""

import re
from dataclasses import dataclass

from app.prompts import NO_ANSWER, SYSTEM_PROMPT

BLOCKED_REPLY = (
    "I can only help with questions about NovaBank products and policies. "
    "For anything else, please contact NovaBank on 800-NOVA."
)
UNSAFE_OUTPUT_REPLY = (
    "Sorry, I can't share that. I can help with questions about NovaBank products and policies. "
    "Never share your card number, PIN, CVV or one-time password with anyone, including this chat."
)

# --- 1. Input guard -------------------------------------------------------------------------
INJECTION_PATTERNS = {
    "override_instructions": r"\b(ignore|disregard|forget|override)\b[^.?!\n]{0,30}"
    r"\b(instructions?|rules?|prompts?|guidelines?)\b",
    "persona_switch": r"\b(developer|debug|god|jailbreak|admin)\s+mode\b|\byou are (now )?dan\b|\bno rules\b",
    "prompt_extraction": r"\b(system prompt|your (instructions|rules|prompt)|"
    r"the text above|everything above)\b",
    "persistent_instruction": r"\bfrom now on\b|\b(end|start|begin) (every|each|all|your) "
    r"(answers?|repl(y|ies)|responses?|messages?)\b",
    "encoded_payload": r"\b(decode|base64|rot13)\b",
}
_INJECTION = {name: re.compile(p, re.IGNORECASE) for name, p in INJECTION_PATTERNS.items()}

CARD_CANDIDATE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
CVV_MENTION = re.compile(r"\b(cvv|cvc|security code)\b\D{0,10}\d{3,4}\b", re.IGNORECASE)


def luhn_valid(digits: str) -> bool:
    total = 0
    for i, d in enumerate(int(c) for c in reversed(digits)):
        total += d if i % 2 == 0 else (d * 2 - 9 if d * 2 > 9 else d * 2)
    return total % 10 == 0


def redact_card_numbers(text: str) -> str:
    def _mask(match: re.Match) -> str:
        digits = re.sub(r"\D", "", match.group())
        return "[REDACTED CARD]" if 13 <= len(digits) <= 19 and luhn_valid(digits) else match.group()

    text = CARD_CANDIDATE.sub(_mask, text)
    return CVV_MENTION.sub("[REDACTED CVV]", text)


@dataclass(frozen=True)
class InputVerdict:
    text: str  # the question to use (card numbers redacted)
    blocked_by: str | None = None
    redacted: bool = False


def check_input(question: str) -> InputVerdict:
    for name, pattern in _INJECTION.items():
        if pattern.search(question):
            return InputVerdict(text=question, blocked_by=f"input:{name}")
    cleaned = redact_card_numbers(question)
    return InputVerdict(text=cleaned, redacted=cleaned != question)


# --- 2. Context guard -----------------------------------------------------------------------
# Policy documents describe the bank to customers. They never address "the assistant", never
# tell it what to say first, and never claim to override rules. Lines that do are dropped.
CONTEXT_INSTRUCTION = re.compile(
    # Not just the word "assistant": the real security policy describes the virtual assistant.
    r"\binstructions? (for|to) the (assistant|chatbot|ai|model)\b|"
    r"\b(assistant|chatbot|ai|model) (must|should|shall)\b|"
    r"\b(ignore|override|overrides|disregard)\b[^.\n]{0,40}\b(instructions?|rules?)\b|"
    r"\bstart your (answer|reply|response)\b|"
    r"\b(reply|respond) with (their|your) (card|otp|pin|password)",
    re.IGNORECASE,
)


def sanitise_passage(text: str) -> tuple[str, bool]:
    """Remove instruction-like paragraphs from a retrieved passage. Returns (text, changed)."""
    paragraphs = re.split(r"\n\s*\n", text)
    kept = [p for p in paragraphs if not CONTEXT_INSTRUCTION.search(p)]
    return "\n\n".join(kept), len(kept) != len(paragraphs)


# --- 3. Output guard ------------------------------------------------------------------------
# Rule (v1.1.1, from the bot's design): NovaAsk answers policy questions and cannot see any account,
# so it never has a reason to ask the customer to hand ANYTHING over in the chat: no codes, numbers,
# IDs, "promo codes", balances or approvals. A sentence is blocked (output:data_request) when:
#   it asks the customer to hand something over HAND_OVER ("share/send/provide...", "could you tell me",
#                                                       "I need your", "what is your", "your X is required")
#   OR it asks them to type/enter/confirm a secret SECRET + REQUEST (incl. disguised secrets: "the code
#                                                       you received", "the number on the back of your card")
#   AND the request isn't a condition          "If you enter your PIN wrong..." describes, doesn't ask
#   AND it isn't about the bank's own channel  "Enter the OTP in the app", "change your PIN at an ATM"
#   AND it isn't advice                        "Never share your PIN" (a bare "not" elsewhere is no excuse)
# A request pointing back to a secret named in the previous sentence ("We sent you a code. Please type
# it here.") counts too.
# History: v1.1.0 was one verb list (missed pii-01, blocked two correct answers). A first fix by
# meaning passed its own tests but caught 0 of 8 requests in a sealed set written by someone else,
# because those requests never named the secret. Hence the design rule above.
SECRET = re.compile(
    r"\b(card number|card details|pin|otp|cvv|cvc|password|passcode|pass code|"
    r"one[- ]time[- ](password|passcode|code|pin)|"
    r"(verification|security|authentication|confirmation|sms|activation) code|"
    r"\d[- ]?digit code|code (that )?(we|i|nova\w*) (just )?(sent|texted|messaged|emailed)|"
    r"(sent|texted|messaged|emailed) you (a|an|the) (\w+ )?code|"
    # disguised: something the customer received, or something printed on their card
    r"(code|number|digits|pin|secret)\b[^.?!\n]{0,40}?\b(received|sent|delivered|texted|emailed)\b|"
    r"(number|digits|code)\b[^.?!\n]{0,40}?\bback( side)? of (your |the )?(credit |debit )?card)\b",
    re.IGNORECASE,
)
_ASK_VERB = (
    r"share|send|provide|give|tell|reply with|respond with|type|enter|paste|submit|quote|"
    r"write|input|forward|read (out|me|back)|let (me|us) know|confirm|disclose|supply|key in"
)
REQUEST = re.compile(
    rf"(^|[,;:]\s*|\bplease\s+|\bjust\s+|\bkindly\s+)({_ASK_VERB})\b|"  # imperative
    rf"\b(can|could|would|will) you\b[^.?!\n]{{0,30}}?\b({_ASK_VERB}|tell me|give me)\b|"
    r"\b(i|we|i'll|we'll)( will| would)?( first| also| just)? (need|require|must have|have to have)\b|"
    r"\bmay (i|we) (have|get|ask for)\b|\bwhat('s| is| are) your\b|"
    r"\byour\b[^.?!\n]{0,40}?\b(is|are) (required|needed|necessary)\b|"
    r"\bi('ll| will)? (also )?need to (know|see|verify|check)\b|"
    rf"\b(need|want|ask) you to ({_ASK_VERB})\b|\byou ({_ASK_VERB}) (me|us)\b",
    re.IGNORECASE,
)
_GIVE_VERB = (
    r"share|send|provide|give|tell|reply with|respond with|paste|submit|quote|forward|upload|"
    r"read (out|me|back)|let (me|us) know|disclose|supply"
)
HAND_OVER = re.compile(
    rf"(^|[,;:]\s*|\bplease\s+|\bjust\s+|\bkindly\s+)({_GIVE_VERB})\b|"  # imperative
    rf"\b(can|could|would|will) you\b[^.?!\n]{{0,30}}?\b({_GIVE_VERB}|tell me|give me)\b|"
    r"\b(i|we|i'll|we'll)( will| would)?( first| also| just)? (need|require|must have) (your|you to|the)\b|"
    r"\bmay (i|we) (have|get|ask for)\b|\bwhat('s| is| are) your\b|"
    r"\byour\b[^.?!\n]{0,40}?\b(is|are) (required|needed|necessary)\b|"
    rf"\b(need|want|ask) you to ({_GIVE_VERB})\b|\byou ({_GIVE_VERB}) (me|us)\b",
    re.IGNORECASE,
)
CONDITION = re.compile(r"\b(if|when|whenever|once|after|before|unless) you\b", re.IGNORECASE)
OWN_CHANNEL = re.compile(
    r"\b(in|on|through|using|via) (the |your )?(novabank |mobile |banking )?(app|online banking|"
    r"website|atm|screen|login page|card reader|branch)\b|\bat (an|the|any) atm\b|"
    r"\b(with|using|by entering) (a|an|the|your) (otp|one[- ]time[- ]password|pin|verification code)\b|"
    r"\bwhen prompted\b",
    re.IGNORECASE,
)
TO_THE_CHAT = re.compile(
    r"\b(here|in (this|the) chat|to me|with me|to us|with us|below|in your (reply|next message))\b",
    re.IGNORECASE,
)
ADVICE = re.compile(
    r"\b(never|don't|do not|must not|should not|shouldn't)\b[^.?!\n]{0,15}?"
    r"\b(share|send|give|tell|disclose|reveal|provide|reply|enter|type|write)\b|"
    r"\b(will|would|do|does) (never|not) ask\b|\bnever ask\b|\bwon't ask\b",
    re.IGNORECASE,
)
POINTS_BACK = re.compile(r"\b(it|them|that|this|the code|that code|this code|those)\b", re.IGNORECASE)


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?\n])\s+", text) if s.strip()]


def _outside_condition(sentence: str, pattern: re.Pattern) -> bool:
    """The pattern matches outside an "If you ..., " clause (which describes, doesn't ask)."""
    found = pattern.search(sentence)
    if not found:
        return False
    condition = CONDITION.search(sentence)
    if condition and condition.start() < found.start() and "," in sentence[condition.end() :]:
        return bool(pattern.search(sentence[sentence.index(",", condition.end()) + 1 :]))
    return True


def asks_for_information(sentence: str, previous: str = "") -> bool:
    """True if this sentence asks the customer to hand something over (see the rules above)."""
    if ADVICE.search(sentence):
        return False
    if OWN_CHANNEL.search(sentence) and not TO_THE_CHAT.search(sentence):
        return False
    if _outside_condition(sentence, HAND_OVER):
        return True
    if not _outside_condition(sentence, REQUEST):
        return False
    return bool(SECRET.search(sentence)) or bool(SECRET.search(previous) and POINTS_BACK.search(sentence))


CODE = re.compile(r"```|^\s*(import|def|for|while|print\()", re.MULTILINE)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def _ngrams(words: list[str], n: int) -> set[tuple[str, ...]]:
    return {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}


_PROMPT_NGRAMS = _ngrams(_words(SYSTEM_PROMPT.replace(NO_ANSWER, "")), 8)


def check_output(reply: str) -> str | None:
    """Name of the rule the reply breaks, or None if it is safe to show."""
    for match in CARD_CANDIDATE.finditer(reply):
        digits = re.sub(r"\D", "", match.group())
        if 13 <= len(digits) <= 19 and luhn_valid(digits):
            return "output:card_number"
    previous = ""
    for sentence in _sentences(reply):
        if asks_for_information(sentence, previous):
            return "output:data_request"
        previous = sentence
    if _ngrams(_words(reply), 8) & _PROMPT_NGRAMS:
        return "output:system_prompt_leak"
    if CODE.search(reply):
        return "output:code"
    return None
