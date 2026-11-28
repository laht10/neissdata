"""Baseline tried before embeddings: a supervised classifier on the existing product codes.

TF-IDF word n-grams -> linear classifier (SGD), trained on ER narratives (diagnosis tail and age/sex
prefix removed by textclean.clean) to predict product_1. No new labels needed.

Result: strong in-domain (~87% top-1, ~94% top-3 over ~180 products on held-out narratives), but
weak on how parents phrase questions, because it learns ER shorthand. It also only predicts codes
the data already has, not what happened. That gap is why the core uses pretrained embeddings.

    python assistant/baseline_classifier.py      (~1 minute)
"""
import sys
from pathlib import Path

import duckdb
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import SGDClassifier
from sklearn.model_selection import train_test_split

sys.path.insert(0, str(Path(__file__).resolve().parent))
from textclean import clean  # noqa: E402

DB = Path(__file__).resolve().parent.parent / "neiss_kids.duckdb"
PARENT_QUESTIONS = [
    "My son pinched his fingers in his folding high chair last night",
    "Are injuries from infant walkers going up?",
    "What are the most common problems with baby swings?",
    "How do babies get hurt in cradles?",
    "my daughter rolled off the changing table",
    "baby fell out of the bassinet",
    "toddler swallowed a button battery",
    "he climbed the dresser and it tipped over on him",
]


def main():
    con = duckdb.connect(str(DB), read_only=True)
    df = con.sql("SELECT narrative, product_1 AS p FROM cases").df()
    labels = dict(con.sql("SELECT code, label FROM codes WHERE variable='product'").fetchall())
    df["x"] = df["narrative"].map(clean)
    counts = df["p"].value_counts()
    df = df[df["p"].isin(counts[counts >= 100].index)]
    tr, te = train_test_split(df, test_size=0.1, random_state=0, stratify=df["p"])
    vec = TfidfVectorizer(ngram_range=(1, 2), min_df=3, sublinear_tf=True, max_features=200_000)
    Xtr, Xte = vec.fit_transform(tr["x"]), vec.transform(te["x"])
    m = SGDClassifier(loss="modified_huber", alpha=2e-6, max_iter=15, tol=None, random_state=0)
    m.fit(Xtr, tr["p"])
    P = m.predict_proba(Xte)
    top = np.argsort(-P, 1)[:, :3]
    y, cl = te["p"].to_numpy(), m.classes_
    print(f"{len(cl)} products, {len(df):,} narratives")
    print(f"held-out ER narratives: top-1 {np.mean(cl[top[:, 0]] == y):.3f}, "
          f"top-3 {np.mean([y[i] in cl[top[i]] for i in range(len(y))]):.3f}\n")
    print("parent-style questions (top prediction, confidence):")
    for q in PARENT_QUESTIONS:
        p = m.predict_proba(vec.transform([clean(q)]))[0]
        i = int(np.argmax(p))
        print(f"  {q[:55]:55s} -> {labels.get(cl[i], cl[i])[:35]:35s} {p[i]:.2f}")


if __name__ == "__main__":
    main()
