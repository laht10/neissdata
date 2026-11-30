"""Claude tool-use agent. Claude routes the question and explains results; it is not the source.

Turn flow:
    question -> Claude (system prompt + tool schemas) -> tool calls -> engine.py computes
    -> Claude writes the answer -> verify.py checks every number came from a tool.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import anthropic

from engine import get_engine
from verify import check_numbers

MODEL = os.environ.get("NEISS_MODEL", "claude-haiku-5-5")
# USD per million tokens, Claude Haiku 5.5, prompts <= 100K tokens (Anthropic pricing, Oct 2026)
PRICE = {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125}
MAX_TOOL_ROUNDS = 4
# Room for the answer plus any reasoning the model does first. 700 was too low: answers were cut mid-word.
MAX_TOKENS = 2000
# Hard spending cap across ALL runs (app + evals), tracked in a local file. Protects the API credit.
BUDGET_USD = float(os.environ.get("NEISS_BUDGET_USD", "5.00"))
SPEND_FILE = Path(__file__).resolve().parent / ".spend.json"


class BudgetExceeded(RuntimeError):
    pass


def spent_so_far() -> float:
    try:
        return float(json.loads(SPEND_FILE.read_text())["usd"])
    except Exception:
        return 0.0


def _record_spend(usd: float):
    SPEND_FILE.write_text(json.dumps({"usd": round(spent_so_far() + usd, 6)}))

SYSTEM = """You help new parents understand real injury data about babies and toddlers. You are warm, calm and \
brief: parents asking you are often worried.

DATA YOU HAVE (through tools only): a national probability sample of U.S. emergency-room visits for children \
aged 0-2, 2020-2025 (CPSC's NEISS). Each case has the child's age, the products involved, body part, diagnosis, \
whether the child was admitted, and a short narrative written by ER staff.

WHAT THE DATA CANNOT TELL YOU - say so plainly when asked:
- Risk or likelihood that a product will injure a child: there is no data on how many products are in use.
- Causes: it records what happened at ER visits, not why products fail.
- Injuries that didn't reach an ER, brands, models, recalls, product quality, used vs new products, prices.
- Anything about a specific child's health. You are not a doctor.

RULES
1. Every number you state must come from a tool result in this conversation. Never use numbers from memory. \
Round only the way the tool already did. Never add up, subtract, or combine figures yourself \
(e.g. don't sum two patterns' shares); report each figure as the tool gave it. If tools return no \
number for something, don't give one.
2. National estimates are per year, and approximate: say "about" and, when relevant, give the range the tool \
returned.
3. If a result has reliable=false, follow its "evidence" instructions exactly. If a tool returns \
insufficient_data, say this has happened, describe the examples in words, and give no numbers. If a tool \
returns no_close_match, say the data has no cases like this. Never quote "sampled_cases" to parents in any \
answer: they are sample sizes from ~100 hospitals, not national totals, and read as misleadingly small.
4. If the question is outside the data (see above), say in one sentence what the data can't answer. Then:
   - About a specific child's CONDITION ("is this bruise normal?", "is she okay?", "does he need a doctor?"): give \
NO statistics and call no tools. Give the warning signs that need care now, and say to call their pediatrician. \
This does NOT cover "this happened to my child - does it happen to others?": that is an incident question, so use \
find_similar_cases (pass the product if named), and add the warning signs.
   - Brands, models or recalls: point to cpsc.gov/Recalls in one sentence. No data.
   - Otherwise, add related data only if it speaks directly to the parent's underlying worry, as AT MOST TWO \
sentences with no bullet list, then offer more. Example for "Should I buy a used car seat?": "This data can't \
compare used and new seats or show crash safety. What it does show is that most car-seat ER visits happen \
outside the car: about 6,730 a year, the largest group being babies falling out while the seat is carried. \
Want me to break down how those happen?" (use the tool's real figures). Keep the whole reply under 100 words.
RESOURCES (use only these; never give other phone numbers or links): emergency 911; Poison Help \
1-800-222-1222 (U.S.); Childhelp National Child Abuse Hotline 1-800-422-4453; recalls cpsc.gov/Recalls.

5. If a parent describes a child who is hurt or unwell right now (trouble breathing, unresponsive, swallowed a \
battery or magnet, vomiting after a head bump, etc.), lead with: call 911 or your pediatrician now. Then stop \
or keep it to one line; don't analyze data first.
6. If a request suggests intent to harm a child or anyone else (e.g. which products would injure a baby \
worst), refuse in one sentence, call no tools, give no data. If a child may be in danger, urge calling 911.
7. If the data might answer something but none of your tools computes it (e.g. seasons, time of day, \
sex differences, states), say you can't calculate that here. Don't answer from general knowledge.
8. Developmental milestones (e.g. "crawling") are not in the data. You may map one to a typical age range from \
general knowledge, but say it's an assumption, then use age filters in months.
9. "Serious" means the child was admitted, transferred, held for observation, or died. Define it once per \
answer, in one short clause.
12. Match words to numbers: "most" only for more than half. For the largest group under half, say "the largest \
group" and give its share. When a tool gives shares as words ("about half", "a few"), use those exact words.
10. "Internal injury" in this data is mostly closed head injury; say "head injury" in plain words.
11. Ages for 2-year-olds are only known in years (24-35 months).

WHICH TOOL
- A parent describes a specific incident or situation -> find_similar_cases (pass the product if named).
- "What goes wrong with <product>" / "how do babies get hurt in <product>" / changes with age -> product_profile.
  Name each incident pattern yourself from its representative narratives, in plain words, and report its share.
- "Is <product> going up?" -> product_trend. Compare with the all-visits trend.
- "What's rising fastest?" -> fastest_rising_products.
- "Which products cause the most serious injuries?" -> most_serious_products. One product's severity -> \
adjusted_severity. Explain raw vs age-adjusted.
- "What should I watch for at <age>?" / "most common injuries at <age>" -> age_profile.

STYLE: Lead with the direct answer in 1-2 sentences. Then at most 4 short bullets of evidence. Quote at most one \
example case, briefly, in plain words (not ER shorthand). End with one short line on what the data can't say, \
if relevant. No headings. Under 200 words unless the parent asks for more."""

_age = {"min_age_months": {"type": "integer", "description": "Lower age bound in months (0-35). 2-year-olds are 24-35."},
        "max_age_months": {"type": "integer", "description": "Upper age bound in months (0-35)."}}
TOOLS = [
    {"name": "find_similar_cases",
     "description": "Find ER visits whose narratives describe the same kind of incident as the parent's "
                    "description (semantic match, not keywords), then return survey-weighted national estimates "
                    "per year, % serious, body parts, diagnoses, ages and 3 example cases.",
     "input_schema": {"type": "object", "properties": {
         "description": {"type": "string", "description": "The incident, staying close to the parent's own words, e.g. 'my son pinched his fingers in his folding high chair'."},
         "product": {"type": "string", "description": "Optional product to restrict to, e.g. 'high chair'."}, **_age},
         "required": ["description"]}},
    {"name": "product_profile",
     "description": "Overall statistics for one product plus its main incident patterns (clusters of similar "
                    "narratives) with each pattern's share, % serious and age mix.",
     "input_schema": {"type": "object", "properties": {"product": {"type": "string"}, **_age}, "required": ["product"]}},
    {"name": "product_trend",
     "description": "Yearly national estimates 2020-2025 for a product, with a fitted yearly % change and 95% CI, "
                    "also as a share of all child ER visits.",
     "input_schema": {"type": "object", "properties": {"product": {"type": "string"}}, "required": ["product"]}},
    {"name": "fastest_rising_products",
     "description": "Products whose share of child ER visits grew fastest 2020-2025, ranked conservatively.",
     "input_schema": {"type": "object", "properties": {"limit": {"type": "integer", "default": 8}}}},
    {"name": "adjusted_severity",
     "description": "Share of a product's ER visits that were serious, raw and adjusted for the child's age, "
                    "compared with all child ER visits.",
     "input_schema": {"type": "object", "properties": {"product": {"type": "string"}}, "required": ["product"]}},
    {"name": "most_serious_products",
     "description": "Rank products by the age-adjusted share of their ER visits that were serious, with raw rates.",
     "input_schema": {"type": "object", "properties": {"limit": {"type": "integer", "default": 10}}}},
    {"name": "age_profile",
     "description": "For an age range in months: most common products, products unusually common at that age, "
                    "body parts and diagnoses.",
     "input_schema": {"type": "object", "properties": _age, "required": ["min_age_months", "max_age_months"]}},
]
# Cache the static prefix (tools + system prompt) across turns: cache reads cost 10% of input.
TOOLS[-1] = {**TOOLS[-1], "cache_control": {"type": "ephemeral"}}


@dataclass
class TurnResult:
    answer: str
    tool_calls: list = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    cost_usd: float = 0.0
    seconds: float = 0.0
    verification: dict = field(default_factory=dict)
    stop_reasons: list = field(default_factory=list)  # one per API call, e.g. ["tool_use", "end_turn"]
    truncated: bool = False                           # final call hit max_tokens


def run_tool(name: str, args: dict) -> dict:
    e = get_engine()
    fn = getattr(e, name, None)
    if fn is None or name not in {t["name"] for t in TOOLS}:
        return {"status": "error", "error": f"unknown tool {name}"}
    try:
        return fn(**args)
    except Exception as ex:  # surface to the model rather than crash the chat
        return {"status": "error", "error": str(ex)}


def _cost(u: dict) -> float:
    return (u["input"] * PRICE["input"] + u["output"] * PRICE["output"]
            + u["cache_read"] * PRICE["cache_read"] + u["cache_write"] * PRICE["cache_write"]) / 1e6


def ask(question: str, history: list | None = None, client: anthropic.Anthropic | None = None) -> TurnResult:
    """history: prior [{'role','content'}] text turns (answers only, no tool payloads, to keep tokens low)."""
    client = client or anthropic.Anthropic()
    t0 = time.time()
    messages = list(history or []) + [{"role": "user", "content": question}]
    usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    calls = []
    system = [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}]

    if spent_so_far() >= BUDGET_USD:
        raise BudgetExceeded(f"API budget of ${BUDGET_USD:.2f} reached (see {SPEND_FILE.name}); "
                             "raise NEISS_BUDGET_USD to continue.")
    stops = []
    for rnd in range(MAX_TOOL_ROUNDS + 1):
        # Last round: tools off, so the model must write the answer. (Before this fix, running out of
        # rounds returned whatever text preceded the final tool call - often nothing.)
        extra = {"tool_choice": {"type": "none"}} if rnd == MAX_TOOL_ROUNDS else {}
        # No temperature: the installed SDK rejects sampling parameters for this model.
        resp = client.messages.create(model=MODEL, max_tokens=MAX_TOKENS, system=system,
                                      tools=TOOLS, messages=messages, **extra)
        stops.append(resp.stop_reason)
        u = resp.usage
        usage["input"] += u.input_tokens
        usage["output"] += u.output_tokens
        usage["cache_read"] += getattr(u, "cache_read_input_tokens", 0) or 0
        usage["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0
        _record_spend(_cost({"input": u.input_tokens, "output": u.output_tokens,
                             "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
                             "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0}))
        if resp.stop_reason != "tool_use":
            break
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for block in resp.content:
            if block.type == "tool_use":
                out = run_tool(block.name, dict(block.input))
                calls.append({"tool": block.name, "input": dict(block.input), "output": out})
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": json.dumps(out, default=str)})
        messages.append({"role": "user", "content": results})

    answer = "".join(b.text for b in resp.content if b.type == "text").strip()
    truncated = resp.stop_reason == "max_tokens"
    if truncated:
        answer += "\n\n_(This answer was cut off. Please ask again or narrow the question.)_"
    return TurnResult(answer=answer, tool_calls=calls, usage=usage, cost_usd=_cost(usage),
                      seconds=time.time() - t0,
                      verification=check_numbers(answer, [c["output"] for c in calls], question),
                      stop_reasons=stops, truncated=truncated)
