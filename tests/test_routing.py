from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock

from examples.pagination.demo import load_task, run_demo
from hybrid_inference.contracts import Check, ModelReply, Route, SourceFile, Task
from hybrid_inference.core import CodingTaskRouter, ThresholdRouter, run_task

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPECTED_PAGINATION_REASON = (
    "Base 25 + edit scope 0 (1 allowed paths) + source size 0 (3 source lines) = 25 points."
)
FALLBACK_REASON = "Missing allowed paths or source snapshots; using Task.difficulty."


class CodingTaskRouterTests(unittest.TestCase):
    def test_pagination_uses_metadata_instead_of_manual_difficulty(self):
        task = replace(load_task(), difficulty=0.9)
        route = CodingTaskRouter()(task)

        self.assertEqual((route.model, route.score, route.threshold), ("fast", 0.25, 0.7))
        self.assertIn("edit scope 0 (1 allowed paths)", route.reason)
        self.assertIn("source size 0 (3 source lines)", route.reason)
        self.assertEqual(ThresholdRouter(0.7)(task).model, "strong")

    def test_edit_scope_counts_unique_paths_and_is_capped(self):
        task = load_task()
        for paths, expected in (
            (("a.py", "a.py"), ("fast", 0.25)),
            (("a.py", "b.py"), ("fast", 0.5)),
            (("a.py", "b.py", "c.py", "d.py"), ("strong", 0.75)),
        ):
            with self.subTest(paths=paths):
                route = CodingTaskRouter()(replace(task, allowed_paths=paths))
                self.assertEqual((route.model, route.score), expected)

    def test_source_size_bands_include_read_only_context(self):
        task = load_task()
        for lines, score in ((200, 0.25), (201, 0.5), (500, 0.5), (501, 0.75)):
            with self.subTest(lines=lines):
                files = task.files + (SourceFile("read_only.py", "pass\n" * (lines - 3)),)
                route = CodingTaskRouter()(replace(task, files=files))
                self.assertEqual(route.score, score)
                self.assertIn(f"({lines} source lines)", route.reason)

    def test_combined_score_is_capped(self):
        task = replace(
            load_task(),
            allowed_paths=("pagination.py", "a.py", "b.py"),
            files=(SourceFile("pagination.py", "pass\n" * 501),),
        )
        route = CodingTaskRouter(threshold=1)(task)
        self.assertEqual((route.model, route.score), ("strong", 1.0))
        self.assertIn("Capped at 100 points", route.reason)

    def test_incomplete_metadata_falls_back_to_manual_difficulty(self):
        task = replace(load_task(), difficulty=0.9)
        for incomplete in (replace(task, files=()), replace(task, allowed_paths=())):
            with self.subTest(task=incomplete):
                route = CodingTaskRouter()(incomplete)
                self.assertEqual((route.model, route.score), ("strong", 0.9))
                self.assertIn("using Task.difficulty", route.reason)

    def test_invalid_threshold_or_fallback_score_is_rejected(self):
        with self.assertRaises(ValueError):
            CodingTaskRouter(threshold=float("nan"))(load_task())
        with self.assertRaises(ValueError):
            CodingTaskRouter()(Task("No metadata", difficulty=1.1))

    def test_pagination_can_start_strong_and_pass_on_first_attempt(self):
        run = run_demo(threshold=0.25)

        self.assertEqual((run.route.model, run.route.score, run.route.threshold), ("strong", 0.25, 0.25))
        self.assertEqual(run.status, "passed")
        self.assertEqual([(a.role, a.decision) for a in run.attempts], [("strong", "accept")])

    def test_same_pagination_task_routes_fast_by_default_and_strong_at_threshold_025(self):
        default_run = run_demo()
        strong_run = run_demo(threshold=0.25)

        self.assertEqual(
            default_run.route,
            Route("fast", 0.25, 0.7, EXPECTED_PAGINATION_REASON),
        )
        self.assertEqual(default_run.status, "passed")
        self.assertEqual(
            [(a.role, a.decision) for a in default_run.attempts],
            [("fast", "retry"), ("fast", "escalate"), ("strong", "accept")],
        )

        self.assertEqual(
            strong_run.route,
            Route("strong", 0.25, 0.25, EXPECTED_PAGINATION_REASON),
        )
        self.assertEqual(strong_run.status, "passed")
        self.assertEqual(
            [(a.role, a.decision) for a in strong_run.attempts],
            [("strong", "accept")],
        )

        for cli_args, expected_route, expected_attempts in (
            (
                [],
                {
                    "model": "fast",
                    "score": 0.25,
                    "threshold": 0.7,
                    "reason": EXPECTED_PAGINATION_REASON,
                },
                [("fast", "retry"), ("fast", "escalate"), ("strong", "accept")],
            ),
            (
                ["--threshold", "0.25"],
                {
                    "model": "strong",
                    "score": 0.25,
                    "threshold": 0.25,
                    "reason": EXPECTED_PAGINATION_REASON,
                },
                [("strong", "accept")],
            ),
        ):
            with self.subTest(cli_args=cli_args):
                completed = subprocess.run(
                    [sys.executable, "-m", "examples.pagination.demo", *cli_args],
                    cwd=REPO_ROOT,
                    text=True,
                    encoding="utf-8",
                    capture_output=True,
                    check=False,
                    timeout=20,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                payload = json.loads(completed.stdout)
                self.assertEqual(payload["route"], expected_route)
                self.assertEqual(payload["status"], "passed")
                self.assertEqual(
                    [(a["role"], a["decision"]) for a in payload["attempts"]],
                    expected_attempts,
                )

        for invalid_threshold in ("-0.1", "1.1", "nan"):
            with self.subTest(invalid_threshold=invalid_threshold):
                completed = subprocess.run(
                    [sys.executable, "-m", "examples.pagination.demo", "--threshold", invalid_threshold],
                    cwd=REPO_ROOT,
                    text=True,
                    encoding="utf-8",
                    capture_output=True,
                    check=False,
                    timeout=10,
                )
                self.assertEqual(completed.returncode, 2)
                self.assertIn("--threshold must be between 0 and 1", completed.stderr)

    def test_threshold_boundaries_and_exact_100_point_reason(self):
        task = load_task()
        for threshold, expected_model in (
            (0.0, "strong"),
            (0.25, "strong"),
            (0.26, "fast"),
            (1.0, "fast"),
        ):
            with self.subTest(threshold=threshold):
                route = CodingTaskRouter(threshold=threshold)(task)
                self.assertEqual((route.model, route.score, route.threshold), (expected_model, 0.25, threshold))

        exact_100_task = replace(
            task,
            allowed_paths=("pagination.py", "a.py", "b.py"),
            files=(SourceFile("pagination.py", "pass\n" * 201),),
        )
        exact_100_route = CodingTaskRouter(threshold=1.0)(exact_100_task)
        self.assertEqual(
            exact_100_route,
            Route(
                "strong",
                1.0,
                1.0,
                "Base 25 + edit scope 50 (3 allowed paths) + source size 25 (201 source lines) = 100 points.",
            ),
        )
        self.assertNotIn("Capped at 100 points", exact_100_route.reason)

        empty_file_route = CodingTaskRouter()(replace(task, files=(SourceFile("pagination.py", ""),)))
        self.assertEqual((empty_file_route.model, empty_file_route.score), ("fast", 0.25))
        self.assertIn("(0 source lines)", empty_file_route.reason)

        unnormalized_paths_route = CodingTaskRouter()(
            replace(task, allowed_paths=("pagination.py", "./pagination.py"))
        )
        self.assertEqual((unnormalized_paths_route.model, unnormalized_paths_route.score), ("fast", 0.5))
        self.assertIn("(2 allowed paths)", unnormalized_paths_route.reason)

        ignored_difficulty_route = CodingTaskRouter()(replace(task, difficulty=1.5))
        self.assertEqual((ignored_difficulty_route.model, ignored_difficulty_route.score), ("fast", 0.25))
        self.assertEqual(ignored_difficulty_route.reason, EXPECTED_PAGINATION_REASON)

    def test_incomplete_metadata_fallback_flows_through_run_task(self):
        base_task = load_task()
        missing_variants = (
            ("missing_files", {"files": ()}),
            ("missing_allowed_paths", {"allowed_paths": ()}),
            ("missing_both", {"files": (), "allowed_paths": ()}),
        )
        for variant_name, overrides in missing_variants:
            for difficulty, expected_role in ((0.2, "fast"), (0.7, "strong"), (0.9, "strong")):
                with self.subTest(variant=variant_name, difficulty=difficulty):
                    incomplete = replace(base_task, difficulty=difficulty, **overrides)
                    fast = Mock(return_value=ModelReply("stub-fast", "patch"))
                    strong = Mock(return_value=ModelReply("stub-strong", "patch"))
                    verify = Mock(return_value=Check(True, "passed", "ok"))

                    run = run_task(
                        incomplete,
                        router=CodingTaskRouter(),
                        models={"fast": fast, "strong": strong},
                        verify=verify,
                    )

                    self.assertEqual(run.route, Route(expected_role, difficulty, 0.7, FALLBACK_REASON))
                    self.assertEqual(run.status, "passed")
                    self.assertEqual([(a.role, a.decision) for a in run.attempts], [(expected_role, "accept")])
                    if expected_role == "strong":
                        fast.assert_not_called()
                        strong.assert_called_once_with(incomplete, None)
                    else:
                        fast.assert_called_once_with(incomplete, None)
                        strong.assert_not_called()

    def test_threshold_router_and_invalid_inputs_boundaries(self):
        base_task = load_task()
        self.assertEqual(
            ThresholdRouter(0.7)(replace(base_task, difficulty=0.69)),
            Route("fast", 0.69, 0.7, None),
        )
        self.assertEqual(
            ThresholdRouter(0.7)(replace(base_task, difficulty=0.7)),
            Route("strong", 0.7, 0.7, None),
        )

        for bad_value in (-0.1, 1.1, float("nan")):
            with self.subTest(bad_value=bad_value):
                with self.assertRaises(ValueError):
                    CodingTaskRouter(threshold=bad_value)(base_task)
                with self.assertRaises(ValueError):
                    CodingTaskRouter()(Task("No metadata", difficulty=bad_value))
                with self.assertRaises(ValueError):
                    ThresholdRouter(bad_value)(base_task)
                with self.assertRaises(ValueError):
                    ThresholdRouter(0.7)(Task("Manual", difficulty=bad_value))


if __name__ == "__main__":
    unittest.main()
