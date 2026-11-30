# Incident-cohort eval (headline question)

Index: `BAAI/bge-small-en-v1.5`

Purity = survey-weighted share of the cohort carrying the expected coded outcome. Base rate = the same share among all cases of the product (no retrieval).

| incident                                                | product    |   base_rate |   focused_purity |   focused_n |   focused_spread |   fulltext_purity |   fulltext_n |   keyword_purity |   keyword_n |
|:--------------------------------------------------------|:-----------|------------:|-----------------:|------------:|-----------------:|------------------:|-------------:|-----------------:|------------:|
| my son pinched his fingers in his folding high chair    | high chair |           1 |               43 |          32 |            nan   |                67 |           17 |               80 |           3 |
| my baby got her finger caught in the stroller's folding | stroller   |           2 |               57 |          17 |            nan   |                45 |           16 |               94 |           3 |
| she got her fingers slammed in the door                 | door       |          61 |              100 |         145 |            nan   |               100 |          146 |               96 |         842 |
| her finger got caught in the baby gate                  | baby gate  |           4 |               88 |          16 |            nan   |                90 |           11 |              100 |          24 |
| his arm got stuck between the crib slats                | crib       |          17 |               90 |          48 |            nan   |                81 |           40 |               81 |          25 |
| he burned his hand on hot food on the high chair tray   | high chair |           1 |               27 |          68 |            nan   |                31 |           48 |              100 |          17 |
| she choked on food while sitting in her high chair      | high chair |           0 |               10 |         121 |            nan   |                 6 |           79 |               91 |           9 |
| he fell down the stairs in his walker                   | walker     |          38 |              100 |          19 |            nan   |               100 |           21 |              100 |         237 |
| the car seat fell off the kitchen counter with the baby | car seat   |           6 |               69 |          48 |            nan   |                86 |           41 |               84 |          83 |
| I pulled her arm lifting her out of the car seat and no | car seat   |           6 |               90 |          57 |            nan   |                84 |           36 |               51 |         140 |
| the bath water was too hot and burned him               | bathtub    |           3 |              100 |          37 |            nan   |               100 |           37 |               85 |         170 |
| she slipped under the water in the bathtub              | bathtub    |           7 |               14 |          55 |            nan   |                 4 |           69 |               49 |         479 |
| my toddler swallowed a button battery                   | -          |           1 |               94 |         628 |              6.9 |                94 |          628 |               96 |        1416 |
| she swallowed a coin                                    | -          |           1 |               98 |         974 |              6   |                98 |          974 |               98 |        1250 |
| he drank laundry detergent                              | -          |          10 |               86 |         206 |            nan   |                86 |          206 |               37 |         884 |

mean purity: focused 71% | full text 71% | keyword 83% | base rate 11% (median lift, focused: 20.5x)

## When to apply z

| apply z if band <   |   mean_purity |   mean_recall |   mean_F1 | pinch n/purity   | door n/purity   | choke n/purity   | walker stairs n/purity   |
|:--------------------|--------------:|--------------:|----------:|:-----------------|:----------------|:-----------------|:-------------------------|
| never               |          66.2 |          38.6 |      33.5 | 204/9%           | 331/100%        | 148/8%           | 105/97%                  |
| 3%                  |          66.2 |          38.6 |      33.5 | 204/9%           | 331/100%        | 148/8%           | 105/97%                  |
| 5%                  |          67   |          37.4 |      33.1 | 204/9%           | 331/100%        | 121/10%          | 105/97%                  |
| 8%                  |          70.8 |          35.4 |      34.5 | 32/43%           | 145/100%        | 121/10%          | 105/97%                  |
| 12%                 |          71   |          34.4 |      32.8 | 32/43%           | 145/100%        | 121/10%          | 19/100%                  |
| 20%                 |          71   |          34.4 |      32.8 | 32/43%           | 145/100%        | 121/10%          | 19/100%                  |
| always              |          71   |          34.4 |      32.8 | 32/43%           | 145/100%        | 121/10%          | 19/100%                  |

## Product-relative cutoff sweep

|   z_min |   mean_purity |   worst_purity |   mean_recall_of_relevant |   median_cohort_n |   empty_cohorts |   pinch_purity |   pinch_n |
|--------:|--------------:|---------------:|--------------------------:|------------------:|----------------:|---------------:|----------:|
|       0 |          66.2 |            8.4 |                      38.6 |               112 |               0 |            9.4 |       204 |
|       2 |          71   |            9.8 |                      34.4 |                55 |               0 |           43.5 |        32 |
|       3 |          85.3 |           26.5 |                      20.2 |                 7 |               1 |          100   |         5 |
|       4 |          97.7 |           85   |                      10.9 |                 3 |               5 |          nan   |         0 |
