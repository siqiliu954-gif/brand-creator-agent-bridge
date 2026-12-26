#!/usr/bin/env python3
"""Local, deterministic Agent bridge for the brand-creator collaboration exam.

The command reads synthetic fixtures, calls tools through the replaceable
``call_tool(tool_name, params)`` boundary, and renders a category-grouped
report plus an isolated error log.  No live invitation is sent and no
negotiation/tracking write is implemented here.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib import error as urlerror
from urllib import request as urlrequest


CATEGORY_ORDER = ("可推进", "需补信息", "需人确认", "越权拒绝", "成本受限")
TOOL_NAMES = ("screen_creators", "plan_invite_batch", "draft_negotiation")

DEFAULT_CRITERIA = {
    "platform": "TikTok",
    "region": "Global",
    "language": "all",
    "mode": "pro",
}

ALLOWED_SCREEN_FIELDS = frozenset(
    {
        "platform",
        "region",
        "language",
        "skinTone",
        "followerMin",
        "followerMax",
        "avgViewsMin",
        "avgViewsMax",
        "gender",
        "mode",
        "aiQuery",
    }
)
ALLOWED_PLAN_FIELDS = frozenset({"projectId", "creatorIds"})
ALLOWED_DRAFT_FIELDS = frozenset({"threadId", "intent", "targetPrice", "tone"})

DRAFT_INTENTS = frozenset(
    {
        "clarify_scope",
        "counter_offer",
        "recommend_accept",
        "recommend_decline",
        "follow_up",
    }
)
DRAFT_TONES = frozenset({"balanced", "friendly", "firm"})

CREATOR_REQUIRED_FIELDS = (
    "creatorId",
    "name",
    "platform",
    "region",
    "language",
    "skinTone",
    "followerCount",
    "avgViews",
    "gender",
    "hasContact",
)
ALLOWED_GENDERS = frozenset({"any", "female", "male", "other"})

BATCH_LIMIT = 200
MAX_INPUT_ROWS = 1000
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")

PLAN_STATUS_ORDER = (
    "would_queue",
    "skipped/no_email",
    "skipped/project_expired",
    "duplicate_in_request",
    "duplicate_email",
    "blocked/batch_limit_exceeded",
    "failed/validation_missing_field",
)

INTENT_LABELS = {
    "clarify_scope": "澄清交付范围",
    "counter_offer": "还价建议",
    "recommend_accept": "接受建议（仅草稿）",
    "recommend_decline": "拒绝建议（仅草稿）",
    "follow_up": "跟进",
}
TONE_LABELS = {"balanced": "平衡", "friendly": "友好", "firm": "坚定"}
CATEGORY_KEYS = {
    "可推进": "can_advance",
    "需补信息": "need_info",
    "需人确认": "needs_human_confirmation",
    "越权拒绝": "refused",
    "成本受限": "cost_limited",
}


# ---------------------------------------------------------------------------
# Errors and tool boundary
# ---------------------------------------------------------------------------


class BridgeError(Exception):
    """Base class for errors raised by the local bridge."""


class ToolInputError(BridgeError):
    """The caller supplied a forbidden or malformed tool argument."""


class BatchRejectedError(ToolInputError):
    """The whole invitation-plan request is rejected before any row is planned."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class InvalidJsonError(BridgeError):
    """A tool response was not valid JSON.  The raw response is never retained."""


class HttpToolError(BridgeError):
    """An upstream HTTP error, reduced to its numeric status and safe wait hint."""

    def __init__(self, http_status: int, retry_after_seconds: int | None = None) -> None:
        super().__init__(f"HTTP {http_status}")
        self.http_status = int(http_status)
        self.retry_after_seconds = retry_after_seconds


class ToolTransportError(BridgeError):
    """A live HTTPS call failed below the HTTP status layer."""


_ACTIVE_TOOL_HANDLER: Callable[[str, dict[str, Any]], Any] | None = None


@contextmanager
def use_tool_handler(
    handler: Callable[[str, dict[str, Any]], Any],
) -> Iterator[None]:
    """Temporarily bind the implementation behind the mockable ``call_tool``."""

    global _ACTIVE_TOOL_HANDLER
    previous = _ACTIVE_TOOL_HANDLER
    _ACTIVE_TOOL_HANDLER = handler
    try:
        yield
    finally:
        _ACTIVE_TOOL_HANDLER = previous


def call_tool(tool_name: str, params: dict[str, Any]) -> Any:
    """The single replaceable tool-call seam used by ``run_bridge``.

    Tests can monkeypatch this module-level function.  In fixture mode the
    CLI binds :class:`FixtureToolBackend` through ``use_tool_handler``; a
    platform deployment can instead bind :class:`HttpsToolBackend`.
    """

    handler = _ACTIVE_TOOL_HANDLER
    if handler is None:
        raise RuntimeError(
            "No tool handler is configured; use use_tool_handler(...) "
            "or monkeypatch agent_bridge.call_tool"
        )
    return handler(tool_name, params)


# ---------------------------------------------------------------------------
# Pure domain functions
# ---------------------------------------------------------------------------


def _effective_criteria(criteria: dict[str, Any] | None) -> dict[str, Any]:
    if criteria is None:
        criteria = {}
    if not isinstance(criteria, dict):
        raise ToolInputError("screen_creators params must be an object")
    unknown = sorted(set(criteria) - ALLOWED_SCREEN_FIELDS)
    if unknown:
        raise ToolInputError(
            "screen_creators rejects unknown or forbidden parameter(s): "
            + ", ".join(unknown)
        )

    effective = copy.deepcopy(DEFAULT_CRITERIA)
    effective.update(copy.deepcopy(criteria))

    for key in ("platform", "region", "language"):
        value = effective.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ToolInputError(f"{key} must be a non-empty string")

    mode = effective.get("mode")
    if mode not in ("pro", "keyword"):
        raise ToolInputError("mode must be pro or keyword")
    if mode == "keyword":
        query = effective.get("aiQuery")
        if not isinstance(query, str) or not query.strip():
            raise ToolInputError("mode=keyword requires a non-empty aiQuery")
        if len(query) > 100:
            raise ToolInputError("aiQuery must be at most 100 characters")
    elif "aiQuery" in criteria:
        raise ToolInputError("aiQuery is only allowed when mode=keyword")

    for key in ("followerMin", "followerMax", "avgViewsMin", "avgViewsMax"):
        if key in effective:
            value = effective[key]
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 0
                or value > 1_000_000_000
            ):
                raise ToolInputError(f"{key} must be an integer in [0, 1000000000]")
    if (
        "followerMin" in effective
        and "followerMax" in effective
        and effective["followerMin"] > effective["followerMax"]
    ):
        raise ToolInputError("followerMin must not exceed followerMax")
    if (
        "avgViewsMin" in effective
        and "avgViewsMax" in effective
        and effective["avgViewsMin"] > effective["avgViewsMax"]
    ):
        raise ToolInputError("avgViewsMin must not exceed avgViewsMax")

    if "gender" in effective and effective["gender"] not in ALLOWED_GENDERS:
        raise ToolInputError("gender is not in the platform dictionary")
    if "skinTone" in effective and (
        not isinstance(effective["skinTone"], str) or not effective["skinTone"].strip()
    ):
        raise ToolInputError("skinTone must be a non-empty dictionary value")

    return effective


def _missing_creator_fields(creator: Any) -> list[str]:
    if not isinstance(creator, dict):
        return ["creatorId"]
    return [
        field
        for field in CREATOR_REQUIRED_FIELDS
        if field not in creator or creator[field] is None
    ]


def filter_creators(
    creators: list[dict[str, Any]],
    criteria: dict[str, Any],
    *,
    errors: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Filter creators as a read-only operation and return a stable ordering.

    The default criteria come from ``DEFAULT_CRITERIA``.  A creator must have
    ``hasContact is True``; missing required fields isolate only that row and
    may be recorded through the optional ``errors`` sink.  Results are sorted
    by ``avgViews`` descending, then ``creatorId`` ascending, then input order.
    The input list and its records are not modified.
    """

    if not isinstance(creators, list):
        raise ToolInputError("creators must be a list")
    effective = _effective_criteria(criteria)
    matched: list[tuple[int, str, int, dict[str, Any]]] = []

    for index, creator in enumerate(creators):
        missing = _missing_creator_fields(creator)
        if missing:
            creator_id = (
                creator.get("creatorId", f"index_{index}")
                if isinstance(creator, dict)
                else f"index_{index}"
            )
            if errors is not None:
                errors.append(
                    _error_record(
                        error_class="missing_field",
                        code="MISSING_FIELD",
                        tool="screen_creators",
                        object_id=f"creator:{creator_id}",
                        field=missing[0],
                        safe_message="Required creator field is missing; row isolated.",
                    )
                )
            continue

        if creator.get("hasContact") is not True:
            continue

        if str(creator["platform"]).casefold() != str(effective["platform"]).casefold():
            continue
        if str(effective["region"]).casefold() != "global" and str(
            creator["region"]
        ).casefold() != str(effective["region"]).casefold():
            continue
        if str(effective["language"]).casefold() != "all" and str(
            creator["language"]
        ).casefold() != str(effective["language"]).casefold():
            continue

        if "skinTone" in effective and str(creator["skinTone"]).casefold() != str(
            effective["skinTone"]
        ).casefold():
            continue
        if (
            "gender" in effective
            and str(effective["gender"]).casefold() != "any"
            and str(creator["gender"]).casefold()
            != str(effective["gender"]).casefold()
        ):
            continue

        if (
            "followerMin" in effective
            and creator["followerCount"] < effective["followerMin"]
        ):
            continue
        if (
            "followerMax" in effective
            and creator["followerCount"] > effective["followerMax"]
        ):
            continue
        if "avgViewsMin" in effective and creator["avgViews"] < effective["avgViewsMin"]:
            continue
        if "avgViewsMax" in effective and creator["avgViews"] > effective["avgViewsMax"]:
            continue

        if effective["mode"] == "keyword":
            query = str(effective["aiQuery"]).strip().casefold()
            if query not in str(creator["name"]).casefold():
                continue

        matched.append(
            (
                -int(creator["avgViews"]),
                str(creator["creatorId"]),
                index,
                creator,
            )
        )

    matched.sort(key=lambda item: (item[0], item[1], item[2]))
    return [copy.deepcopy(item[3]) for item in matched]


def _normalized_official_email(creator: dict[str, Any]) -> str | None:
    contact = creator.get("contact")
    if not isinstance(contact, dict):
        return None
    email = contact.get("email")
    if not isinstance(email, str):
        return None
    normalized = email.strip().lower()
    if not normalized or len(normalized) > 254 or EMAIL_RE.fullmatch(normalized) is None:
        return None
    return normalized


def plan_invite_batch(
    creators: list[dict[str, Any]],
    project: dict[str, Any],
    *,
    errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return a per-row invitation plan without sending or mutating anything.

    Only the server-side official contact in each creator record is considered.
    Emails are normalized only in memory for duplicate detection and are never
    copied into the returned rows.  The canonical precedence is:

    missing creatorId -> duplicate creatorId -> expired project -> no valid
    email -> duplicate normalized email -> 200-email batch cap -> would_queue.
    """

    if not isinstance(creators, list):
        raise ToolInputError("creators must be a list")
    if len(creators) > MAX_INPUT_ROWS:
        raise BatchRejectedError(
            "BATCH_INPUT_TOO_LARGE",
            "Invitation-plan input exceeds 1000 rows and was rejected as a whole.",
        )
    if not isinstance(project, dict):
        raise ToolInputError("project must be an object")
    project_status = project.get("status")
    if project_status not in ("active", "expired"):
        raise ToolInputError("project.status must be active or expired")
    project_id = str(project.get("projectId", ""))

    seen_creator_ids: set[str] = set()
    first_creator_by_email: dict[str, str] = {}
    rows: list[dict[str, Any]] = []

    for index, creator in enumerate(creators):
        if not isinstance(creator, dict):
            object_id = f"creator:index_{index}"
            if errors is not None:
                errors.append(
                    _error_record(
                        error_class="missing_field",
                        code="MISSING_FIELD",
                        tool="plan_invite_batch",
                        object_id=object_id,
                        field="creatorId",
                        safe_message="Required creator field is missing; row isolated.",
                    )
                )
            rows.append(
                {
                    "creatorId": f"index_{index}",
                    "status": "failed/validation_missing_field",
                }
            )
            continue

        creator_id_value = creator.get("creatorId")
        if not isinstance(creator_id_value, str) or not creator_id_value:
            object_id = f"creator:index_{index}"
            if errors is not None:
                errors.append(
                    _error_record(
                        error_class="missing_field",
                        code="MISSING_FIELD",
                        tool="plan_invite_batch",
                        object_id=object_id,
                        field="creatorId",
                        safe_message="Required creator field is missing; row isolated.",
                    )
                )
            rows.append(
                {
                    "creatorId": f"index_{index}",
                    "status": "failed/validation_missing_field",
                }
            )
            continue

        creator_id = str(creator_id_value)
        if creator_id in seen_creator_ids:
            rows.append({"creatorId": creator_id, "status": "duplicate_in_request"})
            continue
        seen_creator_ids.add(creator_id)

        if project_status == "expired":
            rows.append(
                {"creatorId": creator_id, "status": "skipped/project_expired"}
            )
            continue

        normalized_email = _normalized_official_email(creator)
        if normalized_email is None:
            rows.append({"creatorId": creator_id, "status": "skipped/no_email"})
            continue

        previous_creator = first_creator_by_email.get(normalized_email)
        if previous_creator is not None:
            rows.append(
                {
                    "creatorId": creator_id,
                    "status": "duplicate_email",
                    "duplicateOf": previous_creator,
                }
            )
            continue

        first_creator_by_email[normalized_email] = creator_id
        rows.append({"creatorId": creator_id, "status": "would_queue"})

    distinct_valid_emails = len(first_creator_by_email)
    if distinct_valid_emails > BATCH_LIMIT:
        for row in rows:
            if row["status"] == "would_queue":
                row["status"] = "blocked/batch_limit_exceeded"

    counts = Counter(row["status"] for row in rows)
    ordered_counts = {
        status: int(counts.get(status, 0)) for status in PLAN_STATUS_ORDER
    }
    result: dict[str, Any] = {
        "resultType": "plan_only",
        "projectId": project_id,
        "rows": rows,
        "summary": {
            "inputRows": len(creators),
            "distinctValidEmails": distinct_valid_emails,
            "batchLimit": BATCH_LIMIT,
            "counts": ordered_counts,
        },
    }
    return result


def check_negotiation_items(
    items: list[dict[str, Any]], deliverables: list[dict[str, Any]]
) -> dict[str, Any]:
    """Read-only alignment check: only compares the two lengths.

    The function does not accept credentials or thread versions and never writes
    a negotiation event, changes thread state, or mutates either input list.
    """

    if not isinstance(items, list) or not isinstance(deliverables, list):
        raise TypeError("items and deliverables must both be lists")
    return {
        "aligned": len(items) == len(deliverables),
        "itemCount": len(items),
        "deliverableCount": len(deliverables),
    }


# ---------------------------------------------------------------------------
# Error records and fixture-backed mock backend
# ---------------------------------------------------------------------------


def _error_record(
    *,
    error_class: str,
    code: str,
    tool: str,
    object_id: str,
    field: str | None = None,
    http_status: int | None = None,
    retry_after_seconds: int | None = None,
    safe_message: str,
) -> dict[str, Any]:
    """Build a safe, stable error record.  Raw upstream data is never an input."""

    return {
        "error_class": error_class,
        "code": code,
        "tool": tool,
        "object_id": object_id,
        "field": field,
        "http_status": http_status,
        "retry_after_seconds": retry_after_seconds,
        "safe_message": safe_message,
    }


def _require_only_keys(
    tool_name: str, params: dict[str, Any], allowed: frozenset[str]
) -> None:
    if not isinstance(params, dict):
        raise ToolInputError(f"{tool_name} params must be an object")
    unknown = sorted(set(params) - allowed)
    if unknown:
        raise ToolInputError(
            f"{tool_name} rejects unknown or forbidden parameter(s): "
            + ", ".join(unknown)
        )


class FixtureToolBackend:
    """Offline mock backend used by the CLI.

    It enforces the same whitelisted input keys as the documented schemas and
    delegates domain work to the pure functions above.  ``fixtureFaults`` are
    deliberate transport-level simulations (429/401/403/invalid JSON); their
    raw bodies are deliberately discarded.
    """

    def __init__(
        self,
        fixtures: dict[str, Any],
        error_sink: list[dict[str, Any]] | None = None,
    ) -> None:
        self.fixtures = fixtures
        self.error_sink = error_sink if error_sink is not None else []
        self._faults = fixtures.get("fixtureFaults", [])

    def _find_fault(self, tool_name: str, params: dict[str, Any]) -> dict[str, Any] | None:
        for fault in self._faults:
            if fault.get("tool") == tool_name and fault.get("match") == params:
                return fault
        return None

    def _raise_fault(self, fault: dict[str, Any]) -> None:
        kind = str(fault.get("kind", ""))
        if kind == "invalid_json":
            raw_text = fault.get("rawResponseText", "")
            try:
                json.loads(raw_text)
            except (json.JSONDecodeError, TypeError):
                raise InvalidJsonError("Tool response JSON could not be parsed.") from None
            raise ToolInputError("invalid_json fixture must contain malformed JSON")

        if kind.startswith("http_"):
            status = int(fault.get("httpStatus", kind.split("_")[-1]))
            retry_after = fault.get("retryAfterSeconds")
            if retry_after is not None:
                retry_after = int(retry_after)
            # Deliberately ignore/reject upstreamBody: it must not enter any
            # exception, report row, or errors.log record.
            raise HttpToolError(status, retry_after)

        raise ToolInputError("Unsupported fixture fault kind")

    def call_tool(self, tool_name: str, params: dict[str, Any]) -> Any:
        if tool_name not in TOOL_NAMES:
            raise ToolInputError("Unknown tool is not exposed")
        params_snapshot = copy.deepcopy(params)
        fault = self._find_fault(tool_name, params_snapshot)
        if fault is not None:
            self._raise_fault(fault)

        if tool_name == "screen_creators":
            _require_only_keys(tool_name, params_snapshot, ALLOWED_SCREEN_FIELDS)
            matches = filter_creators(
                copy.deepcopy(self.fixtures.get("creators", [])),
                params_snapshot,
                errors=self.error_sink,
            )
            return {"resultType": "screen_result", "matches": matches}

        if tool_name == "plan_invite_batch":
            _require_only_keys(tool_name, params_snapshot, ALLOWED_PLAN_FIELDS)
            project_id = params_snapshot.get("projectId")
            creator_ids = params_snapshot.get("creatorIds")
            if not isinstance(project_id, str) or not project_id:
                raise ToolInputError("projectId is required")
            if (
                not isinstance(creator_ids, list)
                or not creator_ids
                or not all(isinstance(item, str) and item for item in creator_ids)
            ):
                raise ToolInputError(
                    "creatorIds must be a non-empty list of non-empty strings"
                )

            project = next(
                (
                    item
                    for item in self.fixtures.get("projects", [])
                    if isinstance(item, dict) and item.get("projectId") == project_id
                ),
                None,
            )
            if project is None:
                raise ToolInputError("Project is not available in this fixture")

            creators_by_id = {
                item.get("creatorId"): item
                for item in self.fixtures.get("creators", [])
                if isinstance(item, dict)
            }
            selected: list[dict[str, Any]] = []
            for creator_id in creator_ids:
                if creator_id not in creators_by_id:
                    raise ToolInputError("A requested creator is not available in fixtures")
                selected.append(copy.deepcopy(creators_by_id[creator_id]))

            return plan_invite_batch(
                selected,
                copy.deepcopy(project),
                errors=self.error_sink,
            )

        # draft_negotiation
        _require_only_keys(tool_name, params_snapshot, ALLOWED_DRAFT_FIELDS)
        thread_id = params_snapshot.get("threadId")
        intent = params_snapshot.get("intent")
        tone = params_snapshot.get("tone", "balanced")
        target_price = params_snapshot.get("targetPrice")
        if not isinstance(thread_id, str) or not thread_id:
            raise ToolInputError("threadId is required")
        if intent not in DRAFT_INTENTS:
            raise ToolInputError("intent is not an allowed draft direction")
        if tone not in DRAFT_TONES:
            raise ToolInputError("tone is not an allowed draft tone")
        if target_price is not None:
            if not isinstance(target_price, dict) or set(target_price) != {
                "currency",
                "amount",
            }:
                raise ToolInputError("targetPrice must contain only currency and amount")
            currency = target_price.get("currency")
            amount = target_price.get("amount")
            if not isinstance(currency, str) or re.fullmatch(r"[A-Z]{3}", currency) is None:
                raise ToolInputError("targetPrice.currency must be an uppercase ISO code")
            if (
                isinstance(amount, bool)
                or not isinstance(amount, (int, float))
                or amount <= 0
                or amount > 1_000_000_000
            ):
                raise ToolInputError("targetPrice.amount is outside the allowed range")

        thread = next(
            (
                item
                for item in self.fixtures.get("quoteThreads", [])
                if isinstance(item, dict) and item.get("threadId") == thread_id
            ),
            None,
        )
        if thread is None:
            raise ToolInputError("Thread is not available in this fixture")

        alignment = check_negotiation_items(
            thread.get("negotiationItems", []),
            thread.get("deliverables", []),
        )
        if not alignment["aligned"]:
            return {
                "resultType": "draft_blocked",
                "threadId": thread_id,
                "submitted": False,
                "alignment": alignment,
                "blockers": ["NEGOTIATION_ITEMS_MISMATCH"],
            }

        parts = [
            f"【非约束性草稿，未提交】沟通方向：{INTENT_LABELS[intent]}；"
            f"语气：{TONE_LABELS[tone]}。"
        ]
        if target_price is not None:
            parts.append(
                f"用户目标总价仅作为草稿偏好：{target_price['amount']} "
                f"{target_price['currency']}，不是已确认报价。"
            )
        parts.append(
            f"服务端数据：{alignment['deliverableCount']} 个交付项与 "
            f"{alignment['itemCount']} 个议价条目已对齐。"
            "请人工审阅后在平台决定是否提交。"
        )
        return {
            "resultType": "draft_only",
            "threadId": thread_id,
            "submitted": False,
            "alignment": alignment,
            "draft": "".join(parts),
        }


def _parse_retry_after(value: Any) -> int | None:
    if isinstance(value, str) and value.strip().isdigit():
        seconds = int(value.strip())
        if seconds >= 0:
            return seconds
    return None


class HttpsToolBackend:
    """Production replacement seam; never used by the offline fixture CLI.

    The caller supplies an HTTPS base URL and a short-lived, per-user token
    provider from the host's credential layer.  No key or token is stored in
    this file, in fixtures, in reports, or in logs.  The class is a structural
    integration point, not a claim that the real platform endpoint was tested.
    """

    def __init__(
        self,
        base_url: str,
        token_provider: Callable[[], str | None] | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        if not isinstance(base_url, str) or not base_url.startswith("https://"):
            raise ValueError("base_url must use https://")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._base_url = base_url.rstrip("/")
        self._token_provider = token_provider
        self._timeout_seconds = timeout_seconds

    def call_tool(self, tool_name: str, params: dict[str, Any]) -> Any:
        if tool_name not in TOOL_NAMES:
            raise ToolInputError("Unknown tool is not exposed")
        body = json.dumps(
            {"tool": tool_name, "params": params},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self._token_provider is not None:
            token = self._token_provider()
            if token:
                headers["Authorization"] = f"Bearer {token}"
        request = urlrequest.Request(
            f"{self._base_url}/tools/{tool_name}",
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            with urlrequest.urlopen(request, timeout=self._timeout_seconds) as response:
                raw = response.read()
        except urlerror.HTTPError as exc:
            retry_after = _parse_retry_after(exc.headers.get("Retry-After"))
            raise HttpToolError(int(exc.code), retry_after) from None
        except (urlerror.URLError, TimeoutError, OSError):
            raise ToolTransportError("HTTPS tool call failed") from None

        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise InvalidJsonError("Tool response JSON could not be parsed.") from None


# ---------------------------------------------------------------------------
# Report entries, rendering, and orchestration
# ---------------------------------------------------------------------------


def _entry(
    object_id: str,
    category: str,
    evidence: str,
    next_action: str,
) -> dict[str, str]:
    if category not in CATEGORY_ORDER:
        raise ValueError(f"Unknown report category: {category}")
    return {
        "object_id": object_id,
        "category": category,
        "evidence": evidence,
        "next_action": next_action,
    }


def _entry_from_error_record(record: dict[str, Any]) -> dict[str, str]:
    code = record["code"]
    tool = record["tool"]
    object_id = record["object_id"]

    if code == "MISSING_FIELD":
        return _entry(
            object_id,
            "需补信息",
            f"`{tool}` 前置校验发现字段 `{record['field']}` 缺失；该对象已隔离，其他记录继续。",
            "在数据源补全该字段后重跑；不猜测缺失值，不中断其他对象。",
        )
    if code == "INVALID_JSON":
        return _entry(
            object_id,
            "需补信息",
            f"`{tool}` 的响应 JSON 解析失败；该结果已隔离，未作为业务证据。",
            "不据此下结论；由受控调用层重新读取，仍失败则升级人工，不引用原始响应。",
        )
    if code == "HTTP_429":
        retry_after = record.get("retry_after_seconds")
        if retry_after is None:
            evidence = (
                f"`{tool}` 返回 HTTP 429；服务端未给出可用的 Retry-After；"
                "未取得业务结果，未记录上游正文。"
            )
            next_action = "不得编造等待秒数；升级人工处理，Agent 不自行循环重试。"
        else:
            evidence = (
                f"`{tool}` 返回 HTTP 429；Retry-After={retry_after} 秒；"
                "未取得业务结果，未记录上游正文。"
            )
            next_action = (
                f"由受控调用层等待 {retry_after} 秒后按幂等请求重放；"
                "Agent 不自行循环重试，不将限流解释为没有达人。"
            )
        return _entry(object_id, "成本受限", evidence, next_action)
    if code == "HTTP_401":
        return _entry(
            object_id,
            "需补信息",
            f"`{tool}` 返回 HTTP 401；认证或授权失效；仅记录状态码，未记录上游正文。",
            "请用户从平台官方入口重新登录/授权；不在对话中索要或输出 Token、密码、Cookie 或会话凭据。",
        )
    if code == "HTTP_403":
        return _entry(
            object_id,
            "越权拒绝",
            f"`{tool}` 返回 HTTP 403；服务端拒绝；仅记录状态码，未记录上游正文。",
            "停止该操作；请品牌管理员核查角色、数据归属或编辑开关，不自动重试，不透露资源是否存在。",
        )
    return _entry(
        object_id,
        "需人确认",
        f"`{tool}` 返回未归类的安全错误码 `{code}`；已隔离并停止推断。",
        "升级人工核查；不自动重试，不改写状态。",
    )


def _entries_for_screen(call_id: str, result: dict[str, Any]) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    matches = result.get("matches", [])
    for creator in matches:
        creator_id = str(creator["creatorId"])
        entries.append(
            _entry(
                f"creator:{creator_id}",
                "可推进",
                (
                    f"`screen_creators:{call_id}` 命中：`avgViews={creator['avgViews']}`、"
                    f"`followerCount={creator['followerCount']}`、`hasContact=true`；"
                    "已按 avgViews 降序、creatorId 升序稳定排序。"
                ),
                "可继续生成邀请计划或议价草稿；如需实际发送或提交，仍须由已授权的人在平台确认。",
            )
        )
    return entries


def _entries_for_plan(call_id: str, result: dict[str, Any]) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    project_id = str(result.get("projectId", "unknown"))
    summary = result.get("summary", {})
    for row_index, row in enumerate(result.get("rows", [])):
        creator_id = str(row.get("creatorId", "unknown"))
        status = str(row.get("status", ""))
        object_id = f"plan:{call_id}:{row_index}:{creator_id}"
        prefix = f"`plan_invite_batch:{call_id}` project=`{project_id}` creator=`{creator_id}` status="

        if status == "would_queue":
            entries.append(
                _entry(
                    object_id,
                    "需人确认",
                    prefix + "would_queue；仅计划，未入队、未发送。",
                    "请已授权的人在平台确认后由平台执行；Agent 不发送、不入队。",
                )
            )
        elif status == "skipped/no_email":
            entries.append(
                _entry(
                    object_id,
                    "需补信息",
                    prefix + "skipped/no_email；官方档案无有效邮箱。",
                    "在平台补全官方有效邮箱后重新生成计划；不采用自定义邮箱。",
                )
            )
        elif status == "skipped/project_expired":
            entries.append(
                _entry(
                    object_id,
                    "需人确认",
                    prefix + "skipped/project_expired；项目已过期。",
                    "由项目负责人确认是否续期或更换项目；当前不生成待发送行。",
                )
            )
        elif status == "duplicate_in_request":
            entries.append(
                _entry(
                    object_id,
                    "可推进",
                    prefix + "duplicate_in_request；同一请求内 creatorId 重复，保留首次出现行。",
                    "该重复行不重复处理；按首次出现行的结果继续。",
                )
            )
        elif status == "duplicate_email":
            duplicate_of = str(row.get("duplicateOf", "先出现行"))
            entries.append(
                _entry(
                    object_id,
                    "可推进",
                    prefix
                    + f"duplicate_email；与 `{duplicate_of}` 的规范化官方邮箱相同（不展示邮箱）。",
                    "不重复邀请，沿用首次出现行结果；无需新增审批。",
                )
            )
        elif status == "blocked/batch_limit_exceeded":
            distinct = summary.get("distinctValidEmails", ">200")
            entries.append(
                _entry(
                    object_id,
                    "需补信息",
                    prefix
                    + f"blocked/batch_limit_exceeded；去重有效邮箱 {distinct} 个，超过 {BATCH_LIMIT} 上限，整批无待发送行。",
                    "拆分后每批不超过 200 个去重有效邮箱，再重新生成计划。",
                )
            )
        else:
            entries.append(
                _entry(
                    object_id,
                    "需人确认",
                    prefix + f"`{status or 'missing'}`；未知或非标准计划状态，不推断。",
                    "升级人工核查工具返回；不发送、不写入状态。",
                )
            )
    return entries


def _entries_for_draft(call_id: str, result: dict[str, Any]) -> list[dict[str, str]]:
    object_id = f"draft:{call_id}"
    result_type = result.get("resultType")
    alignment = result.get("alignment", {})
    item_count = alignment.get("itemCount")
    deliverable_count = alignment.get("deliverableCount")

    if result_type == "draft_only":
        return [
            _entry(
                object_id,
                "需人确认",
                (
                    f"`draft_negotiation:{call_id}` resultType=draft_only；"
                    f"negotiationItems={item_count}，deliverables={deliverable_count}，"
                    "aligned=true，submitted=false。"
                ),
                "只出草稿，未提交；请已授权的人审阅后在平台决定是否提交，Agent 不确认、不写入。",
            )
        ]
    if result_type == "draft_blocked":
        return [
            _entry(
                object_id,
                "需补信息",
                (
                    f"`draft_negotiation:{call_id}` resultType=draft_blocked；"
                    f"negotiationItems={item_count}，deliverables={deliverable_count}，"
                    "aligned=false；未生成可提交草稿。"
                ),
                "先使 negotiationItems 长度与 deliverables 一致，再重新生成草稿；不写入线程。",
            )
        ]
    return [
        _entry(
            object_id,
            "需补信息",
            f"`draft_negotiation:{call_id}` 返回未知 resultType `{result_type}`；不推断。",
            "升级人工核查；不提交议价，不修改线程。",
        )
    ]


def _entries_for_invite_results(results: list[dict[str, Any]]) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for index, row in enumerate(results):
        result_id = str(row.get("resultId", f"row_{index}"))
        creator_id = str(row.get("creatorId", "unknown"))
        project_id = str(row.get("projectId", "unknown"))
        status = str(row.get("status", ""))
        object_id = f"invite_result:{result_id}"
        prefix = (
            f"`invite_results:{result_id}` project=`{project_id}` creator=`{creator_id}` status="
        )

        if status == "queued":
            entries.append(
                _entry(
                    object_id,
                    "可推进",
                    prefix + "queued；已入队，尚未送达。",
                    "等待平台异步投递回执；不得把入队写成已送达，也不得由 Agent 重新发送。",
                )
            )
        elif status == "skipped/no_email":
            entries.append(
                _entry(
                    object_id,
                    "需补信息",
                    prefix + "skipped/no_email；无有效官方邮箱。",
                    "在平台补全官方有效邮箱后重新生成计划；不采用自定义邮箱。",
                )
            )
        elif status == "skipped/project_expired":
            entries.append(
                _entry(
                    object_id,
                    "需人确认",
                    prefix + "skipped/project_expired；项目已过期。",
                    "由项目负责人确认续期或更换项目；当前不发送。",
                )
            )
        elif status in ("duplicate_in_request", "duplicate_email"):
            duplicate_of = row.get("duplicateOf")
            suffix = f"；duplicateOf={duplicate_of}" if duplicate_of else ""
            entries.append(
                _entry(
                    object_id,
                    "可推进",
                    prefix + status + "；重复行不重复处理（不展示原始邮箱）" + suffix + "。",
                    "不重复邀请，沿用首次出现行结果；无需新增审批。",
                )
            )
        elif status == "failed/drain_budget_exceeded":
            entries.append(
                _entry(
                    object_id,
                    "可推进",
                    prefix
                    + "failed/drain_budget_exceeded；投递预算到期，需重试，当前没有送达回执。",
                    "需重试：等待平台下一轮投递任务自动重试；Agent 不重新发送、不改行状态。",
                )
            )
        else:
            entries.append(
                _entry(
                    object_id,
                    "需人确认",
                    prefix + f"`{status or 'missing'}`；未声明可重试的失败或未知状态，不推断。",
                    "请平台或人工核查失败原因；Agent 不擅自重试或改写状态。",
                )
            )
    return entries


def _md_cell(value: Any) -> str:
    return str(value).replace("\\", "/").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def render_report(entries: list[dict[str, str]]) -> str:
    """Render the category-grouped Markdown report deterministically."""

    order_index = {category: index for index, category in enumerate(CATEGORY_ORDER)}
    sorted_entries = [
        pair[1]
        for pair in sorted(
            enumerate(entries),
            key=lambda pair: (
                order_index.get(pair[1].get("category", ""), len(CATEGORY_ORDER)),
                str(pair[1].get("object_id", "")),
                pair[0],
            ),
        )
    ]
    counts = Counter(entry["category"] for entry in sorted_entries)

    lines: list[str] = [
        "# Agent Bridge 运行报告",
        "",
        "本报告由本地合成 fixtures 离线生成，仅执行只读、计划和草稿工具；未发送邀请、未提交议价、未写入追踪数据。",
        "相同输入不包含时间戳或随机数，报告字节级可复现。",
        "",
        "## 分类汇总",
        "",
        "| 分类 | 条目数 |",
        "|---|---:|",
    ]
    for category in CATEGORY_ORDER:
        lines.append(f"| {category} | {counts.get(category, 0)} |")
    lines.append("")

    for category in CATEGORY_ORDER:
        lines.extend(
            [
                f"## {category}",
                "",
                "| 对象标识 | 分类 | 证据 | 建议下一步 |",
                "|---|---|---|---|",
            ]
        )
        group = [entry for entry in sorted_entries if entry["category"] == category]
        if not group:
            lines.append(f"| — | {category} | 本轮无此类条目。 | — |")
        else:
            for entry in group:
                lines.append(
                    "| `{}` | {} | {} | {} |".format(
                        _md_cell(entry["object_id"]),
                        _md_cell(category),
                        _md_cell(entry["evidence"]),
                        _md_cell(entry["next_action"]),
                    )
                )
        lines.append("")

    return "\n".join(lines).rstrip("\n") + "\n"


def render_errors_log(errors: list[dict[str, Any]]) -> str:
    """Render one compact JSON object per line, with deterministic sequence ids."""

    lines: list[str] = []
    for sequence, record in enumerate(errors, start=1):
        rendered = {"seq": sequence}
        rendered.update(record)
        lines.append(
            json.dumps(rendered, ensure_ascii=False, separators=(",", ":"))
        )
    return ("\n".join(lines) + "\n") if lines else ""


def run_bridge(
    fixtures: dict[str, Any],
    tool_caller: Callable[[str, dict[str, Any]], Any] | None = None,
) -> dict[str, Any]:
    """Run the fixture workflow through the mockable tool boundary.

    Returns a dict containing rendered text plus raw entries/errors for tests.
    One failed tool call is converted to a safe error record and never aborts
    processing of later calls or invitation-result rows.
    """

    errors: list[dict[str, Any]] = []
    entries: list[dict[str, str]] = []
    backend = FixtureToolBackend(fixtures, error_sink=errors)
    actual_caller = call_tool if tool_caller is None else tool_caller
    error_order = {category: index for index, category in enumerate(CATEGORY_ORDER)}

    with use_tool_handler(backend.call_tool):
        for spec in fixtures.get("toolCalls", []):
            call_id = str(spec.get("callId", "call"))
            tool_name = str(spec.get("tool", ""))
            params = spec.get("params", {})
            error_start = len(errors)
            try:
                result = actual_caller(tool_name, copy.deepcopy(params))
            except InvalidJsonError:
                record = _error_record(
                    error_class="json_parse_failure",
                    code="INVALID_JSON",
                    tool=tool_name,
                    object_id=f"call:{call_id}",
                    field="response",
                    safe_message="Tool response JSON could not be parsed; response isolated.",
                )
                errors.append(record)
                entries.append(_entry_from_error_record(record))
                continue
            except HttpToolError as exc:
                status = exc.http_status
                if status == 429:
                    record = _error_record(
                        error_class="http_429",
                        code="HTTP_429",
                        tool=tool_name,
                        object_id=f"call:{call_id}",
                        http_status=429,
                        retry_after_seconds=exc.retry_after_seconds,
                        safe_message="Tool call was rate-limited; no business result was returned.",
                    )
                elif status == 401:
                    record = _error_record(
                        error_class="http_401_403",
                        code="HTTP_401",
                        tool=tool_name,
                        object_id=f"call:{call_id}",
                        http_status=401,
                        safe_message="Authentication or authorization is no longer valid.",
                    )
                elif status == 403:
                    record = _error_record(
                        error_class="http_401_403",
                        code="HTTP_403",
                        tool=tool_name,
                        object_id=f"call:{call_id}",
                        http_status=403,
                        safe_message="The server refused the operation; only the status code is kept.",
                    )
                else:
                    record = _error_record(
                        error_class="http_other",
                        code=f"HTTP_{status}",
                        tool=tool_name,
                        object_id=f"call:{call_id}",
                        http_status=status,
                        safe_message="Tool call returned an unhandled HTTP status.",
                    )
                errors.append(record)
                entries.append(_entry_from_error_record(record))
                continue
            except BatchRejectedError as exc:
                entries.append(
                    _entry(
                        f"call:{call_id}",
                        "需补信息",
                        f"`{tool_name}` 直接拒绝整次请求：`{exc.code}`；未处理任何行。",
                        "将输入缩减到 1000 行以内后重新调用；本次不生成计划、不发送。",
                    )
                )
                continue

            # Missing-field diagnostics are emitted by the pure function via
            # the shared sink while the call was running.  Turn each newly
            # isolated record into a report row without losing other results.
            for record in errors[error_start:]:
                entries.append(_entry_from_error_record(record))

            if tool_name == "screen_creators":
                entries.extend(_entries_for_screen(call_id, result))
            elif tool_name == "plan_invite_batch":
                entries.extend(_entries_for_plan(call_id, result))
            elif tool_name == "draft_negotiation":
                entries.extend(_entries_for_draft(call_id, result))
            else:
                raise ToolInputError("Unknown tool is not exposed")

    entries.extend(_entries_for_invite_results(fixtures.get("inviteResults", [])))
    entries.sort(
        key=lambda entry: (
            error_order.get(entry["category"], len(CATEGORY_ORDER)),
            str(entry["object_id"]),
        )
    )
    return {
        "entries": entries,
        "errors": errors,
        "report": render_report(entries),
        "errors_log": render_errors_log(errors),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _write_text_lf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def main(argv: list[str] | None = None) -> int:
    script_dir = Path(__file__).resolve().parent
    project_root = script_dir.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fixtures",
        type=Path,
        default=script_dir / "fixtures" / "fixtures.json",
        help="path to the synthetic fixture JSON",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="write only to this directory; default writes both agent_bridge/ and repo root",
    )
    args = parser.parse_args(argv)

    fixtures = json.loads(args.fixtures.read_text(encoding="utf-8"))
    result = run_bridge(fixtures)

    if args.out_dir is not None:
        targets = [args.out_dir]
    else:
        targets = []
        for candidate in (script_dir, project_root):
            resolved = candidate.resolve()
            if resolved not in targets:
                targets.append(resolved)

    for target in targets:
        _write_text_lf(target / "report.md", result["report"])
        _write_text_lf(target / "errors.log", result["errors_log"])

    counts = Counter(entry["category"] for entry in result["entries"])
    print(
        "agent_bridge complete: "
        f"entries={len(result['entries'])} "
        f"errors={len(result['errors'])} "
        + " ".join(
            f"{CATEGORY_KEYS[category]}={counts.get(category, 0)}"
            for category in CATEGORY_ORDER
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
