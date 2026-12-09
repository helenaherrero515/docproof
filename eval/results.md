| Metric | Value (Wilson 95% interval) | n | Target |
| --- | --- | ---: | --- |
| Triage accuracy (class) | 97.2% (85.8% to 99.5%) | 36 | 85% or better |
| Triage: doc bug yes or no | 97.2% (85.8% to 99.5%) | 36 |  |
| Triage: precision of `doc_bug` | 100.0% (43.8% to 100.0%) | 3 |  |
| Triage: recall of `doc_bug` | 75.0% (30.1% to 95.4%) | 4 |  |
| Verified fix rate (triaged doc bugs) | 94.3% (81.4% to 98.4%) | 35 | 70% or better |
| Verified fix rate (hand-labeled doc bugs) | 75.0% (30.1% to 95.4%) | 4 |  |
| Maintainer agreement (fixes produced) | not measured | 0 | 60% or better |
| Maintainer agreement (all pairs) | not measured | 0 |  |
| False fix rate | not measured | 0 | Under 5% |
| Abstention quality | not measured | 0 | 80% or better |
| Dollars per verified fix | $0.0026 | 33 | Reported per ablation arm |
| Tokens per verified fix | 6,341 | 33 |  |
| Seconds per verified fix | 17.8 | 33 |  |

- Maintainer agreement: not measured. It needs the scored pairs of the branch-drift backtest.
- False fix rate: not measured. It needs a review CSV (`id,kind,agree,note`) with rows of kind `fix`.
- Abstention quality: not measured. It needs a review CSV (`id,kind,agree,note`) with rows of kind `abstention`.
- Verified fix rate: 3 doc bugs were not attempted because the model API refused or failed the call (a quota, an overload, an outage), and are left out of it. Their `repair.reason` says which.
- Triage accuracy: 36 labels are left out (no such record, a label for another tool version, or a class that is not one of the six).

Per ablation arm:

| Arm | Triage accuracy | Verified fix rate | Maintainer agreement | Dollars per verified fix | Tokens per verified fix | Seconds per verified fix |
| --- | --- | --- | --- | --- | --- | --- |
| `A0` | 94.4% (81.9% to 98.5%), n = 36 | 100.0% (88.6% to 100.0%), n = 30 | 72.0% (52.4% to 85.7%), n = 25 | $0.0038 | 6,798 | 27.5 |
| `A2` | 97.2% (85.8% to 99.5%), n = 36 | 94.3% (81.4% to 98.4%), n = 35 | 71.4% (52.9% to 84.7%), n = 28 | $0.0026 | 6,341 | 17.8 |

- `A0`: 1 of 31 repair sessions were not attempted because the model API refused the call, and are left out of its verified fix rate.
- `A2`: 3 of 38 repair sessions were not attempted because the model API refused the call, and are left out of its verified fix rate.
