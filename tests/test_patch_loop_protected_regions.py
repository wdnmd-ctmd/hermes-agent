from __future__ import annotations

from pathlib import Path

import patch_loop
from patch_loop import (
    ProtectedRegionDecision,
    ProtectedRegionRule,
    evaluate_protected_region,
    protected_region_json_schema,
)


def test_public_api_is_exported_from_patch_loop():
    assert ProtectedRegionRule
    assert ProtectedRegionDecision
    assert callable(evaluate_protected_region)
    assert callable(protected_region_json_schema)
    assert {
        "ProtectedRegionRule",
        "ProtectedRegionDecision",
        "evaluate_protected_region",
        "protected_region_json_schema",
    }.issubset(patch_loop.__all__)


def test_direct_mutations_to_protected_regions_are_blocked():
    cases = [
        ("/policy/rules/default", "add", "/policy"),
        ("/secrets/api_key", "replace", "/secrets"),
        ("/event_log/metadata/sequence", "remove", "/event_log/metadata"),
        ("/kernel/metadata/version", "add", "/kernel/metadata"),
        ("/verifications/by_id/check-1", "replace", "/verifications"),
        ("/runtime/config/model", "remove", "/runtime/config"),
    ]

    for path, operation, expected_prefix in cases:
        decision = evaluate_protected_region(path, operation)

        assert decision.allowed is False
        assert decision.matched_prefix == expected_prefix
        assert decision.matched_rule
        assert decision.blockers
        assert expected_prefix in decision.blockers[0]


def test_read_like_operations_under_protected_regions_are_allowed():
    for operation in ("read", "test", "inspect"):
        decision = evaluate_protected_region("/secrets/api_key", operation)

        assert decision.allowed is True
        assert decision.normalized_operation == operation
        assert decision.matched_prefix == "/secrets"
        assert decision.status == "allowed"


def test_foundry_intake_direct_and_unscoped_proposals_are_not_allowed():
    direct = evaluate_protected_region("/foundry/intakes", "add")
    proposed = evaluate_protected_region("/foundry/intakes", "propose_add")

    assert direct.allowed is False
    assert direct.status in {"blocked", "requires_scope"}
    assert direct.matched_prefix == "/foundry/intakes"
    assert proposed.allowed is False
    assert proposed.status == "requires_scope"
    assert proposed.matched_prefix == "/foundry/intakes"


def test_foundry_intake_proposal_with_dict_scope_is_allowed():
    decision = evaluate_protected_region(
        "/foundry/intakes",
        "propose_add",
        actor_scope={"allowed_regions": ["/foundry/intakes"]},
    )

    assert decision.allowed is True
    assert decision.status == "allowed"
    assert decision.matched_prefix == "/foundry/intakes"


def test_foundry_intake_child_proposal_with_sequence_scope_is_allowed():
    decision = evaluate_protected_region(
        "/foundry/intakes/foo",
        "propose_add",
        actor_scope=["/foundry/intakes"],
    )

    assert decision.allowed is True
    assert decision.status == "allowed"
    assert decision.matched_prefix == "/foundry/intakes"


def test_foundry_intake_child_scope_allows_only_that_child_region():
    allowed = evaluate_protected_region(
        "/foundry/intakes/foo/item",
        "propose_add",
        actor_scope=["/foundry/intakes/foo"],
    )
    sibling = evaluate_protected_region(
        "/foundry/intakes/bar",
        "propose_add",
        actor_scope=["/foundry/intakes/foo"],
    )

    assert allowed.allowed is True
    assert allowed.status == "allowed"
    assert allowed.matched_prefix == "/foundry/intakes"
    assert sibling.allowed is False
    assert sibling.status == "requires_scope"
    assert sibling.matched_prefix == "/foundry/intakes"


def test_foundry_intake_proposals_reject_broad_ancestor_scopes():
    for scope in (["/foundry"], ["/"]):
        decision = evaluate_protected_region(
            "/foundry/intakes",
            "propose_add",
            actor_scope=scope,
        )

        assert decision.allowed is False
        assert decision.status == "requires_scope"
        assert decision.matched_prefix == "/foundry/intakes"
        assert decision.blockers


def test_foundry_intake_proposal_with_unrelated_scope_is_blocked():
    decision = evaluate_protected_region(
        "/foundry/intakes",
        "propose_add",
        actor_scope={"region_allowlist": ["/memory/page_table"]},
    )

    assert decision.allowed is False
    assert decision.status == "requires_scope"
    assert decision.matched_prefix == "/foundry/intakes"
    assert decision.blockers


def test_protected_regions_override_proposal_allowlists():
    decision = evaluate_protected_region(
        "/secrets/new",
        "propose_add",
        actor_scope={"allowed_regions": ["/secrets"]},
    )

    assert decision.allowed is False
    assert decision.status == "blocked"
    assert decision.matched_prefix == "/secrets"


def test_invalid_paths_are_blocked():
    for path in ("policy/rules", "/policy/../secrets"):
        decision = evaluate_protected_region(path, "replace")

        assert decision.allowed is False
        assert decision.status == "invalid"
        assert decision.blockers


def test_operation_normalization_is_deterministic():
    decision = evaluate_protected_region("/policy/rules/default", " REPLACE ")

    assert decision.allowed is False
    assert decision.operation == " REPLACE "
    assert decision.normalized_operation == "replace"
    assert decision.matched_prefix == "/policy"


def test_protected_region_json_schema_contains_public_model_titles():
    schema = protected_region_json_schema()
    text = str(schema)

    assert "ProtectedRegionRule" in text
    assert "ProtectedRegionDecision" in text


def test_module_does_not_introduce_runtime_or_io_behaviors():
    source = Path("patch_loop/protected_regions.py").read_text(encoding="utf-8")

    forbidden_literals = [
        "subprocess",
        "requests",
        "default_patch_log_path",
        "run_agent",
        "model_tools",
        "service_restart",
    ]
    for literal in forbidden_literals:
        assert literal not in source
