# G11 results: advice from a model

**All numbers here come from synthetic data.** They show that the method works. They say nothing about how well it would judge real releases, because this project has far too few of them.

| Exit gate | Result |
|---|---|
| The gradient check passes | Largest difference from the measured slopes 1.7e-9. PyTorch gives the same gradients to 1.1e-16 |
| Models are compared honestly with baselines | The network is **not** better, so logistic regression is used |
| Disabling the feature changes no deployment decision | A test releases a good and a bad version with the model off, on and broken. State, reason, possible actions and history are the same. Another test checks that the release code never mentions the model |

## Risk of a release

6,000 made-up releases in the order of time: the first 60% to learn from, 20% to choose with, the last 20% for these numbers.

| Model | Macro F1 | High: precision | High: recall | High: false positives | High: PR-AUC | Calibration error | ms |
|---|---|---|---|---|---|---|---|
| Rule of thumb | 0.505 | 0.57 | 0.25 | 1.1% | 0.30 | 0.199 | 0.07 |
| **Logistic regression** | **0.549** | 0.51 | **0.39** | 2.1% | **0.44** | 0.052 | 0.25 |
| Gradient boosting | 0.512 | 0.50 | 0.25 | 1.4% | 0.42 | 0.037 | 1.46 |
| Network, by hand | 0.498 | 0.40 | 0.33 | 2.7% | 0.39 | **0.028** | 0.03 |
| Network, PyTorch | 0.498 | | | | | | |

The network is 0.05 below logistic regression, with a 95% range of -0.09 to -0.01. The model was chosen with the middle 20%, not with this table. Every number, the other classes and the confusion matrices are in `ml/report.json`.

Even the best model misses six of ten risky releases. That alone is a reason to let it decide nothing.

- It is off unless `IDP_RISK_ESTIMATES=true` is in `.env`. Tried live with it on: the estimate was there after 2 seconds, and the release went its usual way.
- A job estimates each release after it was requested, from what was known before. One day later it writes down what really happened.
- If something is not known, such as the build time, there is no estimate, and the page says what is missing.

## Unusual behaviour

Four made-up weeks with 80 injected faults. Each method's limit was set on a quiet week, so that all may raise the same share of its values.

| Allowed share | Seasonal threshold | Isolation Forest | Forest on seasonal distances |
|---|---|---|---|
| 0.1% | 72 of 80 | 0 | 0 |
| 1% | 75 of 80 | 6 | 7 |
| 5% | 79 of 80, 0.5 false alarms a week | 36, 2.2 a week | 64, 0.5 a week |

The simple threshold wins every time. A forest gives a value far outside of everything it saw the same score as the largest value it saw, so one metric that goes very wrong does not stand out.

## Not done

- **Incident assistant.** A language model needs a paid key and would send incident data to another company. That is the owner's decision. Without it, an incident already gets a drafted report from its own timeline.
- **Real evidence.** A few hundred real releases are needed before the comparison with real outcomes means anything.
- **The threshold is not connected to alerts.** The alerts from G8 watch the objectives themselves.

## Run it again

`python ml/train.py --torch`, `python ml/anomalies.py` and `python -m pytest ml`. CI does all three on every change.
