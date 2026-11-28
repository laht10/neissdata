"""Retrieval eval with no hand labels: the CPSC-coded fields are the ground truth.

For each parent-style query we know which coded value a correct match must have
(e.g. "fingers pinched in a high chair" -> body part = finger or hand). We compare:

    keyword   - what the repo's explorer does: narrative ILIKE '%<parent's word>%'
    semantic  - nearest narratives by embedding (this project)

Metrics
    precision@50     share of the top k results that carry the expected code, k = min(50, #relevant)
                     (R-precision: "pinched fingers in a high chair" has only 35 relevant cases)

    python assistant/eval_retrieval.py              -> compares every built index, writes eval_retrieval.md
    python assistant/eval_retrieval.py --activate   -> also makes the best index the one the app uses
"""
import argparse
import gc
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import ART, Engine  # noqa: E402

# query, parent's keyword (what they'd type), optional product filter, label column, accepted codes
CASES = [
    ("my son pinched his fingers in his folding high chair", "pinch", "high chair", "body_part", {92, 82}),
    ("hot coffee spilled on my baby", "coffee", None, "diagnosis", {48, 47, 51}),
    ("my toddler swallowed a button battery from the remote", "button battery", None, "products", {884}),
    ("baby fell down the stairs in her walker", "walker stairs", None, "products", {1508}),
    ("she swallowed a coin", "swallowed a coin", None, "products", {1686}),
    ("the dresser tipped over on top of him", "dresser tipped", None, "products", {604}),
    ("my daughter rolled off the changing table", "rolled off changing table", None, "products", {1502}),
    ("he got his finger slammed in the door", "slammed", None, "body_part", {92, 82}),
    ("I lifted him by the arm and now he won't use it", "lifted by the arm", None, "diagnosis", {55}),
    ("she drank some laundry detergent", "drank detergent", None, "diagnosis", {68, 41}),
    ("baby burned her hand on the oven door", "oven", None, "diagnosis", {51, 47, 48}),
    ("he got a bead stuck up his nose", "bead nose", None, "diagnosis", {56}),
]


def hit(row, col, codes):
    if col == "products":
        return bool(codes & set(row["products"]))
    return row[col] in codes


def evaluate(e, k=50):
    C = e.cases
    out = []
    for q, kw, prod, col, codes in CASES:
        pcodes, _ = e.resolve_product(prod)
        m = e._mask(pcodes)
        idx = np.flatnonzero(m)
        # keyword baseline: every word the parent typed must appear (explorer-style ILIKE)
        words = kw.upper().split()
        kmask = C["narrative"].iloc[idx].str.upper().apply(lambda t: all(w in t for w in words)).to_numpy()
        kw_rows = C.iloc[idx[kmask]]
        pool = C.iloc[idx]
        relevant = np.array([hit(r, col, codes) for _, r in pool.iterrows()])
        n_rel = int(relevant.sum())
        kk = max(1, min(k, n_rel))  # R-precision: can't demand 50 hits when only 35 exist
        kw_hits = relevant[kmask]
        kw_prec = kw_hits[:kk].mean() if len(kw_hits) else np.nan
        # semantic
        sims = e.V[idx] @ e.embed(q)
        order = np.argsort(-sims)
        sem_prec = relevant[order[:kk]].mean()
        res = e.find_similar_cases(q, product=prod)
        out.append({"query": q, "label": f"{col} in {sorted(codes)}", "relevant_cases": n_rel,
                    "keyword_matches": int(len(kw_rows)),
                    "keyword_precision@50": None if np.isnan(kw_prec) else round(kw_prec, 2),
                    "semantic_precision@50": round(sem_prec, 2),
                    "cohort_cases": res.get("sampled_cases"),
                    "cohort_status": res["status"]})
    return pd.DataFrame(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--activate", action="store_true", help="set the best index as ACTIVE for the app")
    a = ap.parse_args()
    names = sorted(p.name for p in ART.iterdir() if (p / "meta.json").exists()) if ART.exists() else []
    if not names:
        sys.exit("No index built yet. Run:  python assistant/build_index.py")
    pd.set_option("display.width", 220)
    per_q, summary, keyword = {}, [], None
    for name in names:
        e = Engine(name)
        df = evaluate(e)
        keyword = df[["query", "relevant_cases", "keyword_matches", "keyword_precision@50"]]
        per_q[name] = df.set_index("query")["semantic_precision@50"]
        summary.append({"index": name, "model": e.model_name,
                        "mean_precision@50": round(df["semantic_precision@50"].mean(), 3),
                        "worst_query": round(df["semantic_precision@50"].min(), 2),
                        "queries_with_cohort": int((df["cohort_status"] == "ok").sum())})
        print(f"[{name}] mean precision@50 = {summary[-1]['mean_precision@50']}")
        del e
        gc.collect()
    table = keyword.set_index("query").join(pd.DataFrame(per_q))
    S = pd.DataFrame(summary).sort_values("mean_precision@50", ascending=False)
    kw_mean = keyword["keyword_precision@50"].mean()
    print("\n", table.to_string(), "\n\n", S.to_string(index=False))
    print(f"\nkeyword baseline mean precision@50: {kw_mean:.3f} "
          f"(computed only where keyword found anything; {int((keyword['keyword_matches'] == 0).sum())} queries found nothing)")
    best = S.iloc[0]["index"]
    if a.activate:
        (ART / "ACTIVE").write_text(best)
        print(f"ACTIVE index -> {best}")
    (Path(__file__).resolve().parent / "eval_retrieval.md").write_text(
        "# Retrieval eval\n\nGround truth = CPSC-coded fields (no hand labels). precision@50 = share of the top 50 "
        "results carrying the expected code.\n\n## Summary\n\n" + S.to_markdown(index=False) +
        f"\n\nKeyword baseline (narrative contains the parent's words, like the repo's explorer): mean "
        f"precision@50 {kw_mean:.3f}.\n\n## Per query\n\n" + table.reset_index().to_markdown(index=False) + "\n")


if __name__ == "__main__":
    main()
