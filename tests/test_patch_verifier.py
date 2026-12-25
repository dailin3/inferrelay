from dataclasses import replace
from difflib import unified_diff
from functools import partial
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock

from examples.pagination.demo import (
    FIXTURE, load_task, pagination_verifier, run_pagination_checks,
)
from hybrid_inference.contracts import Feedback, ModelReply, SourceFile
from hybrid_inference.core import CodingTaskRouter, run_task
from hybrid_inference.verifier import GitPatchVerifier


def edit(path: str, original: str, updated: str) -> str:
    return "".join(unified_diff(
        original.splitlines(keepends=True), updated.splitlines(keepends=True),
        fromfile=f"a/{path}", tofile=f"b/{path}",
    ))


class PatchVerifierTests(unittest.TestCase):
    def setUp(self):
        self.task = load_task()
        self.original = self.task.files[0].text
        self.partial_patch = (FIXTURE / "partial.patch").read_text(encoding="utf-8")
        self.complete_patch = (FIXTURE / "complete.patch").read_text(encoding="utf-8")
        self.alternative_patch = edit(
            "pagination.py", self.original,
            "def paginate(items: list, page: int, page_size: int) -> list:\n"
            "    if min(page, page_size) <= 0:\n"
            '        raise ValueError("page and page_size must be positive")\n'
            "    return items[(page - 1) * page_size : page * page_size]\n",
        )

    def test_checks_actual_patches_against_a_fresh_baseline(self):
        first_failure = pagination_verifier(self.task, self.partial_patch)
        self.assertEqual(first_failure.kind, "test_failed")
        self.assertEqual(first_failure.code, "test_failed:test_invalid_page,test_invalid_page_size")
        self.assertTrue(pagination_verifier(self.task, self.complete_patch).passed)
        self.assertNotEqual(self.alternative_patch, self.complete_patch)
        self.assertTrue(pagination_verifier(self.task, self.alternative_patch).passed)
        self.assertEqual(pagination_verifier(self.task, self.partial_patch), first_failure)
        self.assertEqual(self.task.files[0].text, self.original)

    def test_bad_format_and_wrong_baseline_do_not_run_checks(self):
        runner = Mock()
        verifier = GitPatchVerifier({"pagination_unit_tests": runner})
        for candidate in ("plain text", edit("pagination.py", "other version\n", "edit\n")):
            with self.subTest(candidate=candidate):
                result = verifier(self.task, candidate)
                self.assertFalse(result.passed)
                self.assertEqual(result.kind, "candidate_error")
                self.assertEqual(result.code, "patch_apply_failed")
        runner.assert_not_called()

    def test_changes_outside_allowed_paths_are_rejected_before_checks(self):
        runner = Mock()
        verifier = GitPatchVerifier({"pagination_unit_tests": runner})
        task = replace(self.task, files=self.task.files + (SourceFile("helper.py", "value = 1\n"),))
        candidate = self.complete_patch + edit("helper.py", "value = 1\n", "value = 2\n")

        result = verifier(task, candidate)

        self.assertEqual((result.kind, result.code), ("candidate_error", "patch_out_of_scope"))
        runner.assert_not_called()

    def test_candidate_import_errors_are_test_failures(self):
        candidate = edit("pagination.py", self.original, "def paginate(:\n    pass\n")

        result = pagination_verifier(self.task, candidate)

        self.assertFalse(result.passed)
        self.assertEqual(result.kind, "test_failed")
        self.assertIn("test_first_page", result.code)

    def test_environment_failure_is_recorded_and_stops_without_calling_strong(self):
        verifier = GitPatchVerifier({
            "pagination_unit_tests": Mock(side_effect=OSError("runner unavailable")),
        })
        fast = Mock(return_value=ModelReply("demo-fast", self.complete_patch))
        strong = Mock()
        unconfigured = GitPatchVerifier({})

        result = unconfigured(self.task, self.complete_patch)
        self.assertEqual((result.kind, result.code), ("environment_error", "checks_not_configured"))

        run = run_task(
            self.task, router=CodingTaskRouter(), models={"fast": fast, "strong": strong},
            verify=partial(verifier, self.task),
        )

        self.assertEqual(run.status, "verification_error")
        self.assertEqual(run.attempts[0].decision, "stop")
        self.assertEqual(run.attempts[0].check.kind, "environment_error")
        strong.assert_not_called()

    def test_verified_failure_reaches_retries_and_strong_model(self):
        fast = Mock(return_value=ModelReply("demo-fast", self.partial_patch))
        strong = Mock(return_value=ModelReply("demo-strong", self.alternative_patch))
        run = run_task(
            self.task, router=CodingTaskRouter(), models={"fast": fast, "strong": strong},
            verify=partial(pagination_verifier, self.task),
        )

        self.assertEqual(run.status, "passed")
        self.assertEqual([attempt.decision for attempt in run.attempts], ["retry", "escalate", "accept"])
        self.assertEqual(fast.call_args_list[0].args, (self.task, None))
        self.assertEqual(fast.call_args_list[1].args, (
            self.task, Feedback(self.partial_patch, run.attempts[0].check),
        ))
        strong.assert_called_once_with(self.task, Feedback(self.partial_patch, run.attempts[1].check))
        self.assertEqual(run.output, self.alternative_patch)

    def test_partial_patch_repeats_from_clean_baseline_without_caching(self):
        sources_seen = []

        def recording_checks(workspace: Path):
            sources_seen.append((workspace / "pagination.py").read_text(encoding="utf-8"))
            return run_pagination_checks(workspace)

        runner = Mock(side_effect=recording_checks)
        verifier = GitPatchVerifier({"pagination_unit_tests": runner})

        sequence = [
            verifier(self.task, candidate)
            for candidate in (
                self.partial_patch, self.complete_patch, self.alternative_patch,
                self.partial_patch, self.partial_patch,
            )
        ]
        partial_checks = [sequence[0], sequence[3], sequence[4]]

        self.assertTrue(all(check == partial_checks[0] for check in partial_checks))
        self.assertEqual(
            (partial_checks[0].kind, partial_checks[0].code),
            ("test_failed", "test_failed:test_invalid_page,test_invalid_page_size"),
        )
        self.assertEqual(
            (sequence[1].passed, sequence[1].code, sequence[2].passed, sequence[2].code),
            (True, "passed", True, "passed"),
        )
        self.assertEqual(len(set(sources_seen)), 3)
        self.assertEqual(sources_seen[0], sources_seen[3])
        self.assertEqual(sources_seen[0], sources_seen[4])
        self.assertNotEqual(sources_seen[0], self.original)
        self.assertEqual(runner.call_count, 5)
        self.assertEqual(self.task.files[0].text, self.original)

    def test_empty_unterminated_and_non_regular_edits_are_candidate_errors(self):
        runner = Mock(return_value=[])
        verifier = GitPatchVerifier({"pagination_unit_tests": runner})
        delete_patch = (
            "diff --git a/pagination.py b/pagination.py\n"
            "deleted file mode 100644\n"
            "--- a/pagination.py\n"
            "+++ /dev/null\n"
            f"@@ -1,{len(self.original.splitlines())} +0,0 @@\n"
            + "".join("-" + line for line in self.original.splitlines(keepends=True))
        )
        mode_patch = (
            "diff --git a/pagination.py b/pagination.py\n"
            "old mode 100644\n"
            "new mode 100755\n"
        )

        for candidate, expected_code in (
            ("", "patch_apply_failed"),
            (self.complete_patch.rstrip("\n"), "patch_apply_failed"),
            (delete_patch, "unsupported_patch_change"),
            (mode_patch, "unsupported_patch_change"),
        ):
            with self.subTest(code=expected_code, candidate=candidate[:40]):
                result = verifier(self.task, candidate)
                self.assertFalse(result.passed)
                self.assertEqual((result.kind, result.code), ("candidate_error", expected_code))
        runner.assert_not_called()

    def test_runner_exceptions_return_environment_error_and_stop(self):
        for error in (OSError("runner unavailable"), subprocess.TimeoutExpired(["python"], 10)):
            with self.subTest(error=type(error).__name__):
                runner = Mock(side_effect=error)
                verifier = GitPatchVerifier({"pagination_unit_tests": runner})

                check = verifier(self.task, self.complete_patch)
                self.assertFalse(check.passed)
                self.assertEqual(
                    (check.kind, check.code), ("environment_error", "verifier_execution_error"),
                )
                self.assertIn(type(error).__name__, check.summary)

                fast = Mock(return_value=ModelReply("demo-fast", self.complete_patch))
                strong = Mock()
                run = run_task(
                    self.task, router=CodingTaskRouter(),
                    models={"fast": fast, "strong": strong}, verify=partial(verifier, self.task),
                )
                self.assertEqual(run.status, "verification_error")
                self.assertIsNone(run.output)
                self.assertEqual(len(run.attempts), 1)
                self.assertEqual(
                    (run.attempts[0].decision, run.attempts[0].reason),
                    ("stop", "verification_environment_error"),
                )
                self.assertEqual(run.attempts[0].check.code, "verifier_execution_error")
                runner.assert_called()
                strong.assert_not_called()
