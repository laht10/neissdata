# Retrieval eval

Ground truth = CPSC-coded fields (no hand labels). precision@50 = share of the top 50 results carrying the expected code.

## Summary

| index     | model                                  |   mean_precision@50 |   worst_query |   queries_with_cohort |
|:----------|:---------------------------------------|--------------------:|--------------:|----------------------:|
| bge-small | BAAI/bge-small-en-v1.5                 |               0.894 |          0.31 |                    12 |
| gte-small | thenlper/gte-small                     |               0.891 |          0.43 |                    12 |
| minilm    | sentence-transformers/all-MiniLM-L6-v2 |               0.884 |          0.29 |                    12 |

Keyword baseline (narrative contains the parent's words, like the repo's explorer): mean precision@50 0.818.

## Per query

| query                                                 |   relevant_cases |   keyword_matches |   keyword_precision@50 |   bge-small |   gte-small |   minilm |
|:------------------------------------------------------|-----------------:|------------------:|-----------------------:|------------:|------------:|---------:|
| my son pinched his fingers in his folding high chair  |               35 |                 3 |                   0.33 |        0.31 |        0.43 |     0.29 |
| hot coffee spilled on my baby                         |             6459 |              4121 |                   0.1  |        1    |        1    |     1    |
| my toddler swallowed a button battery from the remote |             1547 |               792 |                   1    |        1    |        0.98 |     1    |
| baby fell down the stairs in her walker               |              977 |               236 |                   1    |        0.96 |        0.96 |     0.8  |
| she swallowed a coin                                  |             2241 |               933 |                   0.98 |        0.98 |        1    |     1    |
| the dresser tipped over on top of him                 |             2167 |                19 |                   1    |        0.98 |        0.98 |     0.98 |
| my daughter rolled off the changing table             |             1180 |               204 |                   0.98 |        1    |        1    |     1    |
| he got his finger slammed in the door                 |            11825 |               934 |                   0.92 |        1    |        1    |     1    |
| I lifted him by the arm and now he won't use it       |             4249 |                83 |                   0.92 |        0.78 |        0.74 |     0.86 |
| she drank some laundry detergent                      |            20010 |                11 |                   1    |        0.78 |        0.66 |     0.72 |
| baby burned her hand on the oven door                 |             6459 |               369 |                   0.6  |        0.94 |        0.94 |     0.96 |
| he got a bead stuck up his nose                       |             5380 |              1325 |                   0.98 |        1    |        1    |     1    |
