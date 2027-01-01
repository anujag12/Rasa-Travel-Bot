# NLU pipeline comparison

Same training data (`data/nlu.yml`, ~450 examples), same held-out test set (`tests/test_nlu.yml`, 124 sentences with no training overlap) and same 5-fold cross-validation for all three. Only the featurisers differed between the three configs used to produce this comparison; the spaCy and pre-DistilBERT baseline configs were deleted afterwards, since the project now runs DistilBERT only (`config.yml`) and those two lost the comparison. The custom spell-correction step ran first in every variant. The raw test reports are not part of this repository.

| | Baseline (current) | spaCy `en_core_web_md` | DistilBERT (`LanguageModelFeaturizer`) |
|---|---|---|---|
| Held-out intent accuracy | 91.1 % | 83.9 % | **92.7 %** |
| Held-out macro F1 | 0.906 | 0.839 | **0.922** |
| Held-out entity micro F1 | 0.861 | 0.786 | **0.929** |
| Held-out `dates` entity F1 | 0.71 | 0.68 | **0.94** |
| 5-fold CV intent accuracy | 75.2 % ± 6.8 | 77.6 % ± 3.5 | **81.4 % ± 4.6** |
| 5-fold CV entity accuracy | 97.5 % | 97.1 % | **98.5 %** |
| Inference latency per message (p50 / p95, CPU) | 3 / 4 ms | 6 / 7 ms | 27 / 29 ms |
| Server memory | ~1.1 GB | ~1.7 GB | ~1.7 GB |
| Extra download | none | ~53 MB model | ~270 MB weights fetched from Hugging Face on first use |
| Training time (NLU only) | 43 s | 43 s | 59 s |

Notes: DIET training is not deterministic, so single-run differences of about 2 points on 124 sentences are within noise; the cross-validation gap (81 vs 75) and the `dates` entity gain (0.71 → 0.94) are the clearer signals. All variants are far inside the 3-second latency limit.
