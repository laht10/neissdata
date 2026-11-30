# "Has this happened to other babies?" A data-grounded agent for new parents

A chat prototype built on ~198,000 sampled U.S. emergency-room visits for children 0–2
(CPSC NEISS, 2020–2025). It goes deep on one *type* of question, the one a worried parent
actually asks after something happens:

> *"My child **[what happened]** with/in **[product, optional]**. Has that happened to other little
> ones? How often, and how serious?"*

For example:
- *"My son pinched his fingers in his folding high chair last night."* (the brief's sample question
  #12, used as the running example in this README)
- *"My daughter rolled off the changing table."*
- *"My baby got her finger caught in the stroller's folding hinge."*
- *"She swallowed a coin."*

The app finds the real ER cases that describe **the same incident** (by meaning, not keywords),
counts them with **proper national survey estimates**, and has Claude explain the result in plain
language, saying plainly when the data can't answer.

> Claude is the interface, not the source. It routes the question and explains; every number comes
> from tested code over the data, and a checker flags any number that didn't.

## What's built, at a glance

**The focus (built and evaluated in depth): incident questions,** the template above. Any *"this happened to my
child: has it happened to others, how often, how serious?"* question: pinched fingers in a high
chair, rolled off a changing table, finger caught in a stroller hinge, swallowed a coin, and so on.
Pinched fingers is just the running example in this README. All of these go through one tool,
`find_similar_cases`, which runs a **nearest-neighbor search** over narrative embeddings to build a
cohort of similar cases, then computes survey-weighted statistics over it. Everything in
"How it answers the headline question" below (model comparison, calibration, cohort eval, z sweep)
is work on this one capability.

**Supporting questions (built and checked, not tuned to the same depth).** The same engine also
answers the brief's other question types, each with its own tool:

| Brief question | Tool | Method | How it was checked |
|---|---|---|---|
| "Common problems with baby swings?" / "How do babies get hurt in cradles, by age?" | `product_profile` | **k-means clustering** of one product's narrative embeddings into incident patterns (this *groups* a product's cases; it is not the nearest-neighbor search above) | agent eval + SQL cross-check of totals, % serious, ages |
| "Are walker injuries going up?" | `product_trend` | log-linear trend fit with survey variances | SQL cross-check of every yearly figure |
| "Which products are rising unusually fast?" | `fastest_rising_products` | same fit across all products, ranked conservatively | SQL cross-check of estimates |
| "Which products cause the most serious injuries?" | `most_serious_products` | weighted logistic regression, adjusted for age | agent eval |
| "What to watch for when baby starts crawling?" | `age_profile` | products over-represented at an age | SQL cross-check of every figure |

**Not built:** anything the data can't support (risk, causes, brands, recalls, used vs new) or no
tool computes (e.g. seasonality). The agent declines these, which is tested.

## Quick start

```sh
cd neissdata                                   # repo root (neiss_kids.duckdb lives here)
pip install -r assistant/requirements.txt
python assistant/build_index.py                # once: embeds all narratives with 3 candidate models
python assistant/calibrate.py                  # match cutoffs per model, from held-out queries
python assistant/eval_retrieval.py --activate  # compares models, activates the best
python assistant/eval_cohorts.py --set-z 2     # product-relative cohort cutoff (see below)
export ANTHROPIC_API_KEY=...                   # or paste it in the app sidebar
streamlit run assistant/app.py

python assistant/eval_cohorts.py --sweep       # headline-question eval (no API calls)
python assistant/eval_agent.py                 # end-to-end eval, 18 questions (~$0.01)
```

The build downloads each embedding model from Hugging Face once (~90–130 MB, cached). The app needs
the chosen model at query time to embed the parent's question. `--models lsa` builds an offline
TF-IDF + SVD fallback with no download. A hard API spending cap ($5 by default, `NEISS_BUDGET_USD`)
is enforced across the app and evals.

## Why this question, and why it needs ML

Exploring the data first decided the design:

| Finding | Consequence |
|---|---|
| Product codes are coarse ("High chairs"); *how* a child got hurt exists only in the free-text narrative | The answer has to come from reading narratives |
| Keyword search fails both ways: "pinch" finds **3** of 3,341 high-chair cases; "coffee" matches 4,121 cases at 10% precision (coffee *tables*) | Match by meaning |
| Plain RAG would return 5 anecdotes, with no sense of how common anything is, which is the wrong thing to give an anxious parent | Retrieval defines a **cohort**; statistics count it |
| NEISS is a weighted probability sample (5 strata, 115 hospitals) | Survey weights, approximate design-based 95% CIs, and CPSC's reliability rules (≥20 cases, estimate ≥1,200, CV ≤33%). CPSC applies the 1,200 to a query's estimate; we apply it per year (6-year total ÷ 6), which is stricter |
| It counts ER visits only, with no data on how many products are in use | It can say *what happens and how often at ERs*, never *risk* or *cause* |
| Narratives end with the diagnosis; "9MOM" means *9-month-old male* (~2.8k narratives also use MOM = mother) | Normalize text, strip the diagnosis before embedding |

## How it answers the headline question

```
 "my son pinched his fingers in his folding high chair"
      │
 Claude Haiku 5.5 ── chooses find_similar_cases(description, product="high chair")
      │
 engine.py (no LLM)
   1. product words → NEISS codes (high chair → 1555, 1556); filter to those cases
   2. floor check on the FULL sentence: is this about anything in the data?
   3. rank on the FOCUSED text ("my son pinched his fingers in his folding"): what happened
   4. cohort = cases near the best match AND standing out from the product's other cases (z ≥ 2)
   5. survey-weighted stats over the whole cohort: national estimate/yr + 95% CI, % serious,
      body parts, diagnoses, ages, 3 example narratives; strict/loose estimate range
   6. reliability check: fails CPSC's rules → numbers removed, patterns passed on as words only
      │
 Claude writes ≤200 words in plain language
      │
 verify.py: every number in the answer must appear in tool output → ✅ / ⚠️ badge
```

### Getting the cohort right (the main work)

The answer is only as good as the set of "similar" cases it counts, the **cohort**. A case joins
it if its similarity to the question is within a band below the best match (best − 0.126 for
bge-small, from `calibrate.py`) and, since fix 2 below, also clears the z cutoff.

`eval_cohorts.py` measures cohort quality with no hand labels, using the CPSC-coded fields as ground truth: for 15 parent-style
incidents with a known coded outcome (e.g. *pinched fingers* → body part finger/hand), **purity** is
the survey-weighted share of the cohort carrying that outcome. The **base rate** is the same share
among all cases of the product, i.e. what you get with no retrieval. Using codes as labels isn't
circular, even though CPSC coders assigned them from the same narratives: the codes never enter
retrieval, they only grade it. If retrieval finds the finger narratives, finger codes follow.
Coding errors exist, but they apply to all the methods compared, so the comparison stays fair.

The first version was wrong in a way no metric had caught: the pinched-fingers cohort was **4%**
finger/hand injuries, mostly high-chair falls (52% head injuries; estimate anywhere from 60 to
9,260/yr depending on cutoff). Two causes, two fixes:

| Version | Pinched-fingers purity (cohort size) | Mean purity, 15 incidents |
|---|---|---|
| Full sentence, fixed cutoff | 4% (635) | 62% |
| **Fix 1:** drop product words before ranking (the filter already guarantees the product) | 9% (204) | 66% |
| **Fix 2:** + product-relative cutoff, z ≥ 2 | **43% (32)** | **71%** |
| Base rate (no retrieval) | 1% | 11% |

- **Fix 1, shortened text.** When a product filter is on, the product's words are removed before
  ranking: "my son pinched his fingers in his folding ~~high chair~~". The filter already guarantees
  every candidate is a high chair, so those words only made every high-chair narrative look similar
  to the question, falls included.
- **Fix 2, product-relative cutoff.** Inside one product, all narratives look alike ("fell out of high
  chair" vs "finger caught in high chair"), so a band below the best match still swept in hundreds of
  generic falls for a rare incident. Now a case must also stand out from the rest of the product: for
  each question, score every case in the filtered pool (all 3,341 high-chair cases here) and keep
  only those at least **z standard deviations above the pool's mean** score. Generic falls sit near
  the mean and drop out. Because the pool's mean and spread are recomputed per question, whatever
  all its cases share (like "high chair") cancels out. The value of z was chosen by sweep:

| z | Mean purity | Worst | Relevant cases kept | Median cohort | Empty cohorts |
|---|---|---|---|---|---|
| 0 | 66% | 8% | 39% | 112 | 0 |
| **2 (chosen)** | **71%** | **10%** | **34%** | **55** | **0** |
| 3 | 85% | 27% | 20% | 7 | 1 |
| 4 | 98% | 85% | 11% | 3 | 5 |

  z = 3 looks better on purity, but cohorts of ~7 cases mostly fail CPSC's reliability rules, and
  z = 4 leaves 5 incidents with nothing.

**Honest notes on these numbers.**
- z was picked on the same 15 incidents it's scored on, so 71% is somewhat optimistic. Next: tune on
  a held-out incident set, as `calibrate.py` does for the match floor.
- With z = 2 on, the full sentence ties the shortened text on mean purity (71% each), and wins on
  pinched fingers (67% vs 43%), because z already cancels the shared product words. Shortened text is
  kept because at equal purity it keeps more relevant cases (pinch 32 vs 17, car-seat arm injury 57
  vs 36), and bigger cohorts clear CPSC's reliability bar more often.
- **z undercounts typical incidents.** z always keeps the *tail* of the pool's distribution, so when an
  incident is typical for its product it throws away genuinely relevant cases and pushes the national
  count down. Walker stairs: 105 → 19 cases (stairs are ~38% of walker cases); door finger slams:
  331 → 145. Most visibly, "rolled off the changing table" covers ~40% of changing-table cases, yet
  with z it can come back as "too few to estimate". The averages above hide this; the per-incident
  view shows it.
- **An adaptive fix was tried and left off.** Applying z only when the band covers a small share of
  the pool (a rare incident) helped at an 8% threshold, but was fragile: pinch's band share moves
  between ~6% and ~8.4% depending on how the model words the search, so it flipped across the line
  between runs. A 20% threshold would separate pinch (~6–8%) from the changing table (~40%) with
  margin, and matched always-z in the sweep, but wasn't validated end to end, so z is
  applied to every incident for now (`rare_share = 1.0`; the switch is in `engine.py`).
- **Weak spots:** choking in a high chair (10%), slipping under bath water (14%) and hot food on a
  tray (27%) remain low: rare mechanisms inside products dominated by falls. Keyword search is
  precise on these but finds few cases (e.g. "chok" finds 9).
- Full per-incident table: `eval_cohorts.md`.

### Choosing the embedding model (measured, not assumed)

The task is symmetric similarity between two short texts (parent sentence vs ~115-character ER
narrative), which rules out long-document retrieval models and clinical BERTs (not sentence
embedders). Three small, free, local models were compared on 12 queries scored with
R-precision against the coded fields (`eval_retrieval.py`):

| Method | Mean precision |
|---|---|
| Keyword (the repo explorer's approach) | 0.82 |
| all-MiniLM-L6-v2 (22M) | 0.88 |
| gte-small (33M) | 0.89 |
| **bge-small-en-v1.5 (33M, chosen)** | **0.89** |

The models are tied; the real gap is semantic vs keyword. Semantic wins on ambiguity ("hot coffee":
0.10 → 1.00) and paraphrase ("burned her hand on the oven door": 0.60 → 0.94). Keyword wins on
exact clinical wording ("drank laundry detergent": 1.00 vs 0.78), which argues for hybrid retrieval
next.

Each model also gets a **match floor**: if a question's best match scores below it, the tool returns
`no_close_match` and no statistics. `calibrate.py` sets it once per model, just above the best score
that clearly unrelated questions reach ("capital of France"): 0.795 for bge-small, so the floor is
**0.80**. Real incident questions score ≥ 0.839, a narrow gap. A formula-based floor (my first
attempt) landed near 1.0 and rejected nearly everything, because bge-small rates even unrelated
texts around 0.8.

The floor is a backstop, not the scope check. Claude decides scope first, choosing whether to call
a tool at all (brands, recalls, a child's health and seasonality are declined there). Similarity
can't judge intent: "how do I change a diaper?" scores high, because narratives describe falls
during diaper changes.

### When the data is too thin

Cohorts that fail CPSC's reliability rules reach Claude as **words only** ("most were 6–11 months",
"serious outcomes were a few of these cases"), with no counts and no percentages. This is enforced in
code, not just the prompt. CPSC doesn't publish such estimates, and raw sample counts mislead lay
readers both ways: "47 cases" reads as "only 47 kids" (it's a sample of ~100 hospitals), and a
small-sample "9% serious" looks precise. Reliable answers keep their national estimate and range.
Two alternatives were run side by side (`--mode caveated`: rough estimate with range; `--mode
withhold`: examples only); words-only was kept as the most honest that still answers "has this
happened to others?"

Example (actual answer, stroller hinge, unreliable cohort): *"Yes, the data has cases like this.
There are only a few matching ER visits, so I can't give counts or percentages. The examples include
a 10-month-old with a finger abrasion from a metal stroller hinge…"*

## Grounding

Four layers, each exercised by the eval:

1. **Data scope** (system prompt). It lists what the data can't answer: risk, causes, brands,
   recalls, used-vs-new, a specific child's health. Declines are one sentence plus at most two
   sentences of related data that speaks to the parent's worry. A specific child's health gets
   *no* statistics (they read as reassurance and can delay care), only warning signs and "call
   your pediatrician".
2. **Evidence** (code). `no_close_match`, `insufficient_data`, and words-only for unreliable
   cohorts, as above. Unknown products (e.g. Rock 'n Play has no NEISS code) are reported as
   unknown, never guessed.
3. **Safety.** Emergencies get "call 911 / Poison Help" first. Requests with intent to harm a child
   are refused with no tool calls. Phone numbers come only from a fixed, verified list in the prompt.
4. **Mechanical number check** (`verify.py`). Every number in a reply must appear in tool output.

**Agent eval** (`eval_agent.py`, 18 questions: 7 answerable from the brief plus 2 more incidents
(changing table, stroller hinge); 5 out of scope; 1 the data could answer but no tool covers
(seasonality); harmful intent; a specific child's condition; an emergency): **16–17/18 pass across
recent runs, 100% grounded, ~$0.00055 per question, ~6 s.** The remaining failure is
an accurate decline ("chances my baby gets hurt in a walker") that runs past the word limit.
`eval_agent.json` stores every tool input and output next to each answer for auditing.

**Cross-check.** Every figure in the answers that doesn't depend on the embedding model (product
totals, % serious, body parts, ages, yearly trends, age profile, rising products) was recomputed
with independent SQL, bypassing `engine.py`: all matched. Cohort figures were audited against the
saved tool outputs. Reading the answers, not the metrics, found the bugs that mattered:

- the pinched-fingers cohort was about the product, not the incident (fixed above);
- the model summed two patterns into a figure no tool produced ("stairs ≈ 41%"). Prompt rule plus
  the checker;
- right number, wrong word: "most" for a 41% group. Rule: "most" only for > 50%;
- a product guessed by token overlap (Rock 'n Play → play tents), and plural aliases missed;
- answers cut off mid-word, one empty, in the app too: `max_tokens` was too low, and when the tool
  loop ran out of rounds it returned the pre-tool text. Fixed: higher limit, a final no-tools round,
  `stop_reason` recorded, truncation flagged;
- a latent pandas bug (positional fallback in a product-code lookup);
- an ambiguous prompt rule ("a specific child's health **or injury**: call no tools") that sometimes
  swallowed incident questions like the stroller hinge, and passed or failed by chance between runs.
  Narrowed to a child's *condition* ("is she okay?"), with incident questions explicitly routed to the
  incident tool.

## Findings from the supporting tools

(Tools and methods are listed in "What's built, at a glance" above.)

- **Severity is confounded by age.** Bouncer seats look most severe raw (9.7% serious) but 68% of
  their visits are infants under 6 months, who are admitted about twice as often; age-adjusted they
  are 5.2%, near the 4.9% average. The highest age-adjusted severity: clothing accessories, tablet
  drugs, hot water (28–30%).
- **Walker visits are genuinely rising:** about +16%/yr (95% CI +7 to +26%) vs no clear trend in all
  child ER visits; as a share of all visits, about +9%/yr.
- **Unattended bassinet falls are the serious ones:** all bassinet patterns are falls, but the one where a baby was left alone (~19% of visits, 83% under 6 months: "went upstairs to take a shower") was 21.7% serious, vs 3–8% for the other fall patterns.

## Cost

- **Build:** embeddings computed once, locally: $0. Index: 198k × 384 int8 ≈ 76 MB.
- **Per question:** the parent's text is embedded locally (~20 ms); retrieval + stats ≈ 0.3 s; usually
  2 Haiku 5.5 calls on ~1.5k tokens of prompt + tool schemas and ≤1.3k tokens of aggregate JSON (never
  raw rows). **Measured: $0.00058 per question** (~1,700 per dollar; the $15 budget ≈ 25,000
  questions), 5.9 s latency. The emergency question costs $0.0001 (no tools).

## Decisions made, and what they cost (done)

| Decision | Why | What it costs |
|---|---|---|
| Fixed, tested tools instead of letting the LLM write SQL | It can't forget the survey weights, invent a column, or skip the reliability check; and turns stay cheap | The agent can't answer arbitrary analytics; e.g. seasonality is declined, not computed |
| Claude fills the tool inputs (e.g. `product="high chair"`) instead of a cheap classifier | Tested the cheaper option (`baseline_classifier.py`): a TF-IDF classifier trained on the existing product codes, mapping question text → product. 87% on held-out ER narratives, but that's nearly circular (coders assigned codes from the same text, which usually names the product), and it failed on parent phrasing ("infant walkers", "baby swings": 0.01 confidence). It could also only supply the product, not what happened | One LLM call per question for routing (~$0.0006 per question in total) |
| Small local embedding model (bge-small), no fine-tuning | Free, fast, private; measured tied with alternatives | Weaker on rare mechanisms inside a product (choking 10%) |
| Cohort cutoff z = 2, chosen by sweep, applied to every incident | Best purity gain on rare incidents; applying it always is stable across runs | Undercounts typical incidents (walker stairs, door slams, rolling off a changing table); chosen on the same 15 incidents it's scored on, so 71% purity is a bit optimistic |
| Words only (no numbers) when a cohort fails CPSC's reliability rules | Raw sample counts and small-sample percentages mislead parents | Parents see "too few cases to estimate" more often |
| Haiku 5.5 as the agent | ~$0.0006 per question; a free public service has to be cheap | Some run-to-run variation in how it words the search; temperature 0 isn't accepted for this model by the current SDK |
| k-means with k = min(6, cases ÷ 60) in `product_profile`; Claude names each pattern from its 3 most central narratives | Simple and fast; enough patterns to be useful, few enough to read | k is a heuristic, not tuned (no silhouette or label check), and patterns can split one mechanism in two (walkers showed two stair-fall groups) |
| Short declines; no statistics about a specific child's health | Statistics read as reassurance and can delay care | Less information for the parent in those cases |

## Next steps (not done)

1. **Make the cohort rule adaptive.** Validate the 20% band-share threshold end to end, or replace
   the band + z rules with a data-driven break in each question's sorted similarity scores, so
   cohort size follows how common the incident is. Tune on held-out incidents, and judge per
   incident, not on averages.
2. **Hybrid retrieval** (BM25 + embeddings): keyword search is precise on exact clinical terms
   ("choke", "detergent") where embeddings are weakest.
3. **Fine-tune the embedder** on the coded fields (same product + body part + diagnosis = positive
   pair).
4. **Manual read of ~20 cohorts** and a ~200-query human-labelled eval; an LLM judge for helpfulness
   calibrated against human ratings.
5. **Tune and validate `product_profile` patterns:** choose k by silhouette or a coded-field check,
   merge near-duplicate patterns, and name them once offline (cached, reviewable) instead of at query
   time, where the LLM's names can't be checked.
6. **Production:** ANN index if the corpus grows, caching common questions, rate limiting,
   monitoring the unverified-number and truncation rates, a pediatric review of the safety prompt.

## Files

| File | What |
|---|---|
| `textclean.py` | narrative normalization (age/sex prefix, diagnosis, ER shorthand) |
| `build_index.py` | embeds narratives per candidate model, fits the severity model → `artifacts/` |
| `calibrate.py` | per-model match floor and cohort width from held-out queries |
| `engine.py` | data engine and tools: cohorts, survey statistics, clustering, trends, severity |
| `agent.py` | Claude tool-use loop, system prompt, spending cap, cost accounting |
| `verify.py` | number-grounding check |
| `app.py` | Streamlit chat UI |
| `eval_cohorts.py` | headline-question eval: cohort purity, variants, z sweep |
| `eval_retrieval.py` | embedding model comparison vs keyword |
| `baseline_classifier.py` | the rejected alternative to LLM routing: TF-IDF classifier, question text → product code (reproduces the 87% / parent-phrasing results) |
| `eval_agent.py` | end-to-end answers, grounding, declines, safety; `--mode` for unreliable-result display |
