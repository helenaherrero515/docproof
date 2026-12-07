| Metric | Value (Wilson 95% interval) | n | Target |
| --- | --- | ---: | --- |
| Triage accuracy (class) | 97.2% (90.4% to 99.2%) | 72 | 85% or better |
| Triage: doc bug yes or no | 97.2% (90.4% to 99.2%) | 72 |  |
| Triage: precision of `doc_bug` | 100.0% (61.0% to 100.0%) | 6 |  |
| Triage: recall of `doc_bug` | 75.0% (40.9% to 92.9%) | 8 |  |
| Verified fix rate (triaged doc bugs) | not measured | 0 | 70% or better |
| Verified fix rate (hand-labeled doc bugs) | not measured | 0 |  |
| Maintainer agreement (fixes produced) | not measured | 0 | 60% or better |
| Maintainer agreement (all pairs) | not measured | 0 |  |
| False fix rate | not measured | 0 | Under 5% |
| Abstention quality | not measured | 0 | 80% or better |
| Dollars per verified fix | not measured | 0 | Reported per ablation arm |
| Tokens per verified fix | not measured | 0 |  |
| Seconds per verified fix | not measured | 0 |  |

- Verified fix rate: not measured. It needs a records file that `docproof fix` wrote, in which triage called at least one failure `doc_bug`.
- Maintainer agreement: not measured. It needs the scored pairs of the branch-drift backtest.
- False fix rate: not measured. It needs a review CSV (`id,kind,agree,note`) with rows of kind `fix`.
- Abstention quality: not measured. It needs a review CSV (`id,kind,agree,note`) with rows of kind `abstention`.
- Cost and speed: not measured. It needs a records file with `repair` sections, as `docproof fix` writes.

Per ablation arm:

| Arm | Triage accuracy | Verified fix rate | Maintainer agreement | Dollars per verified fix | Tokens per verified fix | Seconds per verified fix |
| --- | --- | --- | --- | --- | --- | --- |
| `A0` | 90.0% (59.6% to 98.2%), n = 10 | 80.6% (63.7% to 90.8%), n = 31 | 58.3% (38.8% to 75.5%), n = 24 | $0.0042 | 10,343 | 46.5 |
| `A1` | 10.0% (1.8% to 40.4%), n = 10 | not measured | not measured | not measured | not measured | not measured |
| `A2` | 90.0% (59.6% to 98.2%), n = 10 | 0.0% (0.0% to 8.8%), n = 40 | not measured | not measured | not measured | not measured |

- `A0`: 41 of 106 triage calls got no usable answer (the model API refused them, or the reply could not be read). Those failures count as undecided, so its triage accuracy counts the failed calls too.
- `A0`: 4 of 35 repair sessions were not attempted because the model API refused the call, and are left out of its verified fix rate.
- `A1`: 103 of 106 triage calls got no usable answer (the model API refused them, or the reply could not be read). Those failures count as undecided, so its triage accuracy counts the failed calls too.
- `A2`: 28 of 28 repair sessions were not attempted because the model API refused the call, and are left out of its verified fix rate.
