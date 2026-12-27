"""Price synthetic race strategy scenarios and find a batch that meets both limits."""
import argparse
from itertools import combinations
import json
from pathlib import Path


def unique(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f"duplicate key {key}")
        data[key] = value
    return data


def number(value, label, low=0, high=10**12):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label} must be an integer between {low} and {high}")
    return value


def validate(config, forecasts):
    if not isinstance(forecasts, dict) or not 1 <= len(forecasts) <= 12:
        raise ValueError("expected 1–12 forecasts")
    weights = {}
    for name, item in forecasts.items():
        if not name.strip() or not isinstance(item, dict):
            raise ValueError("invalid forecast")
        weights[name] = number(item.get("weight"), "weight", 1, 10000)
    keys = {"budget_micros", "spent_micros", "reserve_micros", "deadline_s", "slots",
            "rate_micros_per_s", "start_micros", "minimum_s", "increment_s", "jobs"}
    if not isinstance(config, dict) or config.keys() != keys:
        raise ValueError("expected exactly the weekend configuration fields")
    for key in keys - {"jobs", "slots"}:
        number(config[key], key, int(key in ("increment_s", "deadline_s")))
    number(config["slots"], "slots", 1, 100000)
    jobs = config["jobs"]
    if not isinstance(jobs, dict) or jobs.keys() != weights.keys():
        raise ValueError("job names must match every forecast")
    for job in jobs.values():
        if not isinstance(job, dict) or job.keys() != {"tasks", "runtime_s", "required"}:
            raise ValueError("each job needs tasks, runtime_s and required")
        number(job["tasks"], "tasks", 1, 100000)
        number(job["runtime_s"], "runtime_s", 1)
        if type(job["required"]) is not bool:
            raise ValueError("required must be a boolean")
    return weights


def ceil_div(n, d):
    return (n + d - 1) // d


def quote(config, job):
    seconds = max(job["runtime_s"], config["minimum_s"])
    billed = ceil_div(seconds, config["increment_s"]) * config["increment_s"]
    runtime = job["runtime_s"] * job["tasks"]
    total = billed * job["tasks"]
    fee = config["start_micros"] * job["tasks"]
    return dict(compute_s=runtime, billed_s=total, rounding_s=total - runtime,
                cost_micros=total * config["rate_micros_per_s"] + fee,
                wall_s=job["runtime_s"] * ceil_div(job["tasks"], config["slots"]))


def min_slots(jobs, deadline):
    """Scenarios execute serially. Within one scenario, tasks run in parallel waves."""
    def fits(slots):
        return sum(j["runtime_s"] * ceil_div(j["tasks"], slots) for j in jobs) <= deadline
    lo, hi = 1, max(j["tasks"] for j in jobs)
    if not fits(hi):
        return None
    while lo < hi:
        mid = (lo + hi) // 2
        if fits(mid):
            hi = mid
        else:
            lo = mid + 1
    return lo


def read_outcome_matrix(results, weights):
    """Validate the complete simulator result before comparing subsets."""
    if (not isinstance(results, dict) or results.get("weights") != weights
            or any(type(w) is not int for w in results["weights"].values())):
        raise ValueError("results must use the same forecast weights")
    calls = results.get("calls")
    if not isinstance(calls, list) or not calls:
        raise ValueError("expected simulator calls")
    matrix = {}
    for call in calls:
        if not isinstance(call, dict) or "first_stop" not in call:
            raise ValueError("invalid first stop")
        lap, outcomes = call["first_stop"], call.get("outcomes")
        if lap is not None:
            number(lap, "first stop", 1, 200)
        if lap in matrix or not isinstance(outcomes, dict) or outcomes.keys() != weights.keys():
            raise ValueError("duplicate stop or missing outcome")
        matrix[lap] = {}
        for name, outcome in outcomes.items():
            if not isinstance(outcome, dict):
                raise ValueError("expected outcome object")
            matrix[lap][name] = number(outcome.get("total_ms"), "total_ms", 1)
    return matrix


class DecisionAudit:
    """Compare subset choices against the same complete saved forecast."""

    def __init__(self, matrix, weights):
        self.matrix = matrix
        self.weights = weights
        self.best = {name: min(row[name] for row in matrix.values()) for name in weights}
        self.full = self.choice(weights)

    def weighted(self, lap, names):
        return sum(self.matrix[lap][name] * self.weights[name] for name in names)

    def worst(self, lap, names):
        return max(self.matrix[lap][name] - self.best[name] for name in names)

    def choice(self, names):
        return min(self.matrix, key=lambda lap: (self.weighted(lap, names),
                                                  self.worst(lap, names), lap or 0))

    def evaluate(self, selected):
        if not selected:
            return None
        subset = self.choice(selected)
        loss = self.weighted(subset, self.weights) - self.weighted(self.full, self.weights)
        return dict(full_first_stop=self.full, subset_first_stop=subset,
                    expected_loss_ms=loss / sum(self.weights.values()),
                    subset_worst_regret_ms=self.worst(subset, self.weights),
                    full_worst_regret_ms=self.worst(self.full, self.weights))


def decisions(results, weights, selected):
    """Re-evaluate first-stop calls using saved simulator totals."""
    return DecisionAudit(read_outcome_matrix(results, weights), weights).evaluate(selected)


def plan(config, forecasts, retries=0, results=None, max_expected_loss_ms=None):
    if max_expected_loss_ms is not None:
        number(max_expected_loss_ms, "expected loss limit")
        if results is None:
            raise ValueError("an expected loss limit requires saved simulator results")
    weights = validate(config, forecasts)
    attempts = 1 + number(retries, "retries", 0, 10)
    jobs = config["jobs"]
    available = config["budget_micros"] - config["spent_micros"] - config["reserve_micros"]
    deadline = config["deadline_s"]
    quotes = {k: quote(config, jobs[k]) for k in sorted(jobs)}

    def batch(names):
        cost = sum(quotes[k]["cost_micros"] for k in names) * attempts
        wall = sum(quotes[k]["wall_s"] for k in names) * attempts
        return dict(names=names, weight=sum(weights[k] for k in names), cost_micros=cost,
                    wall_s=wall, balance_micros=available - cost, slack_s=deadline - wall,
                    fits=cost <= available and wall <= deadline)

    full = batch(sorted(jobs))
    required = {k for k in jobs if jobs[k]["required"]}
    best = rank = None
    guarded = guarded_rank = None
    audit = DecisionAudit(read_outcome_matrix(results, weights), weights) if results is not None else None
    # At most 4095 nonempty subsets. Required weather cases cannot be traded away.
    for size in range(1, len(jobs) + 1):
        for names in combinations(sorted(jobs), size):
            if not required.issubset(names):
                continue
            candidate = batch(list(names))
            key = (-candidate["weight"], candidate["cost_micros"], candidate["wall_s"], names)
            if not candidate["fits"]:
                continue
            if rank is None or key < rank:
                best, rank = candidate, key
            if max_expected_loss_ms is not None:
                evidence = audit.evaluate(names)
                if evidence["expected_loss_ms"] <= max_expected_loss_ms:
                    guarded_key = (evidence["subset_worst_regret_ms"], *key)
                    if guarded_rank is None or guarded_key < guarded_rank:
                        guarded = dict(batch=candidate, decision_audit=evidence)
                        guarded_rank = guarded_key

    # Bound the number of complete extra passes by both money and time.
    one = full["cost_micros"] // attempts
    passes = deadline // (full["wall_s"] // attempts)
    if one:
        passes = min(passes, available // one)
    if available < 0:
        passes = 0
    report = dict(available_micros=available, per_attempt=quotes, attempts=attempts,
                  full=full, full_passes_possible=max(0, passes),
                  full_min_slots_for_time=min_slots(list(jobs.values()), deadline // attempts),
                  recommended=best, omitted=sorted(jobs.keys() - set(best["names"] if best else [])))
    if audit is not None:
        report["decision_audit"] = audit.evaluate(best["names"] if best else [])
    if max_expected_loss_ms is not None:
        report["decision_guard"] = dict(max_expected_loss_ms=max_expected_loss_ms,
                                        recommendation=guarded)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("weekend", type=Path)
    parser.add_argument("forecasts", type=Path)
    parser.add_argument("--retries", type=int, default=0, help="full extra attempts to reserve")
    parser.add_argument("--results", type=Path, help="optional forecast.py output for a retrospective audit")
    parser.add_argument("--max-expected-loss-ms", type=int,
                        help="retrospectively find a feasible subset within this decision loss")
    args = parser.parse_args()

    def read(path):
        return json.loads(path.read_bytes(), object_pairs_hook=unique)

    try:
        report = plan(read(args.weekend), read(args.forecasts), args.retries,
                      read(args.results) if args.results else None, args.max_expected_loss_ms)
        print(json.dumps(report, indent=2))
        return 0 if report["full"]["fits"] else 1
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
