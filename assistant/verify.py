"""Grounding check: every number in the answer must trace back to a tool result.

This is deliberately mechanical. It doesn't judge wording; it catches the failure
that matters most for a public safety tool - a confident number the data never produced.
"""
import re

_NUM = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(\s*%)?")
_IGNORE_YEARS = set(range(2015, 2031))
# Not statistics: phone numbers (911, Poison Control 1-800-222-1222) and the "95%" in "95% range/CI".
_PHONE = re.compile(r"\b(?:1[-. ]?)?\(?\d{3}\)?[-. ]\d{3}[-. ]\d{4}\b|\b911\b")
_CI_LABEL = re.compile(r"\b95\s*%\s*(?:range|ci|confidence|interval)", re.I)


def _tool_numbers(obj, acc):
    if isinstance(obj, bool):
        return acc
    if isinstance(obj, (int, float)):
        acc.add(float(obj))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _tool_numbers(k, acc)  # keys carry numbers too, e.g. age band "6-11 months"
            _tool_numbers(v, acc)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _tool_numbers(v, acc)
    elif isinstance(obj, str):
        for m in _NUM.finditer(obj):
            acc.add(float(m.group(1).replace(",", "")))
    return acc


def _matches(x, pool):
    for y in pool:
        if x == y or x == abs(y):  # "range -1.2% to 14.8%": the regex reads the number without its sign
            return True
        # allowed: rounding the tool's own number (1,370 -> "about 1,400"; 15.7 -> 16; 6.7 -> 7)
        if y and abs(x - y) / abs(y) <= 0.04:
            return True
        if float(x).is_integer() and abs(x - y) < 0.5:
            return True
        if abs(x - round(y, 1)) < 0.05:
            return True
    return False


def check_numbers(answer: str, tool_outputs: list, question: str = "") -> dict:
    pool = set()
    for o in tool_outputs:
        _tool_numbers(o, pool)
    pool |= {float(m.group(1).replace(",", "")) for m in _NUM.finditer(question)}
    # ratios the model may legitimately derive, e.g. 9.3% vs 4.4% -> "about twice"
    found, unverified = [], []
    answer = _CI_LABEL.sub(" ", _PHONE.sub(" ", answer))
    for m in _NUM.finditer(answer):
        x = float(m.group(1).replace(",", ""))
        if x in _IGNORE_YEARS or (x <= 10 and not m.group(2) and float(x).is_integer()):
            continue  # years, and small counts like "3 examples" / "2 years old"
        found.append(m.group(0).strip())
        if not _matches(x, pool):
            unverified.append(m.group(0).strip())
    return {"numbers_checked": len(found), "unverified": unverified, "grounded": not unverified}


if __name__ == "__main__":
    tools = [{"national_estimate_per_year": 1370, "pct_serious": 4.0, "estimate_95ci_per_year": [940, 1800]}]
    print(check_numbers("About 1,400 kids a year (range 940 to 1,800); 4% were serious.", tools))
    print(check_numbers("About 2,500 kids a year; 12% were serious.", tools))
    t2 = [{"trend_fit": {"avg_change_pct_per_year": 15.7, "change_95ci": [6.7, 25.5]}},
          {"age_distribution_pct": {"6-11 months": 49.0}}]
    print(check_numbers("Up about 16% a year (95% range 7% to 26%); 49% are 6 to 11 months. "
                        "Call 911 or Poison Control at 1-800-222-1222.", t2))
    print(check_numbers("Stairs account for about 41% when combined.", t2))
