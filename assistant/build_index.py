"""Build-time step: embed every narrative once (per candidate model) and fit the severity model.

    python assistant/build_index.py                     # all three candidate models (one download each)
    python assistant/build_index.py --models bge-small  # just one
    python assistant/build_index.py --models lsa        # offline fallback: TF-IDF + SVD, no download

Outputs (assistant/artifacts/):
    <index>/vectors.npy   int8 L2-normalized embeddings (198k x d), ~76 MB at d=384
    <index>/case_ids.npy  case_id order matching the vectors
    <index>/meta.json     model name, dimension, and the calibrated match cutoffs
    lsa/lsa.joblib        (lsa only) fitted vectorizer + SVD, to embed queries
    severity.joblib       age-adjusted severity model (shared by all indexes)
    ACTIVE                name of the index the app uses (eval_retrieval.py --activate sets it)
"""
import argparse, json, time
from pathlib import Path

import duckdb
import joblib
import numpy as np

from textclean import clean

HERE = Path(__file__).resolve().parent
DB = HERE.parent / "neiss_kids.duckdb"
ART = HERE / "artifacts"
CANDIDATES = {  # small, local, no API cost; chosen for short-text similarity
    "minilm": "sentence-transformers/all-MiniLM-L6-v2",
    "bge-small": "BAAI/bge-small-en-v1.5",
    "gte-small": "thenlper/gte-small",
}


def quantize(v: np.ndarray) -> np.ndarray:
    v = v / np.linalg.norm(v, axis=1, keepdims=True).clip(1e-9)
    return np.round(v * 127).astype(np.int8)


def embed_st(texts, model_name):
    from sentence_transformers import SentenceTransformer
    import torch
    dev = "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")
    print(f"embedding {len(texts):,} narratives with {model_name} on {dev}")
    m = SentenceTransformer(model_name, device=dev)
    return m.encode(texts, batch_size=256, show_progress_bar=True, normalize_embeddings=True)


def embed_lsa(texts, out, dim=256):
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.decomposition import TruncatedSVD
    vec = TfidfVectorizer(ngram_range=(1, 2), min_df=3, sublinear_tf=True, stop_words="english")
    X = vec.fit_transform(texts)
    svd = TruncatedSVD(dim, random_state=0)
    Z = svd.fit_transform(X)
    joblib.dump({"vec": vec, "svd": svd}, out / "lsa.joblib")
    return Z


def fit_severity(con):
    """Weighted logistic regression: P(serious | product, age band).

    'Serious' = admitted, transferred, held for observation, or died. Used only to
    age-standardize product severity (young infants are admitted far more often,
    which makes infant products look more dangerous than they are).
    """
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import OneHotEncoder
    df = con.sql("""
        SELECT c.age_group, cp.product, c.weight,
               (c.disposition IN (2,4,5,8))::INT AS serious
        FROM cases c JOIN case_products cp USING(case_id)
        WHERE c.disposition <> 9""").df()
    top = df.groupby("product").size()
    keep = set(top[top >= 100].index)
    df["prod"] = np.where(df["product"].isin(keep), df["product"].astype(str), "other")
    enc = OneHotEncoder(handle_unknown="ignore")
    X = enc.fit_transform(df[["prod", "age_group"]])
    m = LogisticRegression(max_iter=2000, C=1.0)
    m.fit(X, df["serious"], sample_weight=df["weight"])
    # Reference age mix for standardization: all child ER visits in the data.
    age_mix = df.groupby("age_group")["weight"].sum()
    joblib.dump({"enc": enc, "model": m, "products": sorted(keep),
                 "age_mix": (age_mix / age_mix.sum()).to_dict()}, ART / "severity.joblib")
    print(f"severity model fit on {len(df):,} case-product rows, {len(keep)} products")


def calibrate(Q: np.ndarray, n_pairs: int = 20000, seed: int = 0) -> dict:
    """Similarity of RANDOM narrative pairs = this model's "unrelated" baseline.

    Models put similarities on very different scales (bge-small: unrelated texts ~0.5;
    MiniLM: ~0.1), so fixed cutoffs would make the comparison unfair. Cutoffs are set in
    units of the random-pair spread, so every model is equally strict:
        floor  = mean + 4*std   best match must be clearly above chance, else "no close match"
        delta  = 1.5*std        cohort = cases within delta of the best match
    """
    rng = np.random.default_rng(seed)
    V = Q.astype(np.float32) / 127.0
    i, j = rng.integers(0, len(V), n_pairs), rng.integers(0, len(V), n_pairs)
    s = (V[i] * V[j]).sum(1)
    mu, sd = float(s.mean()), float(s.std())
    return {"random_pair_mean": round(mu, 4), "random_pair_std": round(sd, 4),
            "floor": round(mu + 4 * sd, 4), "delta": round(1.5 * sd, 4)}


def build_one(name, texts, case_ids):
    out = ART / name
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    if name == "lsa":
        Z, model = embed_lsa(texts, out), "tfidf-svd-256"
    else:
        model = CANDIDATES[name]
        Z = embed_st(texts, model)
    secs = time.time() - t0
    Q = quantize(np.asarray(Z, dtype=np.float32))
    np.save(out / "vectors.npy", Q)
    np.save(out / "case_ids.npy", case_ids)
    meta = {"index": name, "backend": "lsa" if name == "lsa" else "st", "model": model,
            "dim": int(Z.shape[1]), "n": len(texts), "embed_seconds": round(secs), **calibrate(Q)}
    json.dump(meta, open(out / "meta.json", "w"), indent=2)
    print(f"[{name}] {model}: {secs:.0f}s, dim={Z.shape[1]}, cutoffs floor={meta['floor']} delta={meta['delta']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=list(CANDIDATES),
                    choices=list(CANDIDATES) + ["lsa"])
    a = ap.parse_args()
    ART.mkdir(exist_ok=True)
    con = duckdb.connect(str(DB), read_only=True)
    df = con.sql("SELECT case_id, narrative FROM cases ORDER BY case_id").df()
    t0 = time.time()
    texts = [clean(t) for t in df["narrative"]]
    print(f"cleaned {len(texts):,} narratives in {time.time()-t0:.1f}s")
    ids = df["case_id"].to_numpy().astype(str)
    for name in a.models:
        build_one(name, texts, ids)
    if not (ART / "ACTIVE").exists():
        (ART / "ACTIVE").write_text(a.models[0])
    fit_severity(con)
    print("done ->", ART, "| active index:", (ART / "ACTIVE").read_text().strip())


if __name__ == "__main__":
    main()
