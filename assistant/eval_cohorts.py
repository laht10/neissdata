"""Hero-question eval: when a parent describes an incident, is the cohort ABOUT that incident?

The headline question is "this happened to my child - has it happened to others, how often, how
serious?". Its answer is only as good as the cohort of "similar" cases it counts. This eval asks,
for incident descriptions with a known coded outcome, what share of the cohort carries that
outcome (purity), and compares it with the product's base rate.

    purity     survey-weighted share of the cohort with the expected code
               (e.g. "pinched fingers in high chair" -> body part finger/hand)
    base rate  the same share among ALL cases of that product: what you'd get with no retrieval
    lift       purity / base rate
    spread     loose / strict cohort estimate ratio: how much the count depends on the cutoff

Variants
    focused    product words removed before embedding when a product filter is on (current design)
    full text  the parent's sentence as-is (previous design)
    keyword    narrative contains the mechanism word, within the product (the repo explorer's approach)

    python assistant/eval_cohorts.py            # current settings, all variants
    python assistant/eval_cohorts.py --sweep    # also: product-relative cutoff z = 0, 2, 3, 4
    python assistant/eval_cohorts.py --set-z 3  # use z = 3 from now on (app included), then re-score
    python assistant/eval_cohorts.py --sweep-rare        # when to apply z: by band share of the pool
    python assistant/eval_cohorts.py --set-rare 0.08     # apply z only when the band is < 8% of the pool

Purity alone rewards tiny cohorts, so the sweep also reports how many relevant cases each cohort
still contains (recall of the expected code within the product). A good cutoff raises purity
without throwing the relevant cases away.
"""
import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import get_engine  # noqa: E402

FINGER_HAND = {92, 82}
ARM_LEG = {80, 33, 32, 34, 81, 36, 35, 37}
# description, product filter, keyword(s) a parent might type, label column, accepted codes
CASES = [
    ("my son pinched his fingers in his folding high chair", "high chair", "pinch", "body_part", FINGER_HAND),
    ("my baby got her finger caught in the stroller's folding hinge", "stroller", "hinge", "body_part", FINGER_HAND),
    ("she got her fingers slammed in the door", "door", "slam", "body_part", FINGER_HAND),
    ("her finger got caught in the baby gate", "baby gate", "finger", "body_part", FINGER_HAND),
    ("his arm got stuck between the crib slats", "crib", "slats", "body_part", ARM_LEG),
    ("he burned his hand on hot food on the high chair tray", "high chair", "hot", "diagnosis", {48, 51, 47}),
    ("she choked on food while sitting in her high chair", "high chair", "chok", "diagnosis", {42, 56, 65, 41}),
    ("he fell down the stairs in his walker", "walker", "stairs", "products", {1842}),
    ("the car seat fell off the kitchen counter with the baby in it", "car seat", "counter", "products", {1864}),
    ("I pulled her arm lifting her out of the car seat and now she won't use it", "car seat", "arm", "diagnosis", {55}),
    ("the bath water was too hot and burned him", "bathtub", "hot", "diagnosis", {48, 47}),
    ("she slipped under the water in the bathtub", "bathtub", "water", "diagnosis", {69, 65}),
    ("my toddler swallowed a button battery", None, "battery", "products", {884}),
    ("she swallowed a coin", None, "coin", "products", {1686}),
    ("he drank laundry detergent", None, "detergent", "diagnosis", {68, 41}),
]


def hit_mask(df, col, codes):
    if col == "products":
        return df["products"].apply(lambda ps: bool(codes & set(ps))).to_numpy()
    return df[col].isin(codes).to_numpy()


def wshare(df, mask):
    w = df["weight"].to_numpy()
    return float((w * mask).sum() / w.sum()) if len(df) else np.nan


def run_variant(e, desc, prod, col, codes, focus, z_min=None):
    e._last_cohort = None
    r = e.find_similar_cases(desc, product=prod, focus=focus, z_min=z_min)
    sub = e._last_cohort
    if sub is None or not len(sub):
        return {"status": r["status"], "n": 0, "purity": np.nan, "spread": np.nan}
    rng = r.get("estimate_range_by_match_strictness")
    return {"status": r["status"], "n": len(sub), "purity": wshare(sub, hit_mask(sub, col, codes)),
            "reliable": r.get("reliable"),
            "spread": (rng[1] / max(rng[0], 1)) if rng else np.nan}


def incident_metrics(e, desc, prod, col, codes, **kw):
    """purity, recall (share of the product's relevant weight captured), F1, cohort size."""
    pcodes, _ = e.resolve_product(prod)
    pool = e.cases[e._mask(pcodes)]
    rel_total = pool["weight"].to_numpy() @ hit_mask(pool, col, codes)
    e._last_cohort = None
    r = e.find_similar_cases(desc, product=prod, **kw)
    sub = e._last_cohort
    if sub is None or not len(sub):
        return {"purity": np.nan, "recall": 0.0, "f1": 0.0, "n": 0, "rule": r.get("status")}
    hm = hit_mask(sub, col, codes)
    p = wshare(sub, hm)
    rc = float(sub["weight"].to_numpy() @ hm / rel_total) if rel_total else np.nan
    f1 = 2 * p * rc / (p + rc) if p + rc else 0.0
    return {"purity": p, "recall": rc, "f1": f1, "n": len(sub), "rule": r.get("cohort_rule", r.get("status"))}


def sweep_rare(e, shares=(0.0, 0.03, 0.05, 0.08, 0.12, 0.2, 1.0)):
    """When should z apply? 0 = never (band only), 1.0 = always. Per-incident view so one incident's
    collapse can't hide in an average; F1 balances purity against keeping relevant cases."""
    watch = {"pinched his fingers": "pinch", "stairs in his walker": "walker stairs",
             "slammed in the door": "door", "choked": "choke"}
    rows = []
    for s in shares:
        ms = [incident_metrics(e, d, p, c, k, rare_share=s) for d, p, _, c, k in CASES]
        row = {"apply z if band <": "never" if s == 0 else ("always" if s >= 1 else f"{s:.0%}"),
               "mean_purity": round(100 * np.nanmean([m["purity"] for m in ms]), 1),
               "mean_recall": round(100 * np.mean([m["recall"] for m in ms]), 1),
               "mean_F1": round(100 * np.mean([m["f1"] for m in ms]), 1)}
        for (d, *_), m in zip(CASES, ms):
            for key, name in watch.items():
                if key in d:
                    row[f"{name} n/purity"] = f"{m['n']}/{'-' if np.isnan(m['purity']) else round(100 * m['purity'])}%"
        rows.append(row)
    df = pd.DataFrame(rows)
    print("\nWhen to apply z (z = %.1f), by band share of pool:\n" % e.match["z_min"] + df.to_string(index=False))
    return df


def sweep(e, zs=(0.0, 2.0, 3.0, 4.0)):
    C = e.cases
    out = []
    for z in zs:
        pur, n, rec = [], [], []
        for desc, prod, kw, col, codes in CASES:
            pcodes, _ = e.resolve_product(prod)
            pool = C[e._mask(pcodes)]
            rel_total = pool["weight"].to_numpy() @ hit_mask(pool, col, codes)
            e._last_cohort = None
            e.find_similar_cases(desc, product=prod, z_min=z)
            sub = e._last_cohort
            if sub is None or not len(sub):
                pur.append(np.nan); n.append(0); rec.append(0.0)
                continue
            hm = hit_mask(sub, col, codes)
            pur.append(wshare(sub, hm)); n.append(len(sub))
            rec.append(float(sub["weight"].to_numpy() @ hm / rel_total) if rel_total else np.nan)
        out.append({"z_min": z, "mean_purity": round(100 * np.nanmean(pur), 1),
                    "worst_purity": round(100 * np.nanmin(pur), 1),
                    "mean_recall_of_relevant": round(100 * np.nanmean(rec), 1),
                    "median_cohort_n": int(np.median(n)), "empty_cohorts": int(sum(x == 0 for x in n)),
                    "pinch_purity": round(100 * pur[0], 1) if not np.isnan(pur[0]) else None, "pinch_n": n[0]})
    df = pd.DataFrame(out)
    print("\nProduct-relative cutoff sweep (focused text):\n" + df.to_string(index=False))
    return df


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sweep", action="store_true")
    ap.add_argument("--set-z", type=float, help="save this product-relative cutoff to the active index's meta.json")
    ap.add_argument("--sweep-rare", action="store_true", help="sweep when z applies (band share of pool)")
    ap.add_argument("--set-rare", type=float, help="save: apply z only when the band is under this share of the pool")
    a = ap.parse_args()
    if a.set_rare is not None:
        import json
        from engine import ART
        name = (ART / "ACTIVE").read_text().strip()
        p = ART / name / "meta.json"
        meta = json.load(open(p))
        meta["rare_share"] = a.set_rare
        json.dump(meta, open(p, "w"), indent=2)
        print(f"{name}: rare_share = {a.set_rare}")
    if a.set_z is not None:
        import json
        from engine import ART
        name = (ART / "ACTIVE").read_text().strip()
        p = ART / name / "meta.json"
        meta = json.load(open(p))
        meta["z_min"] = a.set_z
        json.dump(meta, open(p, "w"), indent=2)
        print(f"{name}: z_min = {a.set_z}")
    e = get_engine()
    C = e.cases
    rows = []
    for desc, prod, kw, col, codes in CASES:
        pcodes, _ = e.resolve_product(prod)
        pool = C[e._mask(pcodes)]
        base = wshare(pool, hit_mask(pool, col, codes))
        kmask = pool["narrative"].str.upper().str.contains(kw.upper(), regex=False).to_numpy()
        kw_sub = pool[kmask]
        f = run_variant(e, desc, prod, col, codes, True)
        t = run_variant(e, desc, prod, col, codes, False)
        rows.append({"incident": desc[:55], "product": prod or "-", "base_rate": base,
                     "focused_purity": f["purity"], "focused_n": f["n"], "focused_spread": f["spread"],
                     "fulltext_purity": t["purity"], "fulltext_n": t["n"],
                     "keyword_purity": wshare(kw_sub, hit_mask(kw_sub, col, codes)) if len(kw_sub) else np.nan,
                     "keyword_n": int(kmask.sum())})
    df = pd.DataFrame(rows)
    pct = ["base_rate", "focused_purity", "fulltext_purity", "keyword_purity"]
    show = df.copy()
    for c in pct:
        show[c] = (100 * show[c]).round(0)
    show["focused_spread"] = show["focused_spread"].round(1)
    pd.set_option("display.width", 250)
    print(f"index: {e.model_name}\n")
    print(show.to_string(index=False))
    m = df[pct].mean()
    lift = (df["focused_purity"] / df["base_rate"]).median()
    summary = (f"\nmean purity: focused {100*m['focused_purity']:.0f}% | full text {100*m['fulltext_purity']:.0f}% | "
               f"keyword {100*m['keyword_purity']:.0f}% | base rate {100*m['base_rate']:.0f}% "
               f"(median lift, focused: {lift:.1f}x)")
    print(summary)
    out = Path(__file__).resolve().parent / "eval_cohorts.md"
    out.write_text("# Incident-cohort eval (headline question)\n\nIndex: `" + e.model_name + "`\n\n"
                   "Purity = survey-weighted share of the cohort carrying the expected coded outcome. "
                   "Base rate = the same share among all cases of the product (no retrieval).\n\n"
                   + show.to_markdown(index=False) + "\n" + summary + "\n")
    if a.sweep_rare:
        sr = sweep_rare(e)
        with open(out, "a") as fh:
            fh.write("\n## When to apply z\n\n" + sr.to_markdown(index=False) + "\n")
    if a.sweep:
        sw = sweep(e)
        with open(out, "a") as fh:
            fh.write("\n## Product-relative cutoff sweep\n\n" + sw.to_markdown(index=False) + "\n")
    print(f"wrote {out.name}")


if __name__ == "__main__":
    main()
