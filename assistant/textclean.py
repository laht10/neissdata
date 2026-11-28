"""Normalize NEISS ER narratives so embeddings capture *what happened*, not ER shorthand.

Two jobs:
1. Drop the diagnosis tail ("... DX: FRACTURED RADIUS"). The diagnosis is already a
   coded column; leaving it in makes "similar" mean "same diagnosis" instead of
   "same incident", and it would leak the label into anything that predicts it.
2. Expand clinical shorthand into plain English so a parent's wording ("my 9 month
   old son pinched his fingers") lands near the ER wording ("9MOM FINGER CAUGHT").
"""
import re

# Age/sex prefix: "9MOM", "2 YOF", "11 MONTH OLD FEMALE", "3WKF" ...
_AGE_SEX = re.compile(
    r"^\s*\d+\s*(?:-\s*)?(?:MO|MOS|MONTH|MONTHS|YO|YR|YRS|YEAR|YEARS|WK|WKS|WEEK|WEEKS|DAY|DAYS|D)"
    r"[\s-]*(?:OLD)?[\s-]*(?:M|F|MALE|FEMALE|BOY|GIRL)?\b[\s,.:;-]*",
    re.I,
)
# Diagnosis tail. "DX" / "D/X" / "DIAGNOSIS" followed by anything.
_DX = re.compile(r"\b(?:DX|D/X|DIAGNOSIS|DIAG)\b[\s:;.,-]*.*$", re.I | re.S)

_ABBREV = {
    r"\bPT\b": "patient", r"\bPTS\b": "patient's", r"\bPTA\b": "prior to arrival",
    r"\bC/O\b": "complains of", r"\bS/P\b": "after", r"\bW/\b": "with", r"\bW/O\b": "without",
    r"\bLOC\b": "loss of consciousness", r"\bCHI\b": "closed head injury",
    r"\bFB\b": "foreign body", r"\bLAC\b": "laceration", r"\bINJ\b": "injury",
    r"\bFX\b": "fracture", r"\bR\b": "right", r"\bL\b": "left", r"\bRT\b": "right", r"\bLT\b": "left",
    r"\bBIB\b": "brought in by", r"\bHX\b": "history", r"\bSTS\b": "states",
    r"\bMOM\b": "mother", r"\bGRANDMA\b": "grandmother", r"\bFT\b": "feet",
    r"\bINGESTED\b": "swallowed", r"\bNARE\b": "nostril", r"\bNARES\b": "nostrils",
    r"\bHIGHCHAIR\b": "high chair", r"\bCARSEAT\b": "car seat",
    r"\bTV\b": "television", r"\b&\b": "and", r"\+": " and ",
}
_ABBREV_RE = [(re.compile(k, re.I), v) for k, v in _ABBREV.items()]


def clean(narrative: str) -> str:
    t = narrative or ""
    # Age/sex prefix goes first: after it, a bare "MOM" can only mean mother.
    t = _AGE_SEX.sub(" ", t, count=1)
    t = _DX.sub(" ", t)
    for rx, rep in _ABBREV_RE:
        t = rx.sub(rep, t)
    t = re.sub(r"[%*#]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip().lower()
    return t or (narrative or "").lower()


if __name__ == "__main__":
    for s in [
        "9MOM PRESENTS AFTER FALLING FROM BED 1 HOUR PTA. PER MOM, BED WAS 3 FT. DX: FALL",
        "15MOF - HIGH CHAIR FELL AND CRUSHED PTS FINGER BETWEEN THE HIGHCHAIR AND TABLE.  DX: FINGER AVULSION",
        "11 MONTH OLD FEMALE, MOTHER STATES THAT SHE TOUCHED A HEATER CAUSING BURNS TO FINGERS.DX: BURN",
        "2YOF PRESENTS WITH FOREIGN BODY TO LEFT NARE. BEAD PLACEED IN NOSE. DX: FORIEGN BODY IN NOSE. %",
    ]:
        print(clean(s))
