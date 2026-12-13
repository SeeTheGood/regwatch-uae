# Results on real regulator data (UAE)

Sample: 8 real publications retrieved on 2026-12-13 with Tavily from the CBUAE
Rulebook (4, one in Arabic), DFSA, VARA, FATF and SCA. Short verbatim excerpts with
links are in `data/real/sources/`. Relevance labels (6 relevant, 2 out of scope)
and expected obligation counts (14) are the author's illustrative assessment,
not compliance-validated.

Run it yourself: `python run_demo.py --dataset real`.

| Publication | Language | Outcome |
|---|---|---|
| CBUAE SME Customer Protection Regulation (Circular 2/2026), Art. 3 | EN | Relevant, 3 obligations, in force since 13 Sep 2026, 1 gap (bilingual disclosure) |
| CBUAE Guidance Note on responsible AI/ML (11 Feb 2026) | EN | Relevant, 3 obligations, no application date (flagged "deadline unknown") |
| CBUAE Outsourcing Regulation for Banks (Circular 14/2021) | **AR** | Relevant, 2 obligations quoted in Arabic, mapped to the outsourcing register and data-residency standard |
| CBUAE Takaful Insurance Regulation | EN | Archived: insurers only (exclusion) |
| DFSA letter on fitness and propriety of employees | EN | Relevant, 2 obligations, mapped to the DIFC branch control |
| VARA Compliance and Risk Management Rulebook, Travel Rule | EN | Relevant, 2 obligations |
| FATF revised Recommendation 16 (June 2025) | EN | Relevant, 2 obligations, applies end of 2030 |
| SCA news on virtual-asset licensing (2023) | EN | Proposed "not applicable": investor message, no obligation |

## Scores

| Measure | Result | Target |
|---|---|---|
| Relevance recall (SC1) | 100% (6 of 6) | ≥ 95% |
| Relevance precision | 86% (1 false positive: the SCA news item, which the reviewer then marks not applicable) | – |
| Citation accuracy of tasks (SC2) | 100% | ≥ 99% |
| Obligation extraction recall | 100% (14 of 14) | ≥ 85% |
| Recall by language | EN 100%, AR 100% (gap 0) | gap ≤ 10 points |
| Policy mapping, top match correct (SC4, author's assessment) | 79% (11 of 14) | ≥ 85% |
| Audit chain intact, every decision logged (SC5) | yes, 8 of 8 | 100% |

## Mapping errors (what to fix next)

- AI guidance 7(c), customers' right to request human review: top match was the
  outsourcing register instead of the AI governance policy.
- FATF INR.16 para. 10, verifying customer information on suspicion: top match
  was marketing pre-approval; correct is the payment-transparency procedure.
- VARA III.G.6, due diligence on counterparty VASPs: top match was the
  outsourcing register; the bank needs a counterparty due-diligence control
  (a real gap).

All three come from keyword overlap (TF-IDF). Multilingual embeddings with a
re-ranker, and regime-aware filtering, are the planned fix.
