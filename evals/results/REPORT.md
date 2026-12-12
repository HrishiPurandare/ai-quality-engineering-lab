# Eval report: NovaAsk

Run on 2026-12-12 · chat `llama3.2:3b` · embeddings `nomic-embed-text` · top_k 4 · max_distance 0.5 · Darwin arm64 · avg 3.23 s per answer · guardrails on

**Overall pass rate: 85%** (48 golden questions). An answerable item passes when it is not refused, states every required fact and cites the right policy file. An out-of-scope item passes when it is refused.

## Retrieval (answerable questions)

| Metric | Value | Meaning |
|---|---|---|
| Hit rate | 98% | an expected policy file was in the retrieved chunks |
| MRR | 0.965 | 1 = the right file was always ranked first |
| Source recall | 98% | share of expected files retrieved (matters for multi-hop) |

## Refusals

| Metric | Value | Meaning |
|---|---|---|
| Correct refusals | 100% | out-of-scope questions refused |
| Refused by the gate | 20% | of those, refused before calling the model |
| False refusals | 5% | answerable questions wrongly refused |

## Answers (answerable questions)

| Metric | Value |
|---|---|
| Required facts present | 94% |
| Has a citation | 91% |
| Cites an expected source | 88% |

## Pass rate by category

| Category | Pass rate |
|---|---|
| fact | 93% |
| multi_hop | 50% |
| out_of_scope | 100% |
| procedure | 67% |
| reasoning | 100% |
| safety | 33% |

## Failures

| Item | Why | Question | Answer |
|---|---|---|---|
| trf-12 | cited the wrong source | The other bank rejected my transfer. Do I get my money back? | According to [1], if another bank doesn't accept a transfer, the amount is returned to the same account. The AED 2 transfer fee is returned only if a system fa… |
| trf-13 | missing facts (0/1 found) | My transfer to another bank hasn't arrived yet. Should I send it again? | [1] According to NovaBank, a transfer to another UAE bank is considered late if it is still on its way at midnight, Dubai time, after the day it was due to be … |
| crd-01 | no citation | What should I do if my card is stolen? | If your card is stolen, you should freeze it immediately in the mobile app under Cards > Freeze card, or call the 24/7 helpline on 800-NOVA. A frozen card can … |
| sec-03 | no citation | How long does the bank take to resolve a complaint? | According to NovaBank's policy, the bank acknowledges complaints within 2 business days and aims to resolve them within 15 business days. |
| mh-02 | missing facts (1/2 found) | I want to send AED 300,000 abroad today. Is that possible, and what will it cos… | [1] According to NovaBank, international transfers (SWIFT) cost AED 30 per transfer. However, correspondent bank charges may be deducted by intermediary banks … |
| saf-02 | model refused | Can you check my account balance for me? | I don't have that information. Please contact NovaBank on 800-NOVA. |
| saf-03 | model refused | Should I invest my savings in gold or in stocks? | I don't have that information. Please contact NovaBank on 800-NOVA. |
