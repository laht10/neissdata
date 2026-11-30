"""Data engine behind the chat agent.

Every number the agent is allowed to say comes from here. The LLM never writes SQL
and never sees raw rows beyond a few example narratives.

Core idea - a *semantic cohort*:
    retrieval decides WHICH cases are like the parent's situation (by meaning,
    not keywords), then survey-weighted statistics over that whole cohort say HOW
    COMMON and HOW SERIOUS. That's the difference from plain RAG, which hands the
    LLM five anecdotes and no denominator.

Statistical rules (NEISS is a stratified probability sample of ~100 hospitals):
    - national estimates = sum of case weights
    - standard errors use the stratified cluster design (stratum / PSU columns)
    - an annual estimate is flagged unreliable if it rests on < 20 cases, is
      < 1,200 visits/yr, or has a coefficient of variation > 33% (CPSC's
      published reporting guidance)
"""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path

import duckdb
import joblib
import numpy as np
import pandas as pd

from textclean import clean

HERE = Path(__file__).resolve().parent
DB = HERE.parent / "neiss_kids.duckdb"
ART = HERE / "artifacts"
YEARS = 6  # 2020-2025
SERIOUS = (2, 4, 5, 8)  # transferred, admitted, held for observation, died

# How strict "similar" is comes from each index's meta.json, calibrated at build time against the
# similarity of random narrative pairs (see build_index.calibrate): cohort = cases within `delta`
# of the best match; if even the best match is below `floor`, there is no close match.

Z_MIN = 0.0  # product-relative cutoff (std devs above the pool mean); set from eval_cohorts.py --sweep
# z only applies to RARE incidents: when the band cohort is under this share of its pool. z always keeps a
# tail of the pool, so for a typical incident (stairs = ~38% of walker cases) it would throw away most of
# the genuinely relevant cases and bias the national count down. Set from eval_cohorts.py --sweep-rare.
RARE_SHARE = 1.0  # 1.0 = always apply z (previous behaviour)

AGE_BANDS = ["0-5 months", "6-11 months", "12-17 months", "18-23 months", "2 years"]

# Parent words -> NEISS product codes, for the baby products parents actually ask about.
PRODUCT_ALIASES = {
    "high chair": [1555, 1556], "highchair": [1555, 1556], "booster seat": [1556],
    "crib": [1552, 1529], "portable crib": [1529], "bassinet": [1537], "cradle": [1537],
    "car seat": [1519], "carseat": [1519], "changing table": [1502],
    "walker": [1508], "baby walker": [1508], "jumper": [1508], "exersaucer": [1508],
    "bouncer": [1558], "bouncy seat": [1558], "baby swing": [1553], "swing": [1553, 3246],
    "playground swing": [3246], "baby gate": [1506], "gate": [1506],
    "playpen": [1513], "play yard": [1513], "pack n play": [1513],
    "stroller": [1522, 1505], "baby carrier": [1548, 1549, 1562, 1561], "carrier": [1548, 1549, 1562],
    "bed": [4076], "sofa": [679], "couch": [679], "stairs": [1842], "steps": [1842],
    "table": [4057], "dresser": [604], "tv": [572], "television": [572],
    "button battery": [884], "battery": [884], "batteries": [884], 
    "coin": [1686], "coins": [1686], "trampoline": [1233], "slide": [1242], "bathtub": [611],
    "shopping cart": [1679], "grocery cart": [1679], "toy": [1395], "toys": [1395], "window": [1870, 1894], "door": [1893, 1892], "doors": [1893, 1892], "bath seat": [1557],
}


def _fmt(x, nd=0):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else round(float(x), nd)


class Engine:
    def __init__(self, index: str | None = None):
        import os
        index = index or os.environ.get("NEISS_INDEX") or (
            (ART / "ACTIVE").read_text().strip() if (ART / "ACTIVE").exists() else None)
        if not index:
            raise RuntimeError("No index built yet: run  python assistant/build_index.py")
        self.index = index
        con = duckdb.connect(str(DB), read_only=True)
        self.codes = {(v, int(c)): l for v, c, l in con.sql("SELECT variable, code, label FROM codes").fetchall()}
        cases = con.sql("""
            SELECT case_id, year(treatment_date) AS year, age_months, age_group, sex, body_part,
                   diagnosis, disposition, location, narrative, weight, stratum, psu
            FROM cases ORDER BY case_id""").df()
        prods = con.sql("SELECT case_id, list(product) AS products FROM case_products GROUP BY 1").df()
        con.close()
        cases = cases.merge(prods, on="case_id", how="left")
        cases["products"] = cases["products"].apply(lambda v: [int(x) for x in v] if v is not None else [])
        # 2-year-olds have no month resolution; treat them as 24-35 months.
        cases["age_lo"] = cases["age_months"].fillna(24).astype(int)
        cases["age_hi"] = cases["age_months"].fillna(35).astype(int)
        cases["serious"] = cases["disposition"].isin(SERIOUS)
        self.cases = cases.reset_index(drop=True)

        d = ART / index
        meta = json.load(open(d / "meta.json"))
        self.backend = meta["backend"]
        self.model_name = meta["model"]
        ids = np.load(d / "case_ids.npy")
        assert (ids == self.cases["case_id"].astype(str).to_numpy()).all(), "index out of sync with DB"
        self.V = np.load(d / "vectors.npy").astype(np.float32) / 127.0
        self.match = {"delta": meta["delta"], "floor": meta["floor"], "z_min": meta.get("z_min", Z_MIN),
                      "rare_share": meta.get("rare_share", RARE_SHARE)}
        self._embedder = None

        # survey design: every PSU in each stratum (needed for zero-count PSUs in variance)
        self.design = self.cases.groupby("stratum")["psu"].unique().to_dict()
        self.sev = joblib.load(ART / "severity.joblib")
        self.all_by_year = self.cases.groupby("year")["weight"].sum()

    # ---------- embedding ----------
    def embed(self, text: str) -> np.ndarray:
        t = clean(text)
        if self.backend == "st":
            if self._embedder is None:
                from sentence_transformers import SentenceTransformer
                self._embedder = SentenceTransformer(self.model_name)
            v = self._embedder.encode([t], normalize_embeddings=True)[0]
        else:
            if self._embedder is None:
                self._embedder = joblib.load(ART / self.index / "lsa.joblib")
            v = self._embedder["svd"].transform(self._embedder["vec"].transform([t]))[0]
        return (v / max(np.linalg.norm(v), 1e-9)).astype(np.float32)

    # ---------- survey statistics ----------
    def survey_total(self, sub: pd.DataFrame) -> tuple[float, float]:
        """Weighted total and its standard error under a stratified PSU design
        (with-replacement / Taylor approximation)."""
        total = sub["weight"].sum()
        y = sub.groupby(["stratum", "psu"])["weight"].sum()
        var = 0.0
        for h, psus in self.design.items():
            vals = np.array([y.get((h, p), 0.0) for p in psus])
            n = len(vals)
            if n > 1:
                var += n / (n - 1) * ((vals - vals.mean()) ** 2).sum()
        return total, float(np.sqrt(var))

    def reliability(self, sub: pd.DataFrame, years: int = YEARS) -> dict:
        total, se = self.survey_total(sub)
        annual = total / years
        cv = se / total if total else np.nan
        problems = []
        if len(sub) < 20:
            problems.append(f"only {len(sub)} sampled cases (need 20)")
        if annual < 1200:
            problems.append("under 1,200 visits per year")
        if cv > 0.33:
            problems.append(f"sampling error too large (CV {cv:.0%})")
        return {
            "sampled_cases": int(len(sub)),
            "national_estimate_per_year": int(round(annual, -1)),
            "estimate_95ci_per_year": [int(round(max(annual - 1.96 * se / years, 0), -1)),
                                       int(round(annual + 1.96 * se / years, -1))],
            "reliable": not problems,
            "reliability_issues": problems,
        }

    def _share(self, sub, col, var, k=5):
        w = sub.groupby(col)["weight"].sum().sort_values(ascending=False)
        w = w / w.sum() * 100
        out = []
        for code, pct in w.head(k).items():
            label = self.codes.get((var, int(code)), str(code))
            if var == "diagnosis" and int(code) == 62:
                label = "Internal injury (in this data, mostly closed head injuries)"
            out.append({"label": label, "pct": _fmt(pct)})
        return out

    def _product_share(self, sub, k=5):
        ex = sub[["products", "weight"]].explode("products").dropna().astype({"products": int})
        w = ex.groupby("products")["weight"].sum().sort_values(ascending=False)
        w = w / sub["weight"].sum() * 100
        return [{"label": self.codes.get(("product", int(c)), str(c)), "pct_of_cases": _fmt(p)}
                for c, p in w.head(k).items()]

    def _ages(self, sub):
        w = sub.groupby("age_group")["weight"].sum()
        w = w / w.sum() * 100
        return {b: _fmt(w.get(b, 0.0)) for b in AGE_BANDS}

    def _examples(self, sub, k=3):
        rows = sub.head(k)
        return [{"age": r.age_group if pd.isna(r.age_months) else f"{int(r.age_months)} months",
                 "outcome": self.codes.get(("disposition", int(r.disposition)), ""),
                 "narrative": r.narrative} for r in rows.itertuples()]

    def describe(self, sub: pd.DataFrame, show_products: bool = True, examples: pd.DataFrame | None = None) -> dict:
        w = sub["weight"]
        loc = sub[sub["location"] != 0]
        out = {
            **self.reliability(sub),
            "pct_serious": _fmt(100 * (w * sub["serious"]).sum() / w.sum(), 1),
            "serious_definition": "admitted, transferred, held for observation, or died",
            "top_body_parts": self._share(sub, "body_part", "body_part"),
            "top_diagnoses": self._share(sub, "diagnosis", "diagnosis"),
            "age_distribution_pct": self._ages(sub),
            "pct_at_home_where_location_recorded": _fmt(
                100 * loc.loc[loc["location"] == 1, "weight"].sum() / loc["weight"].sum()) if len(loc) else None,
        }
        if show_products:
            out["top_products_involved"] = self._product_share(sub)
        out["example_cases"] = self._examples(examples if examples is not None else sub)
        if out["reliable"]:
            return out
        mode = os.environ.get("NEISS_UNRELIABLE_MODE", "words")
        if mode == "caveated":
            return self._caveated(out)
        if mode == "withhold":
            return self._withheld(out)
        return self._in_words(out)

    @staticmethod
    def _why(out):
        why = []
        for issue in out["reliability_issues"]:
            why.append("too few sampled cases" if "sampled" in issue else
                       "estimate below the minimum CPSC reports" if "visits" in issue else "too much sampling error")
        return ", ".join(why)

    def _caveated(self, out: dict) -> dict:
        """Option: keep the numbers, label them as rough. (No sampled-case count: it reads as a national total.)"""
        res = {k: v for k, v in out.items() if k not in ("sampled_cases", "reliability_issues")}
        res["evidence"] = ("ROUGH ESTIMATE: below CPSC's reporting standard (" + self._why(out) + "). If you give "
                           "the national figure, give its range too and say plainly it is a rough estimate with "
                           "wide uncertainty. Present percentages as approximate.")
        return res

    def _withheld(self, out: dict) -> dict:
        """Option: most conservative - only that it has happened, plus examples."""
        return {"reliable": False,
                "evidence": "Cases like this do appear in the ER data, but too few to describe reliably ("
                            + self._why(out) + "). Say this has happened to other children, share one example in "
                            "plain words, and give no counts, percentages or descriptions of how common anything is.",
                "serious_definition": out["serious_definition"], "example_cases": out["example_cases"]}

    @staticmethod
    def _word(pct):
        if pct is None:
            return None
        return ("nearly all" if pct >= 90 else "most" if pct >= 60 else "about half" if pct >= 40
                else "some" if pct >= 20 else "a few" if pct >= 5 else "rare")

    def _in_words(self, out: dict) -> dict:
        """Unreliable estimate -> no numbers at all, enforced in code.

        CPSC doesn't publish estimates that fail its reliability rules. Raw sample counts mislead
        lay readers too: "47 cases" reads as "only 47 kids" (it's a sample from ~100 hospitals),
        and small-sample percentages look precise. So patterns are passed on as words."""
        w = self._word
        res = {
            "reliable": False,
            "evidence": "Cases like this do appear in the ER data, but too few to estimate how often they happen "
                        "nationally (" + self._why(out) + "). Describe the patterns below in words only; give no "
                        "counts or percentages.",
            "serious_outcomes": w(out["pct_serious"]) + " of these cases",
            "serious_definition": out["serious_definition"],
            "body_parts": [{"label": d["label"], "share": w(d["pct"])} for d in out["top_body_parts"][:3]],
            "diagnoses": [{"label": d["label"], "share": w(d["pct"])} for d in out["top_diagnoses"][:3]],
            "ages": {band: w(p) for band, p in out["age_distribution_pct"].items() if p and p >= 5},
            "at_home": w(out["pct_at_home_where_location_recorded"]),
        }
        if "top_products_involved" in out:
            res["products"] = [{"label": d["label"], "share": w(d["pct_of_cases"])}
                               for d in out["top_products_involved"][:3]]
        res["example_cases"] = out["example_cases"]
        return res


    # ---------- filters ----------
    def resolve_product(self, text: str | None) -> tuple[list[int], str | None]:
        """Parent words -> NEISS product codes via the alias table, or nothing.

        No fuzzy guessing: an earlier token-overlap fallback mapped "Rock 'n Play" to *play tents*
        because both contain "play". An unknown product returns [] so callers report it honestly
        (find_similar_cases then searches all cases by meaning instead)."""
        if not text:
            return [], None
        t = text.lower().strip()
        for alias in sorted(PRODUCT_ALIASES, key=len, reverse=True):
            if re.search(rf"\b{re.escape(alias)}(?:s|es)?\b", t):
                codes = PRODUCT_ALIASES[alias]
                return codes, "; ".join(self.codes[("product", c)] for c in codes)
        for (var, code), label in self.codes.items():  # exact official label, e.g. "Baby walkers or jumpers"
            if var == "product" and label.lower() == t:
                return [code], label
        return [], None

    def _unknown(self, product):
        return {"status": "unknown_product", "query": product,
                "note": "This product has no NEISS product code here. Say so; if the parent described an incident, "
                        "use find_similar_cases with a description (no product filter) instead."}

    def _mask(self, codes=None, min_age=None, max_age=None):
        m = np.ones(len(self.cases), bool)
        if codes:
            cs = set(codes)
            m &= self.cases["products"].apply(lambda ps: bool(cs & set(ps))).to_numpy()
        if min_age is not None:
            m &= (self.cases["age_hi"] >= min_age).to_numpy()
        if max_age is not None:
            m &= (self.cases["age_lo"] <= max_age).to_numpy()
        return m

    def _scope(self, codes, label, min_age, max_age):
        return {"product_filter": label, "age_filter_months": [min_age, max_age],
                "data": "U.S. emergency-room visits, children 0-2 years, 2020-2025 (NEISS sample)"}

    def _focus(self, description: str, product: str | None, codes: list) -> str:
        """With a product filter on, drop the product's words before embedding.

        The filter already guarantees every candidate is a high chair, so leaving "high chair" in the
        text lets it dominate similarity: "pinched his fingers in his folding high chair" matched mostly
        high-chair *falls* (52% head injuries). Without it, similarity ranks by what happened."""
        if not codes:
            return description
        t = description
        for alias, cs in PRODUCT_ALIASES.items():
            if set(cs) & set(codes):
                t = re.sub(rf"\b{re.escape(alias)}(?:s|es)?\b", " ", t, flags=re.I)
        if product:
            t = re.sub(re.escape(product), " ", t, flags=re.I)
        t = re.sub(r"\s+", " ", t).strip()
        return t if len(t.split()) >= 3 else description

    # ================= TOOLS =================
    def find_similar_cases(self, description: str, product: str | None = None,
                           min_age_months: int | None = None, max_age_months: int | None = None,
                           focus: bool = True, z_min: float | None = None,
                           rare_share: float | None = None) -> dict:
        codes, label = self.resolve_product(product)
        if product and not codes:
            label = f"'{product}' not recognized as a NEISS product; searched all cases by description"
        m = self._mask(codes, min_age_months, max_age_months)
        if not m.any():
            return {"status": "no_cases", "scope": self._scope(codes, label, min_age_months, max_age_months)}
        idx = np.flatnonzero(m)
        scope = self._scope(codes, label, min_age_months, max_age_months)
        # Two jobs, two texts:
        #  - is this about anything in the data? -> floor check on the FULL description (the floor was
        #    calibrated on full sentences; it guards against unrelated questions)
        #  - which cases are like it? -> rank on the FOCUSED text (product words removed when the product
        #    filter already guarantees the product), so similarity is about what happened.
        full_sims = self.V[idx] @ self.embed(description)
        if float(full_sims.max()) < self.match["floor"]:
            return {"status": "no_close_match", "best_similarity": round(float(full_sims.max()), 3), "scope": scope,
                    "note": "No ER narrative closely matches this description; do not report statistics."}
        focused = self._focus(description, product, codes) if focus else description
        sims = full_sims if focused == description else self.V[idx] @ self.embed(focused)
        order = np.argsort(-sims)
        top1 = float(sims[order[0]])

        # Product-relative condition: inside one product, narratives all resemble each other ("fell out of
        # high chair" vs "finger caught in high chair"), so a fixed band below the best match sweeps in
        # hundreds of generic cases for a rare incident. Also require a case to stand out from the pool's
        # own similarity distribution by z_min standard deviations.
        z_min = self.match.get("z_min", Z_MIN) if z_min is None else z_min
        rare_share = self.match.get("rare_share", RARE_SHARE) if rare_share is None else rare_share
        z = (sims - sims.mean()) / max(float(sims.std()), 1e-6)
        d = self.match["delta"]
        band_share = float((sims >= top1 - d).mean())
        use_z = z_min > 0 and band_share < rare_share  # rare incident within the pool -> sharpen with z

        def cohort(delta):
            ok = sims[order] >= top1 - delta
            if use_z:
                ok &= z[order] >= z_min
            return self.cases.iloc[idx[order[ok]]]

        sub = cohort(d)
        self._last_cohort = sub  # for eval_cohorts.py
        if len(sub) < 20:
            return {"status": "insufficient_data", "scope": scope, "example_cases": self._examples(sub),
                    "note": "Only a handful of matching cases: say this has happened, describe the examples in "
                            "words, give no counts or percentages."}
        strict, loose = cohort(d / 2), cohort(d * 1.5)
        desc = self.describe(sub, show_products=not codes)
        out = {"status": "ok", "scope": scope, "matched_on": focused,
               "cohort_rule": ("band + z (rare incident in this pool)" if use_z else "band only")
               + f"; band covers {band_share:.1%} of the pool",
               "what_was_counted": "ER visits whose narrative closely matches the description", **desc}
        if desc["reliable"]:
            out["estimate_range_by_match_strictness"] = [
                int(round(strict["weight"].sum() / YEARS, -1)), int(round(loose["weight"].sum() / YEARS, -1))]
        return out

    def product_profile(self, product: str, min_age_months: int | None = None,
                        max_age_months: int | None = None, n_patterns: int = 6) -> dict:
        """Overall stats for a product + incident patterns found by clustering its narratives."""
        from sklearn.cluster import KMeans
        codes, label = self.resolve_product(product)
        if not codes:
            return self._unknown(product)
        m = self._mask(codes, min_age_months, max_age_months)
        sub = self.cases[m]
        scope = self._scope(codes, label, min_age_months, max_age_months)
        if len(sub) < 20:
            return {"status": "insufficient_data", "scope": scope,
                    "note": "Too few cases to describe; give no counts or percentages."}
        out = {"status": "ok", "scope": scope, **self.describe(sub, show_products=False)}
        X = self.V[np.flatnonzero(m)]
        k = int(min(n_patterns, max(2, len(sub) // 60)))
        km = KMeans(k, n_init=4, random_state=0).fit(X)
        dist = km.transform(X)
        pats = []
        wtot = sub["weight"].sum()
        for c in range(k):
            sel = km.labels_ == c
            cs = sub[sel]
            central = cs.iloc[np.argsort(dist[sel, c])[:3]]
            pats.append({
                "pattern_id": c + 1,
                "pct_of_visits": _fmt(100 * cs["weight"].sum() / wtot),
                "sampled_cases": int(sel.sum()),
                "pct_serious": _fmt(100 * (cs["weight"] * cs["serious"]).sum() / cs["weight"].sum(), 1),
                "age_distribution_pct": self._ages(cs),
                "top_body_part": self._share(cs, "body_part", "body_part", 1)[0]["label"],
                "representative_narratives": [clean(t) for t in central["narrative"]],
            })
        out["incident_patterns"] = sorted(pats, key=lambda p: -p["pct_of_visits"])
        out["incident_patterns_note"] = ("Patterns are unsupervised clusters of narrative embeddings; name each "
                                         "from its representative narratives. Shares are survey-weighted.")
        return out

    def _trend(self, sub, relative=False):
        """Log-linear WLS fit of yearly estimates. relative=True fits the share of all child ER visits."""
        rows, logs = [], []
        for y in range(2020, 2026):
            s = sub[sub["year"] == y]
            if len(s) == 0:
                rows.append({"year": y, "sampled_cases": 0, "national_estimate": 0, "reliable": False})
                continue
            tot, se = self.survey_total(s)
            rel = self.reliability(s, years=1)
            rows.append({"year": y, "sampled_cases": int(len(s)), "national_estimate": int(round(tot, -1)),
                         "pct_of_all_child_er_visits": _fmt(100 * tot / self.all_by_year[y], 2),
                         "reliable": rel["reliable"]})
            val = tot / self.all_by_year[y] if relative else tot
            logs.append((y, np.log(val), (se / tot) ** 2 + 1e-4))
        if len(logs) < 4:
            return rows, None
        yrs, ly, v = map(np.array, zip(*logs))
        W = 1 / v
        xm = (W * yrs).sum() / W.sum()
        b = (W * (yrs - xm) * ly).sum() / (W * (yrs - xm) ** 2).sum()
        se_b = np.sqrt(1 / (W * (yrs - xm) ** 2).sum())
        pct, lo, hi = (np.exp(b) - 1) * 100, (np.exp(b - 1.96 * se_b) - 1) * 100, (np.exp(b + 1.96 * se_b) - 1) * 100
        verdict = "increasing" if lo > 0 else "decreasing" if hi < 0 else "no clear trend (could be noise)"
        return rows, {"avg_change_pct_per_year": _fmt(pct, 1), "change_95ci": [_fmt(lo, 1), _fmt(hi, 1)],
                      "verdict": verdict}

    def product_trend(self, product: str) -> dict:
        codes, label = self.resolve_product(product)
        if not codes:
            return self._unknown(product)
        sub = self.cases[self._mask(codes)]
        rows, fit = self._trend(sub)
        _, rel_fit = self._trend(sub, relative=True)
        _, all_fit = self._trend(self.cases)
        return {"status": "ok", "scope": self._scope(codes, label, None, None), "by_year": rows,
                "trend_fit": fit, "trend_in_share_of_all_child_er_visits": rel_fit,
                "all_child_er_visits_trend": all_fit,
                "notes": ["2020 visits were depressed by the COVID-19 pandemic.",
                          "Compare against the all-visits trend: overall child ER visits also grew.",
                          "Counts only; the data has no information on how many products are in use, so a "
                          "rise can reflect more products sold rather than a riskier product."]}

    def fastest_rising_products(self, limit: int = 8, min_cases: int = 300) -> dict:
        """Rank products by growth in their *share* of child ER visits (controls for overall growth).
        Ranked by the lower bound of the 95% CI so small noisy products can't win by chance."""
        if getattr(self, "_rising", None) is None:
            ex = self.cases[["case_id", "products"]].explode("products").dropna().astype({"products": int})
            counts = ex["products"].value_counts()
            res = []
            for code in counts[counts >= min_cases].index:
                sub = self.cases[self._mask([int(code)])]
                rows, fit = self._trend(sub)
                _, rel = self._trend(sub, relative=True)
                if not rel:
                    continue
                res.append({"product": self.codes.get(("product", int(code)), str(code)),
                            "sampled_cases": int(counts[code]),
                            "share_change_pct_per_year": rel["avg_change_pct_per_year"],
                            "share_change_95ci": rel["change_95ci"],
                            "count_change_pct_per_year": fit["avg_change_pct_per_year"],
                            "estimate_2020": rows[0]["national_estimate"],
                            "estimate_2025": rows[-1]["national_estimate"]})
            res.sort(key=lambda r: -(r["share_change_95ci"][0] if r["share_change_95ci"][0] is not None else -1e9))
            self._rising = res
        overall = self._trend(self.cases)[1]
        return {"status": "ok",
                "ranked_by": "lower bound of 95% CI of yearly change in share of all child ER visits (conservative)",
                "all_child_er_visits_change_pct_per_year": overall["avg_change_pct_per_year"],
                "products": self._rising[:limit],
                "notes": ["Only products with at least %d sampled cases are ranked." % min_cases,
                          "2020 was depressed by COVID-19.",
                          "Rising ER visits can reflect more of the product in use; the data has no usage numbers."]}

    def adjusted_severity(self, product: str) -> dict:
        codes, label = self.resolve_product(product)
        if not codes:
            return self._unknown(product)
        sub = self.cases[self._mask(codes)]
        w = sub["weight"]
        raw = (w * sub["serious"]).sum() / w.sum()
        S = self.sev
        mix = S["age_mix"]

        def std_rate(prod):
            X = S["enc"].transform(pd.DataFrame({"prod": [prod] * len(mix), "age_group": list(mix)}))
            p = S["model"].predict_proba(X)[:, 1]
            return float((p * np.array(list(mix.values()))).sum())

        prods = [str(c) for c in codes if c in S["products"]] or ["other"]
        adj = np.mean([std_rate(p) for p in prods])
        overall = (self.cases["weight"] * self.cases["serious"]).sum() / self.cases["weight"].sum()
        return {"status": "ok", "scope": self._scope(codes, label, None, None),
                "sampled_cases": int(len(sub)),
                "pct_serious_raw": _fmt(100 * raw, 1),
                "pct_serious_age_adjusted": _fmt(100 * adj, 1),
                "pct_serious_all_child_er_visits": _fmt(100 * overall, 1),
                "pct_of_visits_under_6_months": self._ages(sub)["0-5 months"],
                "method": "weighted logistic regression on product + age group, standardized to the age mix "
                          "of all child ER visits",
                "note": "Infants under 6 months are admitted about twice as often as older babies, which inflates "
                        "raw severity for infant products. The age-adjusted figure removes that effect. Severity "
                        "here is among ER visits only; it is not the chance an injury happens."}

    def most_serious_products(self, limit: int = 10, min_cases: int = 300) -> dict:
        """Rank products by age-adjusted share of serious ER visits (answers "which products cause the most
        serious injuries"). Raw rates mislead: infant products look severe because young infants are
        admitted more often."""
        S = self.sev
        mix = S["age_mix"]
        ex = self.cases[["case_id", "products", "weight", "serious"]].explode("products").dropna()
        ex = ex.astype({"products": int})
        g = ex.groupby("products")
        n = g.size()
        rows = []
        for code in n[n >= min_cases].index:
            if int(code) not in S["products"]:
                continue
            X = S["enc"].transform(pd.DataFrame({"prod": [str(code)] * len(mix), "age_group": list(mix)}))
            adj = float((S["model"].predict_proba(X)[:, 1] * np.array(list(mix.values()))).sum())
            gg = ex[ex["products"] == code]
            raw = (gg["weight"] * gg["serious"]).sum() / gg["weight"].sum()
            rows.append({"product": self.codes.get(("product", int(code)), str(code)), "sampled_cases": int(n[code]),
                         "pct_serious_age_adjusted": _fmt(100 * adj, 1), "pct_serious_raw": _fmt(100 * raw, 1)})
        rows.sort(key=lambda r: -r["pct_serious_age_adjusted"])
        overall = (self.cases["weight"] * self.cases["serious"]).sum() / self.cases["weight"].sum()
        return {"status": "ok", "ranked_by": "age-adjusted % of ER visits that were serious",
                "serious_definition": "admitted, transferred, held for observation, or died",
                "pct_serious_all_child_er_visits": _fmt(100 * overall, 1), "products": rows[:limit],
                "notes": ["Only products with at least %d sampled cases are ranked." % min_cases,
                          "Severity among ER visits, not the chance a product causes an injury.",
                          "Products can be present without causing the injury (e.g. the floor a child fell onto)."]}

    def age_profile(self, min_age_months: int, max_age_months: int, limit: int = 8) -> dict:
        m = self._mask(None, min_age_months, max_age_months)
        sub = self.cases[m]
        if len(sub) < 20:
            return {"status": "insufficient_data", "note": "Too few cases; give no counts or percentages."}
        rest = self.cases[~m]
        ex = sub[["products", "weight"]].explode("products").dropna().astype({"products": int})
        exr = rest[["products", "weight"]].explode("products").dropna().astype({"products": int})
        a = ex.groupby("products")["weight"].sum() / sub["weight"].sum()
        b = exr.groupby("products")["weight"].sum() / rest["weight"].sum()
        n = ex.groupby("products").size()
        rows = []
        for code in a.sort_values(ascending=False).index:
            if n[code] < 20:
                continue
            rows.append({"product": self.codes.get(("product", int(code)), f"product code {int(code)}"), "pct_of_visits": _fmt(100 * a.loc[code], 1),
                         "sampled_cases": int(n[code]),
                         "times_more_common_than_other_ages": _fmt(a.loc[code] / b.get(code, np.nan), 1)})
        top = rows[:limit]
        distinctive = sorted([r for r in rows if r["sampled_cases"] >= 50 and r["times_more_common_than_other_ages"]],
                             key=lambda r: -r["times_more_common_than_other_ages"])[:limit]
        return {"status": "ok", "scope": self._scope(None, None, min_age_months, max_age_months),
                **{k: v for k, v in self.describe(sub, show_products=False).items() if k != "example_cases"},
                "most_common_products": top, "most_age_distinctive_products": distinctive,
                "note": "Products can appear in a case without causing it (e.g. the floor a child fell onto)."}


@lru_cache(maxsize=2)
def get_engine(index: str | None = None) -> Engine:
    return Engine(index)
