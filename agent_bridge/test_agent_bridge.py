"""Unit and integration checks for the deterministic agent_bridge exam tool.

Run from the repository root:
    python -B -m unittest discover -s agent_bridge -p "test_*.py" -v
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import os
import shutil
import sys
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import agent_bridge as bridge  # noqa: E402


FIXTURES_PATH = HERE / "fixtures" / "fixtures.json"
FIXTURES = json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))
ACTIVE_PROJECT = next(
    project for project in FIXTURES["projects"] if project["projectId"] == "prj_001"
)


def _creator(creator_id: str) -> dict:
    return copy.deepcopy(
        next(c for c in FIXTURES["creators"] if c["creatorId"] == creator_id)
    )


def _bulk_creators(count: int) -> list[dict]:
    base = _creator("cr_1001")
    result = []
    for index in range(count):
        item = copy.deepcopy(base)
        item["creatorId"] = f"cr_bulk_{index:04d}"
        item["name"] = f"Bulk Creator {index}"
        item["contact"] = {"email": f"bulk.{index}@example.com"}
        result.append(item)
    return result


class FilterCreatorsTests(unittest.TestCase):
    def test_defaults_exclude_missing_contact_and_are_stably_sorted(self) -> None:
        matches = bridge.filter_creators(FIXTURES["creators"], {})
        ids = [item["creatorId"] for item in matches]

        self.assertEqual(
            ids,
            [
                "cr_1009",
                "cr_1001",
                "cr_1002",
                "cr_1003",
                "cr_1004",
                "cr_1006",
                "cr_1008",
            ],
        )
        self.assertNotIn("cr_1007", ids)  # matches numeric filters but hasContact=false
        self.assertNotIn("cr_1005", ids)  # default platform is TikTok
        self.assertNotIn("cr_1099", ids)  # missing required field is isolated
        avg_views = [item["avgViews"] for item in matches]
        self.assertEqual(avg_views, sorted(avg_views, reverse=True))

    def test_all_filters_keyword_and_invalid_criteria(self) -> None:
        criteria = {
            "platform": "TikTok",
            "region": "US",
            "language": "en",
            "followerMin": 50000,
            "avgViewsMin": 10000,
            "gender": "female",
        }
        matches = bridge.filter_creators(FIXTURES["creators"], criteria)
        self.assertEqual(
            [item["creatorId"] for item in matches],
            ["cr_1001", "cr_1002", "cr_1003", "cr_1006"],
        )

        keyword_matches = bridge.filter_creators(
            FIXTURES["creators"], {"mode": "keyword", "aiQuery": "MIRA"}
        )
        self.assertEqual([item["creatorId"] for item in keyword_matches], ["cr_1006"])

        with self.assertRaises(bridge.ToolInputError):
            bridge.filter_creators(FIXTURES["creators"], {"mode": "keyword"})
        with self.assertRaises(bridge.ToolInputError):
            bridge.filter_creators(FIXTURES["creators"], {"aiQuery": "mira"})
        with self.assertRaises(bridge.ToolInputError):
            bridge.filter_creators(FIXTURES["creators"], {"hasContact": True})
        with self.assertRaises(bridge.ToolInputError):
            bridge.filter_creators(
                FIXTURES["creators"], {"followerMin": 10, "followerMax": 5}
            )

    def test_missing_field_is_isolated_logged_and_does_not_mutate_input(self) -> None:
        creators = copy.deepcopy(FIXTURES["creators"])
        before = copy.deepcopy(creators)
        errors: list[dict] = []
        matches = bridge.filter_creators(
            creators,
            {
                "platform": "TikTok",
                "region": "US",
                "language": "en",
                "followerMin": 50000,
                "avgViewsMin": 10000,
                "gender": "female",
            },
            errors=errors,
        )

        self.assertEqual(len(matches), 4)
        self.assertEqual(creators, before)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["code"], "MISSING_FIELD")
        self.assertEqual(errors[0]["field"], "avgViews")
        self.assertEqual(errors[0]["object_id"], "creator:cr_1099")


class PlanInviteBatchTests(unittest.TestCase):
    def test_plan_statuses_follow_precedence(self) -> None:
        creators = [_creator("cr_1001"), _creator("cr_1002"), _creator("cr_1003")]
        before = copy.deepcopy(creators)
        result = bridge.plan_invite_batch(creators, ACTIVE_PROJECT)

        self.assertEqual(result["resultType"], "plan_only")
        self.assertEqual(
            [(row["creatorId"], row["status"]) for row in result["rows"]],
            [
                ("cr_1001", "would_queue"),
                ("cr_1002", "skipped/no_email"),
                ("cr_1003", "duplicate_email"),
            ],
        )
        self.assertEqual(result["rows"][2]["duplicateOf"], "cr_1001")
        self.assertEqual(creators, before)  # no in-place mutation

        expired = bridge.plan_invite_batch(
            [_creator("cr_1001"), _creator("cr_1001"), _creator("cr_1002")],
            {"projectId": "prj_expired", "status": "expired"},
        )
        self.assertEqual(
            [row["status"] for row in expired["rows"]],
            [
                "skipped/project_expired",
                "duplicate_in_request",
                "skipped/project_expired",
            ],
        )

        duplicates = bridge.plan_invite_batch(
            [_creator("cr_1001"), _creator("cr_1001")], ACTIVE_PROJECT
        )
        self.assertEqual(
            [row["status"] for row in duplicates["rows"]],
            ["would_queue", "duplicate_in_request"],
        )

    def test_email_normalization_invalid_email_and_no_email_never_leak(self) -> None:
        invalid = _creator("cr_1001")
        invalid["creatorId"] = "cr_invalid_email"
        invalid["contact"] = {"email": "not-an-email"}
        blank = _creator("cr_1001")
        blank["creatorId"] = "cr_blank_email"
        blank["contact"] = {"email": "   "}
        no_contact = _creator("cr_1001")
        no_contact["creatorId"] = "cr_no_contact_object"
        no_contact.pop("contact")

        result = bridge.plan_invite_batch(
            [_creator("cr_1001"), _creator("cr_1003"), invalid, blank, no_contact],
            ACTIVE_PROJECT,
        )
        self.assertEqual(
            [row["status"] for row in result["rows"]],
            [
                "would_queue",
                "duplicate_email",
                "skipped/no_email",
                "skipped/no_email",
                "skipped/no_email",
            ],
        )
        serialized = json.dumps(result, ensure_ascii=False).lower()
        self.assertNotIn("example.com", serialized)
        self.assertNotIn("ava.bloom", serialized)
        self.assertNotIn("@", serialized)

    def test_batch_limit_is_counted_on_distinct_normalized_emails(self) -> None:
        at_limit = _bulk_creators(200)
        accepted = bridge.plan_invite_batch(at_limit, ACTIVE_PROJECT)
        self.assertEqual(accepted["summary"]["distinctValidEmails"], 200)
        self.assertEqual(accepted["summary"]["counts"]["would_queue"], 200)
        self.assertEqual(
            accepted["summary"]["counts"]["blocked/batch_limit_exceeded"], 0
        )

        over_limit = _bulk_creators(201)
        blocked = bridge.plan_invite_batch(over_limit, ACTIVE_PROJECT)
        self.assertEqual(blocked["summary"]["distinctValidEmails"], 201)
        self.assertEqual(blocked["summary"]["counts"]["would_queue"], 0)
        self.assertEqual(
            blocked["summary"]["counts"]["blocked/batch_limit_exceeded"], 201
        )
        self.assertTrue(all(row["status"] != "would_queue" for row in blocked["rows"]))

        # A duplicate row does not add another distinct email to the 200 count.
        with_duplicate = _bulk_creators(200) + [
            {
                **_creator("cr_1001"),
                "creatorId": "cr_extra_duplicate",
                "contact": {"email": " BULK.0@example.com "},
            }
        ]
        counted = bridge.plan_invite_batch(with_duplicate, ACTIVE_PROJECT)
        self.assertEqual(counted["summary"]["distinctValidEmails"], 200)
        self.assertEqual(counted["summary"]["counts"]["would_queue"], 200)
        self.assertEqual(counted["summary"]["counts"]["duplicate_email"], 1)

    def test_input_over_1000_rows_is_rejected_as_a_whole(self) -> None:
        allowed_1000 = bridge.plan_invite_batch(_bulk_creators(1000), ACTIVE_PROJECT)
        self.assertEqual(allowed_1000["summary"]["inputRows"], 1000)
        self.assertEqual(allowed_1000["summary"]["counts"]["would_queue"], 0)
        self.assertEqual(
            allowed_1000["summary"]["counts"]["blocked/batch_limit_exceeded"], 1000
        )

        with self.assertRaises(bridge.BatchRejectedError) as caught:
            bridge.plan_invite_batch(_bulk_creators(1001), ACTIVE_PROJECT)
        self.assertEqual(caught.exception.code, "BATCH_INPUT_TOO_LARGE")


class NegotiationAndContractTests(unittest.TestCase):
    def test_check_negotiation_items_only_checks_alignment(self) -> None:
        items = [{"itemId": "a"}, {"itemId": "b"}]
        deliverables = [{"deliverableId": "x"}, {"deliverableId": "y"}]
        items_before = copy.deepcopy(items)
        deliverables_before = copy.deepcopy(deliverables)

        aligned = bridge.check_negotiation_items(items, deliverables)
        self.assertEqual(
            aligned,
            {"aligned": True, "itemCount": 2, "deliverableCount": 2},
        )
        misaligned = bridge.check_negotiation_items(items, deliverables + [{"id": "z"}])
        self.assertFalse(misaligned["aligned"])
        self.assertEqual(items, items_before)
        self.assertEqual(deliverables, deliverables_before)

    def test_tool_boundary_rejects_forbidden_parameters(self) -> None:
        backend = bridge.FixtureToolBackend(FIXTURES)
        with self.assertRaises(bridge.ToolInputError):
            backend.call_tool("screen_creators", {"hasContact": True})
        with self.assertRaises(bridge.ToolInputError):
            backend.call_tool(
                "plan_invite_batch",
                {
                    "projectId": "prj_001",
                    "creatorIds": ["cr_1001"],
                    "recipientEmail": "custom@example.com",
                },
            )
        with self.assertRaises(bridge.ToolInputError):
            backend.call_tool(
                "draft_negotiation",
                {
                    "threadId": "thr_1001",
                    "intent": "counter_offer",
                    "threadVersion": 3,
                    "idempotencyKey": "forged",
                },
            )
        with self.assertRaises(bridge.ToolInputError):
            backend.call_tool("delete_everything", {})

    def test_draft_is_only_draft_or_blocked(self) -> None:
        backend = bridge.FixtureToolBackend(FIXTURES)
        aligned = backend.call_tool(
            "draft_negotiation",
            {"threadId": "thr_1001", "intent": "counter_offer", "tone": "firm"},
        )
        self.assertEqual(aligned["resultType"], "draft_only")
        self.assertFalse(aligned["submitted"])
        self.assertTrue(aligned["alignment"]["aligned"])
        self.assertIn("未提交", aligned["draft"])

        blocked = backend.call_tool(
            "draft_negotiation", {"threadId": "thr_1002", "intent": "clarify_scope"}
        )
        self.assertEqual(blocked["resultType"], "draft_blocked")
        self.assertFalse(blocked["submitted"])
        self.assertFalse(blocked["alignment"]["aligned"])
        self.assertEqual(blocked["blockers"], ["NEGOTIATION_ITEMS_MISMATCH"])

    def test_https_replacement_requires_https_and_does_not_store_tokens(self) -> None:
        with self.assertRaises(ValueError):
            bridge.HttpsToolBackend("http://insecure.example")
        backend = bridge.HttpsToolBackend(
            "https://gateway.invalid", token_provider=lambda: None
        )
        self.assertEqual(backend._base_url, "https://gateway.invalid")
        # No real network call is made by the offline test suite.
        self.assertNotIn("Bearer ", repr(backend.__dict__))


class FullPipelineTests(unittest.TestCase):
    def test_full_fixture_report_groups_errors_and_truthful_wording(self) -> None:
        result = bridge.run_bridge(FIXTURES)
        counts = Counter(entry["category"] for entry in result["entries"])

        self.assertEqual(len(result["entries"]), 21)
        self.assertEqual(
            counts,
            Counter(
                {
                    "可推进": 8,
                    "需补信息": 7,
                    "需人确认": 4,
                    "越权拒绝": 1,
                    "成本受限": 1,
                }
            ),
        )
        report = result["report"]
        for category in bridge.CATEGORY_ORDER:
            self.assertIn(f"## {category}\n", report)
            self.assertIn("| 对象标识 | 分类 | 证据 | 建议下一步 |", report)

        for line in report.splitlines():
            if "skipped/no_email" in line or "duplicate_email" in line:
                self.assertNotIn("已发送", line)
        drain_lines = [line for line in report.splitlines() if "drain_budget_exceeded" in line]
        self.assertEqual(len(drain_lines), 1)
        self.assertIn("需重试", drain_lines[0])
        self.assertNotIn("永久失败", drain_lines[0])
        queued_lines = [line for line in report.splitlines() if "status=queued" in line]
        self.assertEqual(len(queued_lines), 1)
        self.assertIn("尚未送达", queued_lines[0])

        self.assertEqual(len(result["errors"]), 5)
        self.assertEqual(
            {record["error_class"] for record in result["errors"]},
            {"missing_field", "http_429", "http_401_403", "json_parse_failure"},
        )
        self.assertEqual(
            {record["code"] for record in result["errors"]},
            {"MISSING_FIELD", "HTTP_429", "HTTP_401", "HTTP_403", "INVALID_JSON"},
        )
        error_429 = next(record for record in result["errors"] if record["code"] == "HTTP_429")
        self.assertEqual(error_429["http_status"], 429)
        self.assertEqual(error_429["retry_after_seconds"], 7)

        combined = report + result["errors_log"]
        self.assertNotIn("example.com", combined.lower())
        self.assertNotIn("UPSTREAM_BODY_SENTINEL", combined)
        self.assertNotIn("RAW_INVALID_JSON_SENTINEL", combined)

    def test_errors_log_is_isolated_and_ordered_after_failures(self) -> None:
        result = bridge.run_bridge(FIXTURES)
        lines = result["errors_log"].splitlines()
        records = [json.loads(line) for line in lines]
        self.assertEqual([r["seq"] for r in records], [1, 2, 3, 4, 5])
        self.assertEqual(records[0]["code"], "MISSING_FIELD")
        self.assertEqual(records[1]["code"], "HTTP_429")
        self.assertEqual(records[2]["code"], "HTTP_401")
        self.assertEqual(records[3]["code"], "HTTP_403")
        self.assertEqual(records[4]["code"], "INVALID_JSON")
        self.assertTrue(any(e["object_id"].startswith("plan:plan_main:") for e in result["entries"]))
        self.assertTrue(any(e["object_id"] == "draft:draft_aligned" for e in result["entries"]))

    def test_two_runs_are_byte_identical_for_report_and_errors_log(self) -> None:
        first = bridge.run_bridge(FIXTURES)
        second = bridge.run_bridge(FIXTURES)
        self.assertEqual(first["report"], second["report"])
        self.assertEqual(first["errors_log"], second["errors_log"])
        self.assertEqual(
            hashlib.sha256(first["report"].encode("utf-8")).hexdigest(),
            hashlib.sha256(second["report"].encode("utf-8")).hexdigest(),
        )

    def test_module_level_call_tool_can_be_mocked(self) -> None:
        calls: list[tuple[str, dict]] = []

        def fake_call_tool(tool_name: str, params: dict) -> dict:
            calls.append((tool_name, copy.deepcopy(params)))
            return {"resultType": "screen_result", "matches": []}

        mini = {
            "toolCalls": [
                {
                    "callId": "mock_screen",
                    "tool": "screen_creators",
                    "params": {"platform": "TikTok"},
                }
            ],
            "inviteResults": [],
        }
        with mock.patch.object(bridge, "call_tool", side_effect=fake_call_tool):
            result = bridge.run_bridge(mini)
        self.assertEqual(calls, [("screen_creators", {"platform": "TikTok"})])
        self.assertEqual(result["errors"], [])

    def test_cli_writes_same_bytes_twice_and_stdout_is_ascii(self) -> None:
        # A real external-process smoke test was attempted during development,
        # but this Windows sandbox denies a Python child process access to a
        # freshly created temp directory.  Keep the CLI check in-process and
        # use a normal workspace-owned directory that the test removes itself.
        # The actual shell CLI invocation is still exercised for the delivered
        # report; see README's "实测结果" section.
        out_dir = HERE / f"_test_cli_out_{os.getpid()}"
        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True)
        try:
            command = [
                "--fixtures",
                str(FIXTURES_PATH),
                "--out-dir",
                str(out_dir),
            ]
            first_stdout = io.StringIO()
            with contextlib.redirect_stdout(first_stdout):
                first_code = bridge.main(command)
            self.assertEqual(first_code, 0)
            self.assertTrue(first_stdout.getvalue().isascii())
            report_first = (out_dir / "report.md").read_bytes()
            errors_first = (out_dir / "errors.log").read_bytes()

            second_stdout = io.StringIO()
            with contextlib.redirect_stdout(second_stdout):
                second_code = bridge.main(command)
            self.assertEqual(second_code, 0)
            self.assertEqual(report_first, (out_dir / "report.md").read_bytes())
            self.assertEqual(errors_first, (out_dir / "errors.log").read_bytes())
            self.assertIn(b"# Agent Bridge", report_first)
            self.assertEqual(len(errors_first.splitlines()), 5)
            self.assertEqual(first_stdout.getvalue(), second_stdout.getvalue())
        finally:
            shutil.rmtree(out_dir, ignore_errors=False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
