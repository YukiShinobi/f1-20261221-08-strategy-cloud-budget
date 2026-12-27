import json
from pathlib import Path
from random import Random
import subprocess
import sys
import unittest

from budget import decisions, min_slots, plan, unique


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads(Path("weekend.json").read_bytes())
        self.cases = json.loads(Path("forecasts.json").read_bytes())

    def test_minimum_and_billing_step_per_task(self):
        q = plan(self.config, self.cases)["per_attempt"]
        self.assertEqual(q["dry"], dict(compute_s=240, billed_s=360, rounding_s=120,
                                        cost_micros=186000, wall_s=80))
        self.assertEqual(q["rain"]["cost_micros"], 138000)
        self.assertEqual(q["rain_and_safety_car"]["rounding_s"], 16)

    def test_forecast_weight_does_not_multiply_work(self):
        self.cases["dry"]["weight"] = 9999
        report = plan(self.config, self.cases)
        self.assertEqual(report["full"]["cost_micros"], 508000)
        self.assertEqual(report["full"]["slack_s"], -1)
        self.assertEqual(report["full"]["balance_micros"], -8000)
        self.assertEqual(report["full_min_slots_for_time"], 6)
        self.assertEqual(report["recommended"]["names"], ["dry", "rain_and_safety_car"])

    def test_exact_fit_with_prior_spend_and_reserve(self):
        config = self.config | dict(budget_micros=1008000, deadline_s=241)
        r = plan(config, self.cases)
        self.assertEqual(r["recommended"], r["full"])
        self.assertTrue(r["full"]["fits"])
        self.assertEqual(r["full_passes_possible"], 1)

    def test_no_plan_if_required_case_would_be_dropped(self):
        r = plan(self.config | {"deadline_s": 85}, self.cases)
        self.assertIsNone(r["recommended"])
        self.assertIsNone(r["full_min_slots_for_time"])

    def test_retries_rebill_and_consume_time(self):
        cfg = self.config | dict(budget_micros=1516000, deadline_s=720)
        r = plan(cfg, self.cases, 1)
        self.assertTrue(r["full"]["fits"])
        self.assertEqual((r["full_passes_possible"], r["full"]["wall_s"]), (2, 482))
        self.assertFalse(plan(cfg, self.cases, 2)["full"]["fits"])

    def test_zero_rate_and_prior_overspend(self):
        cfg = self.config | dict(rate_micros_per_s=0, start_micros=0, deadline_s=500)
        self.assertEqual(plan(cfg, self.cases)["full_passes_possible"], 2)
        r = plan(cfg | {"spent_micros": 999999}, self.cases)
        self.assertIsNone(r["recommended"])
        self.assertEqual(r["full_passes_possible"], 0)

    def test_exact_subset_beats_picking_largest_first(self):
        self.config.update(budget_micros=6, spent_micros=0, reserve_micros=0,
                           rate_micros_per_s=0, start_micros=1)
        for name, tasks, weight in (("rain", 3, 3), ("dry", 5, 5), ("rain_and_safety_car", 3, 3)):
            self.config["jobs"][name].update(tasks=tasks, required=False)
            self.cases[name]["weight"] = weight
        r = plan(self.config, self.cases)
        self.assertEqual(r["omitted"], ["dry"])
        self.assertEqual(r["recommended"]["weight"], 6)

    def test_slot_search_matches_exhaustive_schedule(self):
        rng = Random(91)
        for _ in range(100):
            jobs = [dict(tasks=rng.randint(1, 20), runtime_s=rng.randint(2, 10)) for _ in range(4)]
            deadline = rng.randint(10, 200)
            feasible = [n for n in range(1, 21) if
                        sum(len(range(0, j["tasks"], n)) * j["runtime_s"] for j in jobs) <= deadline]
            self.assertEqual(min_slots(jobs, deadline), min(feasible, default=None))

    def test_decision_audit_recomputes_regret_over_all_cases(self):
        w = {"dry": 3, "wet": 1}
        matrix = dict(weights=w, calls=[
            dict(first_stop=5, outcomes={"dry": {"total_ms": 101000}, "wet": {"total_ms": 102000}}),
            dict(first_stop=6, outcomes={"dry": {"total_ms": 100000}, "wet": {"total_ms": 111000}})])
        self.assertEqual(decisions(matrix, w, ["dry"]), dict(
            full_first_stop=5, subset_first_stop=6, expected_loss_ms=1500,
            full_worst_regret_ms=1000, subset_worst_regret_ms=9000))
        matrix["calls"][0]["outcomes"].pop("wet")
        with self.assertRaisesRegex(ValueError, "missing outcome"):
            decisions(matrix, w, ["dry"])

    def test_invalid_inputs(self):
        for patch in (dict(slots=0), dict(budget_micros=1.5), dict(spent_micros=True),
                      dict(increment_s=0), dict(jobs={}), dict(unknown=12)):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                plan(self.config | patch, self.cases)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            json.loads('{"dry":1,"dry":2}', object_pairs_hook=unique)

    def test_cli_signals_full_batch_exceeds_limit(self):
        run = subprocess.run([sys.executable, "budget.py", "weekend.json", "forecasts.json"],
                             capture_output=True)
        self.assertEqual(run.returncode, 1)
        self.assertEqual(json.loads(run.stdout)["recommended"]["cost_micros"], 370000)

    def test_saved_forecast_finds_a_costly_omission(self):
        result = json.loads(Path("synthetic-results.json").read_bytes())
        audit = plan(self.config, self.cases, results=result)["decision_audit"]
        self.assertEqual(audit["full_first_stop"], result["expected_first_stop"])
        self.assertEqual(audit["subset_first_stop"], 6)
        self.assertAlmostEqual(audit["expected_loss_ms"], 9900 / 77)
        self.assertEqual(audit["subset_worst_regret_ms"], 21400)

    def test_guard_preserves_call_when_weight_first_batch_fails(self):
        result = json.loads(Path("synthetic-results.json").read_bytes())
        report = plan(self.config, self.cases, results=result, max_expected_loss_ms=0)
        self.assertEqual(report["decision_audit"]["subset_first_stop"], 6)
        guarded = report["decision_guard"]["recommendation"]
        self.assertEqual(guarded["batch"]["names"], ["rain", "rain_and_safety_car"])
        self.assertEqual((guarded["batch"]["cost_micros"], guarded["batch"]["wall_s"]),
                         (322000, 161))
        self.assertEqual(guarded["decision_audit"]["subset_first_stop"], 5)
        self.assertEqual(guarded["decision_audit"]["expected_loss_ms"], 0)

    def test_guard_returns_no_recommendation_if_only_unsafe_batch_fits(self):
        result = json.loads(Path("synthetic-results.json").read_bytes())
        self.config.update(budget_micros=870000)
        # Make rain too slow to run in any subset. The required safety-car case
        # still fits and its result can be made to favor the unsafe stop.
        self.config["jobs"]["rain"]["runtime_s"] = 999
        self.cases["rain"]["weight"] = 75
        result["weights"]["rain"] = 75
        for call in result["calls"]:
            outcomes = call["outcomes"]
            outcomes["rain_and_safety_car"]["total_ms"] = outcomes["dry"]["total_ms"]
        self.assertIsNotNone(plan(self.config, self.cases)["recommended"])
        guard = plan(self.config, self.cases, results=result, max_expected_loss_ms=0)["decision_guard"]
        self.assertIsNone(guard["recommendation"])

    def test_guard_requires_matrix_and_nonnegative_integer_limit(self):
        with self.assertRaisesRegex(ValueError, "saved simulator"):
            plan(self.config, self.cases, max_expected_loss_ms=0)
        with self.assertRaisesRegex(ValueError, "loss limit"):
            plan(self.config, self.cases, max_expected_loss_ms=-1)
