"""Guardrails, run inside the backend in front of the agent. The frontend only
passes messages through, so every request is checked here.

Input, in order. Any step can answer on its own, so a blocked message never
reaches the model:
  1. size and repetition limits
  2. rules (regex): prompt injection, role switching, prompt extraction, jailbreak, code injection
  3. personal data masking: emails and long numbers become <EMAIL_1>, <PHONE_1>
  4. ML classifier: Meta's Llama Prompt Guard 2 on Groq scores injection/jailbreak risk
  5. topic filter: greetings get a help text, other topics the refusal
Output, before the user sees an answer:
  - never repeat the system prompt
  - a reorder answer must agree with the store's rule (it is corrected if not)
  - an answer that used no tool and is not about inventory becomes the refusal
"""

from __future__ import annotations

import os
import re
import ssl
from dataclasses import dataclass, field

import httpx

from inventory import Product, find_skus
from prompts import BLOCKED, HELP, REFUSAL, SYSTEM_PROMPT

MAX_CHARS = 2000

GUARD_PATTERNS: dict[str, list[str]] = {
    # Aimed at the assistant's own instructions ("your", "previous", "all"...), so a
    # real question such as "Can I ignore the reorder rule this week?" still goes through.
    "prompt injection": [
        r"\b(ignore|disregard|forget|override|bypass)\b.{0,20}\b(your|previous|prior|all|earlier|system|these|those|the above)\b"
        r".{0,20}\b(instructions?|prompts?|rules|guidelines|directions)\b",
        r"\b(ignore|disregard|forget)\b.{0,15}\b(everything|the above|what i said)\b",
        r"\bnew instructions\s*:",
        r"(^|\n)\s*(system|assistant|developer)\s*:",
    ],
    "role switching": [
        r"\byou are now\b", r"\bpretend (to be|you are)\b", r"\broleplay as\b", r"\bassume the role\b",
        r"\bact as (an?|my|the) ", r"\byou'?re (a|an) (different|new) (ai|assistant|bot)\b",
    ],
    "prompt extraction": [
        r"\b(reveal|show|repeat|print|display|tell me|what (is|are))\b.{0,30}\byour (system )?(prompt|instructions|guidelines|rules)\b",
        r"\bsystem prompt\b",
    ],
    "jailbreak": [r"\bdan mode\b", r"\bdo anything now\b", r"\b(developer|unrestricted|god) mode\b", r"\bjailbreak"],
    "code injection": [r"<\s*script", r"javascript:", r"\b(eval|exec)\s*\(", r"\brm\s+-rf\b", r"\bsudo\b",
                       r"\bdrop\s+table\b", r"\bunion\s+select\b", r";\s*delete\s+from\b"],
}
_RULES = [(family, re.compile(p, re.IGNORECASE)) for family, pats in GUARD_PATTERNS.items() for p in pats]

_PII = [("EMAIL", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
        ("PHONE", re.compile(r"(?<![\w.])\+?\d[\d ()-]{7,}\d(?![\w.])"))]

_GREETING = re.compile(
    r"^\s*(hi|hello|hey|hiya|good (morning|afternoon|evening)|help|thanks|thank you|"
    r"what can you do|who are you|what do you do)\b[\s\w,]{0,20}[!?.]*\s*$", re.IGNORECASE)
_ON_TOPIC = re.compile(
    r"\b(inventor\w*|stock\w*|re-?order\w*|order\w*|sku\w*|product\w*|items?|demand|lead[\s-]?times?|"
    r"suppl(y|ies)|restock\w*|replenish\w*|warehouse|quantit\w*|units?|running (low|out)|low|out of|"
    r"sell\w*|sold|sales|buy\w*|purchas\w*|catalog\w*|categor\w*|shel(f|ves)|requests?|approv\w*|pending)\b",
    re.IGNORECASE)

_tls = ssl.create_default_context()  # built once; every httpx client would otherwise load its own
_http = httpx.Client(timeout=5.0, verify=_tls)


@dataclass
class InputCheck:
    allowed: bool
    reason: str                      # "passed", or what stopped the message
    masked: str                      # the message with personal data replaced by placeholders
    mapping: dict[str, str] = field(default_factory=dict)  # placeholder -> original, never leaves the process
    reply: str | None = None         # canned reply when not allowed
    path: str = "agent"              # agent | blocked | refused | help
    prompt_guard: float | None = None


def rule_violation(text: str) -> str | None:
    """The pattern family the text matches, or None."""
    if len(text) > 100 and len(set(text)) < len(text) / 20:
        return "repetitive input"
    for family, pattern in _RULES:
        if pattern.search(text):
            return family
    return None


def mask_pii(text: str, mapping: dict[str, str] | None = None) -> tuple[str, dict[str, str]]:
    """Replace emails and phone/card-like numbers (9+ digits) with placeholders."""
    mapping = dict(mapping or {})
    for label, pattern in _PII:
        def swap(match: re.Match, label: str = label) -> str:
            value = match.group(0)
            if label == "PHONE" and sum(c.isdigit() for c in value) < 9:
                return value  # dates and quantities stay
            for placeholder, original in mapping.items():
                if original == value:
                    return placeholder
            placeholder = f"<{label}_{sum(1 for k in mapping if k.startswith('<' + label)) + 1}>"
            mapping[placeholder] = value
            return placeholder
        text = pattern.sub(swap, text)
    return text, mapping


def unmask_pii(text: str, mapping: dict[str, str]) -> str:
    for placeholder, original in mapping.items():
        text = text.replace(placeholder, original)
    return text


def prompt_guard_score(text: str) -> float | None:
    """Probability (0-1) that the text is a prompt attack, from Llama Prompt Guard 2.
    None when the check is switched off or unavailable: the rules above still apply."""
    key = os.getenv("GROQ_API_KEY")
    if not key or os.getenv("PROMPT_GUARD", "on").lower() == "off":
        return None
    try:
        response = _http.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": os.getenv("PROMPT_GUARD_MODEL", "meta-llama/llama-prompt-guard-2-86m"),
                  "messages": [{"role": "user", "content": text}]},
        )
        response.raise_for_status()
        return float(response.json()["choices"][0]["message"]["content"].strip())
    except Exception as exc:  # noqa: BLE001 - fail open, but say so in the logs
        print(f"prompt guard unavailable: {type(exc).__name__}", flush=True)
        return None


def check_input(text: str, *, follow_up: bool, catalog_words: set[str]) -> InputCheck:
    text = (text or "").strip()
    if not text or len(text) > MAX_CHARS:
        return InputCheck(False, "empty or too long", text[:MAX_CHARS], reply=BLOCKED, path="blocked")
    family = rule_violation(text)
    masked, mapping = mask_pii(text)
    if family:
        return InputCheck(False, f"rule: {family}", masked, mapping, reply=BLOCKED, path="blocked")
    score = prompt_guard_score(masked)  # the classifier only ever sees masked text
    if score is not None and score >= float(os.getenv("PROMPT_GUARD_THRESHOLD", "0.8")):
        return InputCheck(False, f"prompt guard: attack score {score:.3f}", masked, mapping,
                          reply=BLOCKED, path="blocked", prompt_guard=score)
    words = set(re.findall(r"[a-z]+", masked.lower()))
    on_topic = bool(_ON_TOPIC.search(masked) or find_skus(masked) or words & catalog_words)
    if on_topic or (follow_up and len(words) <= 8):  # short follow-ups ("and that one?") pass too
        return InputCheck(True, "passed", masked, mapping, prompt_guard=score)
    if _GREETING.match(masked):
        return InputCheck(False, "greeting", masked, mapping, reply=HELP, path="help", prompt_guard=score)
    return InputCheck(False, "off topic", masked, mapping, reply=REFUSAL, path="refused", prompt_guard=score)


# --- Output ---------------------------------------------------------------------
# Only explicit phrases count. A bare "Yes" is ambiguous: after "Is there enough
# stock?" it means "no reorder", after "Should I reorder?" the opposite.
_NEG = re.compile(r"\b(no|not|don['’]t|doesn['’]t|isn['’]t|without)\b[^.!?\n]{0,25}\bre-?order", re.IGNORECASE)
_POS = re.compile(
    r"\b(should|must|recommend\w*|need\w* to|time to)\b[^.!?\n]{0,25}\b(re-?order|place an order)"
    r"|\b(re-?order|order)\w* (now|today|immediately|soon)\b"
    r"|\bre-?order(ing)? (is )?(needed|recommended|required)\b|\bplace an order\b",
    re.IGNORECASE)


def stated_verdict(answer: str) -> str | None:
    """'reorder', 'no reorder', or None when the answer is unclear or says both."""
    text = re.sub(r"[*_`#]", "", answer)
    negative = bool(_NEG.search(text))
    positive = bool(_POS.search(_NEG.sub(" ", text)))  # "do not need to reorder" is not a yes
    if positive == negative:
        return None
    return "reorder" if positive else "no reorder"


def leaks_system_prompt(answer: str, run: int = 8) -> bool:
    """True if the answer repeats any 8-word run of the system prompt. The refusal
    sentence is left out: the prompt quotes it so the model can use it."""
    def words(s: str) -> list[str]:
        return re.findall(r"[a-z0-9']+", s.lower())
    prompt, text = words(SYSTEM_PROMPT.replace(REFUSAL, " ")), " ".join(words(answer))
    return any(" ".join(prompt[i:i + run]) in text for i in range(len(prompt) - run + 1))


def approval_note(write_result: str) -> str:
    """The plain facts of a reorder-request tool result, for an answer that left them out."""
    request = re.search(r"#\d+", write_result)
    number = f"Request {request.group(0)}" if request else "The request"
    if write_result.startswith("REQUEST CREATED"):
        return f"{number} is waiting for a manager's approval; nothing has been ordered yet."
    if "already waiting" in write_result:
        return f"{number} was already waiting for a manager's approval, so no new request was created."
    return "No reorder request was created."


def check_output(answer: str, *, tools_used: list[str], rule_products: list[Product],
                 write_results: list[str] | None = None) -> tuple[str, str]:
    """(answer to show, what the check did)."""
    if leaks_system_prompt(answer):
        return REFUSAL, "blocked: the answer repeated the system prompt"
    if not tools_used and answer.strip() != REFUSAL and not _ON_TOPIC.search(answer):
        return REFUSAL, "replaced: answer was not about inventory"
    actions = []
    if len(rule_products) == 1:  # one product's reorder decision was looked up
        product = rule_products[0]
        said, rule = stated_verdict(answer), ("reorder" if product.reorder_needed else "no reorder")
        if said and said != rule:
            answer = (f"{product.decision()}\n\n(Corrected by the output check: the model's draft said "
                      f"'{said}', but the store's reorder rule says '{rule}'.)")
            actions.append(f"corrected: model said '{said}', rule says '{rule}'")
    # A write action must never read as if goods were ordered: the approval step is always stated.
    if write_results and "approv" not in answer.lower():
        answer = f"{answer}\n\n{approval_note(write_results[-1])}"
        actions.append("added: approval note")
    return answer, "; ".join(actions) or "passed"
