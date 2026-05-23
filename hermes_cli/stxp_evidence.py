"""Evidence comments and safe Linear transition planning for STXP runs."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Iterable, Literal, Optional

from hermes_cli import stxp_execution_os as stxp
from hermes_cli.stxp_linear_bootstrap import graphql


RunResult = Literal[
    "ready_for_review",
    "blocked",
    "failed",
    "no_op",
    "needs_human_decision",
]

START_STATES = {"Backlog", "Todo"}
ACTIVE_STATES = {"Backlog", "Todo", "In Progress", "In Review"}
BLOCKED_STATES = {"Blocked"}
TERMINAL_STATES = {"Done", "Canceled", "Duplicate"}
TERMINAL_STATE_NAMES = {state.casefold() for state in TERMINAL_STATES}
KILL_SWITCH_AUTOTRANSITION = "no-autotransition"
KILL_SWITCH_AUTOCOMMENT = "no-autocomment"
DISPATCH_LIFECYCLE_LABELS = ("dispatch:queued", "dispatch:running", "dispatch:paused")

ISSUE_COMMENTS_QUERY = """
query($id: String!, $after: String) {
  issue(id: $id) {
    id
    identifier
    comments(first: 50, after: $after) {
      nodes { id body }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""

COMMENT_CREATE = """
mutation($input: CommentCreateInput!) {
  commentCreate(input: $input) {
    success
    comment { id body }
  }
}
"""

COMMENT_UPDATE = """
mutation($id: String!, $input: CommentUpdateInput!) {
  commentUpdate(id: $id, input: $input) {
    success
    comment { id body }
  }
}
"""


@dataclass(frozen=True)
class TransitionPlan:
    current_state: str
    next_state: str
    labels_to_add: tuple[str, ...] = ()
    labels_to_remove: tuple[str, ...] = ()
    comment_required: bool = True
    allowed: bool = True
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DispatchRunEvidence:
    issue_id: str
    runner: str
    role_label: str
    result: RunResult
    reason: str = ""
    scope: str = "bounded by Linear issue, project route and current worktree"
    branch_worktree: str = "none"
    files_changed: tuple[str, ...] = ()
    commands_tests: tuple[str, ...] = ()
    deploy_checks: tuple[str, ...] = ()
    artifacts: tuple[str, ...] = ()
    human_ask: Optional[str] = None
    blocker_owner: Optional[str] = None
    blocker_reason: Optional[str] = None
    blocker_next_action: Optional[str] = None
    stop_conditions: tuple[str, ...] = field(default_factory=tuple)


def marker(kind: str, issue_id: str, role_label: str | None = None) -> str:
    if role_label:
        return f"<!-- linear-ops:dispatch:{kind}:{issue_id}:{role_label} -->"
    return f"<!-- linear-ops:{kind}:{issue_id} -->"


def review_evidence_marker(issue_id: str) -> str:
    return f"<!-- linear-review:evidence:{issue_id} -->"


def _join(items: Iterable[str], *, empty: str = "none") -> str:
    values = [str(item).strip() for item in items if str(item).strip()]
    return ", ".join(values) if values else empty


def plan_dispatch_start(current_state: str, labels: Iterable[str] = ()) -> TransitionPlan:
    label_set = set(labels)
    if KILL_SWITCH_AUTOCOMMENT in label_set:
        return TransitionPlan(
            current_state=current_state,
            next_state=current_state,
            labels_to_add=(),
            comment_required=False,
            allowed=False,
            reason="no-autocomment label present",
        )
    if current_state in BLOCKED_STATES:
        return TransitionPlan(
            current_state=current_state,
            next_state=current_state,
            allowed=False,
            reason="dispatch start from Blocked state is forbidden",
        )
    if current_state.casefold() in TERMINAL_STATE_NAMES:
        return TransitionPlan(
            current_state=current_state,
            next_state=current_state,
            allowed=False,
            reason="dispatch start from terminal state is forbidden",
        )
    if KILL_SWITCH_AUTOTRANSITION in label_set:
        return TransitionPlan(
            current_state=current_state,
            next_state=current_state,
            allowed=True,
            reason="no-autotransition label present",
        )
    if current_state in START_STATES:
        return TransitionPlan(
            current_state=current_state,
            next_state="In Progress",
            reason="dispatch start moves unstarted work into In Progress",
        )
    return TransitionPlan(
        current_state=current_state,
        next_state=current_state,
        reason="dispatch start does not change active or terminal state",
    )


def plan_dispatch_end(
    current_state: str,
    result: RunResult,
    labels: Iterable[str] = (),
    *,
    blocked_state_supported: bool = True,
) -> TransitionPlan:
    label_set = set(labels)
    if KILL_SWITCH_AUTOCOMMENT in label_set:
        return TransitionPlan(
            current_state=current_state,
            next_state=current_state,
            labels_to_add=(),
            comment_required=False,
            allowed=False,
            reason="no-autocomment label present",
        )
    if current_state.casefold() in TERMINAL_STATE_NAMES:
        return TransitionPlan(
            current_state=current_state,
            next_state=current_state,
            allowed=False,
            reason=f"worker transition from terminal state is forbidden: {current_state}",
        )
    transition_frozen = KILL_SWITCH_AUTOTRANSITION in label_set
    if result == "ready_for_review":
        if transition_frozen:
            return TransitionPlan(
                current_state=current_state,
                next_state=current_state,
                labels_to_add=("ready:review-only",),
                labels_to_remove=DISPATCH_LIFECYCLE_LABELS,
                reason="no-autotransition label present; preserving review outcome label",
            )
        if current_state in ACTIVE_STATES:
            return TransitionPlan(
                current_state=current_state,
                next_state="In Review",
                labels_to_add=("ready:review-only",),
                labels_to_remove=DISPATCH_LIFECYCLE_LABELS,
                reason="worker output must stop at review gate",
            )
        return TransitionPlan(
            current_state=current_state,
            next_state=current_state,
            allowed=False,
            reason="ready_for_review is only allowed from active states",
        )
    if result in {"blocked", "needs_human_decision"}:
        labels_to_add = tuple(dict.fromkeys(("blocked", "blocked-on-human" if result == "needs_human_decision" else "")))
        labels_to_add = tuple(label for label in labels_to_add if label)
        if transition_frozen:
            return TransitionPlan(
                current_state=current_state,
                next_state=current_state,
                labels_to_add=labels_to_add,
                labels_to_remove=DISPATCH_LIFECYCLE_LABELS,
                reason="no-autotransition label present; preserving blocker labels",
            )
        if blocked_state_supported:
            return TransitionPlan(
                current_state=current_state,
                next_state="Blocked",
                labels_to_add=labels_to_add,
                labels_to_remove=DISPATCH_LIFECYCLE_LABELS,
                reason="blocked result moves to Blocked with blocker evidence",
            )
        return TransitionPlan(
            current_state=current_state,
            next_state=current_state,
            labels_to_add=tuple(dict.fromkeys(stxp.BLOCKED_FALLBACK_LABELS)),
            labels_to_remove=DISPATCH_LIFECYCLE_LABELS,
            reason="Blocked state unavailable; using fallback blocker labels",
        )
    if result == "failed":
        return TransitionPlan(
            current_state=current_state,
            next_state=current_state,
            labels_to_add=("dispatch:failed",),
            labels_to_remove=DISPATCH_LIFECYCLE_LABELS,
            reason=(
                "no-autotransition label present; preserving failure label"
                if transition_frozen
                else "failed result marks dispatch failure for recovery triage"
            ),
        )
    if transition_frozen:
        return TransitionPlan(
            current_state=current_state,
            next_state=current_state,
            labels_to_remove=DISPATCH_LIFECYCLE_LABELS,
            reason="no-autotransition label present",
        )
    return TransitionPlan(
        current_state=current_state,
        next_state=current_state,
        labels_to_remove=DISPATCH_LIFECYCLE_LABELS,
        reason=f"{result} does not auto-close or auto-review work",
    )


def render_dispatch_start(evidence: DispatchRunEvidence, plan: TransitionPlan) -> str:
    return "\n".join(
        [
            marker("start", evidence.issue_id, evidence.role_label),
            "",
            "Dispatcher run",
            f"- Runner: {evidence.runner}",
            f"- Reason: {evidence.reason or plan.reason}",
            f"- Scope: {evidence.scope}",
            f"- Branch/worktree: {evidence.branch_worktree}",
            f"- Stop conditions: {_join(evidence.stop_conditions)}",
            f"- Next state: {plan.next_state}",
        ]
    )


def render_dispatch_end(evidence: DispatchRunEvidence, plan: TransitionPlan) -> str:
    human_ask = evidence.human_ask or ("none" if evidence.result != "needs_human_decision" else "required")
    return "\n".join(
        [
            marker("end", evidence.issue_id, evidence.role_label),
            "",
            f"Run result: {evidence.result}",
            f"Runner: {evidence.runner}",
            f"Reason: {evidence.reason or plan.reason}",
            f"Branch/worktree: {evidence.branch_worktree}",
            f"Files changed: {_join(evidence.files_changed)}",
            f"Commands/tests: {_join(evidence.commands_tests)}",
            f"Deploy/checks: {_join(evidence.deploy_checks)}",
            f"Screenshots/artifacts: {_join(evidence.artifacts)}",
            f"Labels to remove: {_join(plan.labels_to_remove)}",
            f"Next state: {plan.next_state}",
            f"Human ask: {human_ask}",
        ]
    )


def render_developer_handoff(
    *,
    issue_id: str,
    changed: Iterable[str],
    checks: Iterable[str],
    verification: Iterable[str],
    follow_ups: Iterable[str] = (),
) -> str:
    return "\n".join(
        [
            review_evidence_marker(issue_id),
            "",
            "Developer evidence",
            f"- What changed: {_join(changed)}",
            f"- Tests/build/lint/typecheck: {_join(checks)}",
            f"- Manual verification: {_join(verification)}",
            f"- Out-of-scope follow-ups: {_join(follow_ups)}",
        ]
    )


def render_blocker(evidence: DispatchRunEvidence, plan: TransitionPlan) -> str:
    return "\n".join(
        [
            marker("blocker", evidence.issue_id),
            "",
            "Blocked",
            f"- Owner: {evidence.blocker_owner or 'unknown'}",
            f"- Reason: {evidence.blocker_reason or evidence.reason or 'unspecified'}",
            f"- Next action: {evidence.blocker_next_action or evidence.human_ask or 'define unblock action'}",
            f"- Fallback labels: {_join(plan.labels_to_add)}",
        ]
    )


def fetch_issue_comments(token: str, issue_id: str) -> tuple[str, list[dict[str, Any]]]:
    after = None
    comments: list[dict[str, Any]] = []
    linear_issue_id = ""
    while True:
        issue = graphql(token, ISSUE_COMMENTS_QUERY, {"id": issue_id, "after": after})["issue"]
        if not issue:
            raise RuntimeError(f"Linear issue {issue_id!r} not found")
        linear_issue_id = issue["id"]
        data = issue["comments"]
        comments.extend(data["nodes"])
        page = data["pageInfo"]
        if not page["hasNextPage"]:
            return linear_issue_id, comments
        after = page["endCursor"]


def upsert_issue_comment(token: str, issue_id: str, marker_text: str, body: str) -> dict[str, Any]:
    """Create or update a Linear issue comment by marker.

    This is the idempotency primitive required by STXP Phase 7: dispatcher
    passes can safely rerun without creating duplicate evidence comments.
    """

    linear_issue_id, comments = fetch_issue_comments(token, issue_id)
    for comment in comments:
        if marker_text in (comment.get("body") or ""):
            result = graphql(
                token,
                COMMENT_UPDATE,
                {"id": comment["id"], "input": {"body": body}},
            )["commentUpdate"]
            if result.get("success") is not True or not result.get("comment"):
                raise RuntimeError(f"Linear comment update failed for {issue_id}")
            updated = result["comment"]
            return {"action": "updated", "comment": updated}
    result = graphql(
        token,
        COMMENT_CREATE,
        {"input": {"issueId": linear_issue_id, "body": body}},
    )["commentCreate"]
    if result.get("success") is not True or not result.get("comment"):
        raise RuntimeError(f"Linear comment create failed for {issue_id}")
    created = result["comment"]
    return {"action": "created", "comment": created}
