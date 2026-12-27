# Race strategy compute budget

Which forecast could you leave out to meet a deadline, and would it change the pit call? This offline planner prices hypothetical compute tasks, fits a batch under a weekend cap and audits the sporting cost of dropping a case. It makes no network calls and starts no compute jobs.

![A full batch exceeds both limits. The smaller batch fits, but changes the pit decision.](decision.svg)

## Run the synthetic weekend

Use Python 3.10+ from this directory. No packages are required.

```sh
python budget.py weekend.json forecasts.json --results synthetic-results.json
python budget.py weekend.json forecasts.json --retries 1
python -m unittest -v
```

The example commands deliberately exit **1** because the full batch exceeds a limit. Exit 0 means the full request fits. Exit 2 indicates invalid input. JSON on stdout includes any feasible fallback.

| Plan | Cost | Wall time | Expected first stop | Largest loss against the best call in each forecast |
| --- | ---: | ---: | ---: | ---: |
| All three forecasts | £0.508 | 241 s | After lap 5 | 0.3 s |
| Dry and rain with safety car | £0.370 | 166 s | After lap 6 | 21.4 s |

The £1 budget has £0.40 already spent and £0.10 reserved. The 240-second deadline and remaining £0.50 both rule out the full run. Omitting rain without a safety car saves 75 seconds of compute time but moves the expected pit stop one lap later. Scoring that choice over all three forecasts adds about **129 ms** on average. The 21.4 s figure is the worst loss in a single forecast.

## Model a different batch

- Enter invented or measured task durations in seconds. Money is integer millionths of a single currency unit. The examples assume GBP and fictional rates. Each task pays a start charge plus the per-second rate on its duration, raised to the minimum then rounded up to a whole billing increment. Storage, transfers, tax and queuing are excluded.
- Each scenario runs identical tasks in waves up to the slot count. Scenarios run sequentially. Billing rounds per task, while scheduling uses actual runtime. Six slots clear the full time limit here, though the cost stays above budget. A null minimum slot count means the deadline cannot be met at any parallelism.
- `--retries N` reserves N additional complete passes, each billed again. `full_passes_possible` includes the first attempt. A required scenario can never be removed. The planner searches every nonempty subset of up to 12 forecasts, maximising weight then minimising cost, elapsed seconds and finally the sorted names. A null recommendation means no allowed subset fits.
- Match job names to the named forecasts. Each weight (1–10,000) expresses relative importance and has no effect on task count. Weather and safety-car overrides belong to the simulator.

## Reproduce the decision audit

The saved case uses the [strategy simulator's forecast code](https://github.com/YukiShinobi/Race-strategy-simulator/tree/2043b2815444bffd13baa22c710871e1117a6d1e) with its synthetic rain scenario and this repository's dry weight of 75. With that revision in a sibling directory named Race-strategy-simulator, run

```sh
mkdir local-data
python ../Race-strategy-simulator/forecast.py ../Race-strategy-simulator/synthetic-rain.json forecasts.json > local-data/results.json
python budget.py weekend.json forecasts.json --results local-data/results.json
```

The optional audit needs saved totals for **all** cases. Use the same underlying race and forecast definitions. The tool checks names, weights and matrix completeness but cannot verify file origin. It minimises weighted total race time, breaking ties by worst regret then earlier stop. Follow-up tyre choices can adapt once the forecast resolves. Without saved results, the planner reports only cost and coverage. All examples are synthetic. [Explore the separate interactive pit strategy demo](https://yuki-motorsport-lab.vercel.app/#strategy).

## Find a decision-preserving batch in a rehearsal

```sh
python budget.py weekend.json forecasts.json --results synthetic-results.json --max-expected-loss-ms 0
```

The weight-first recommendation spends 370,000 microcredits, takes 166 s and picks lap 6. The decision guard evaluates every feasible nonempty subset with all mandatory cases present. For each subset it chooses a lap using that subset alone, then scores the lap against the full saved matrix. The guard enforces the requested expected loss cap and ranks the survivors by lowest worst-case regret, highest weight, lowest cost and shortest wall time. It finds a 322,000-microcredit batch taking 161 s that preserves the full forecast's lap-5 call and 300 ms worst-case regret. If no batch qualifies, `decision_guard.recommendation` is null.

This is a retrospective rehearsal. Selecting cases requires results for all cases and all candidate stops. Use independent scenarios to validate any scheduling policy before relying on it during a race. The existing exit status still reports full-batch feasibility.

The decision guard was developed with AI assistance and uses a synthetic simulator result.
