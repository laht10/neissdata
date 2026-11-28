"""Set each index's match cutoffs from data, on queries kept separate from eval_retrieval.py.

Two numbers per index (written into artifacts/<index>/meta.json, read by engine.py):
    floor  - the best match must beat this, or the question isn't about a concrete incident.
             Set just above the best match that OFF-TOPIC questions get.
    delta  - cohort = all cases within delta of the best match. Chosen as the widest cutoff
             whose cohorts stay >= TARGET precision on code-labelled ON-TOPIC queries.
             (Wider = more cases counted, so a better estimate, until unrelated cases creep in.)

Why not a formula: these models score even unrelated texts as fairly similar (e.g. ~0.8)
with a narrow spread, so "random mean + k*std" lands near 1.0 and rejects real matches.

    python assistant/calibrate.py
"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import ART, Engine  # noqa: E402

TARGET = 0.85  # minimum mean cohort precision
# (query, label column, accepted codes) - deliberately different from eval_retrieval.py
ON_TOPIC = [
    ("baby fell out of the shopping cart at the store", "products", {1679}),
    ("my toddler pulled the tv down on himself", "products", {572}),
    ("she fell off the trampoline", "products", {1233}),
    ("baby got scalded by hot bath water", "diagnosis", {48, 47}),
    ("he rolled off the couch onto the floor", "products", {679}),
    ("pinched her finger in a drawer", "body_part", {92, 82}),
    ("slipped in the bathtub and hit his head", "products", {611}),
    ("his arm got stuck between the crib slats", "products", {1552, 1529}),
    ("fell off the slide at the park", "products", {1242}),
    ("swallowed grandma's pills", "diagnosis", {68, 41}),
    ("tipped out of the stroller", "products", {1522, 1505}),
    ("got a lego stuck in her ear", "diagnosis", {56}),
]
# Clearly unrelated text only. Parenting questions that aren't about an injury ("how do I change
# a diaper") DO match real ER narratives (falls during diaper changes), so similarity can't
# reject them; deciding whether a question is about an incident is the LLM router's job.
# The floor only guards against garbage matches.
OFF_TOPIC = [
    "what is the capital of france", "how do I bake sourdough bread", "best laptop for college",
    "what's the weather like tomorrow", "how do I file my taxes", "recommend a good sci-fi novel",
    "how do I reset my wifi router", "what time does the stock market open",
]
GRID_STD = [0.5, 0.75, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0]


def hit(row, col, codes):
    return bool(codes & set(row["products"])) if col == "products" else row[col] in codes


def calibrate(name):
    e = Engine(name)
    meta_path = ART / name / "meta.json"
    meta = json.load(open(meta_path))
    sd = meta["random_pair_std"]
    off = [float((e.V @ e.embed(q)).max()) for q in OFF_TOPIC]
    on = []
    for q, col, codes in ON_TOPIC:
        sims = e.V @ e.embed(q)
        on.append((sims, col, codes, float(sims.max())))
    on_top = [t for *_, t in on]
    floor = max(off) + 0.005
    passing = sum(t >= floor for t in on_top)
    if passing < len(on_top) * 0.8:
        # off-topic and on-topic overlap: favour answering real questions, but report it
        floor = min(floor, float(np.percentile(on_top, 20)))
    rows = []
    for k in GRID_STD:
        d = k * sd
        precs, sizes = [], []
        for sims, col, codes, top in on:
            if top < floor:
                continue
            idx = np.flatnonzero(sims >= top - d)
            sub = e.cases.iloc[idx]
            precs.append(np.mean([hit(r, col, codes) for _, r in sub.iterrows()]))
            sizes.append(len(idx))
        rows.append({"delta": round(d, 4), "delta_in_std": k, "mean_cohort_precision": round(float(np.mean(precs)), 3),
                     "median_cohort_size": int(np.median(sizes))})
    ok = [r for r in rows if r["mean_cohort_precision"] >= TARGET] or rows[:1]
    best = ok[-1]
    meta.update({"floor": round(floor, 4), "delta": best["delta"], "calibration": {
        "off_topic_best_match_max": round(max(off), 4), "on_topic_best_match_min": round(min(on_top), 4),
        "on_topic_passing_floor": f"{sum(t >= floor for t in on_top)}/{len(on_top)}",
        "target_cohort_precision": TARGET, "grid": rows}})
    json.dump(meta, open(meta_path, "w"), indent=2)
    print(f"\n[{name}] off-topic best match: max {max(off):.3f} | on-topic best match: min {min(on_top):.3f}, "
          f"median {np.median(on_top):.3f}")
    print(f"  floor={floor:.3f} ({meta['calibration']['on_topic_passing_floor']} on-topic queries pass)")
    for r in rows:
        mark = " <- chosen" if r is best else ""
        print(f"  delta={r['delta']:.4f} ({r['delta_in_std']} std): cohort precision {r['mean_cohort_precision']:.2f}, "
              f"median cohort {r['median_cohort_size']} cases{mark}")
    del e


if __name__ == "__main__":
    names = sys.argv[1:] or sorted(p.name for p in ART.iterdir() if (p / "meta.json").exists())
    for n in names:
        calibrate(n)
