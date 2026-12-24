"""Policy engine tests."""
from __future__ import annotations

import pytest

from portage.policy import PolicyConfig, PolicyDenied, check_action, redact
from portage.schemas.actions import Click, Navigate, Target, Type


def test_navigate_allowed_when_host_in_allowlist() -> None:
    policy = PolicyConfig(allowed_hosts=frozenset({"127.0.0.1"}))
    check_action(Navigate(url="http://127.0.0.1:8081/inbox"), policy)


def test_navigate_denied_when_host_absent() -> None:
    policy = PolicyConfig(allowed_hosts=frozenset({"127.0.0.1"}))
    with pytest.raises(PolicyDenied):
        check_action(Navigate(url="https://evil.test/"), policy)


def test_navigate_unrestricted_when_no_allowlist() -> None:
    check_action(Navigate(url="https://example.test/"), PolicyConfig())


def test_benign_click_passes() -> None:
    check_action(
        Click(target=Target(role="button", name="Save draft")),
        PolicyConfig(),
    )


def test_consequential_click_requires_approver() -> None:
    policy = PolicyConfig()
    with pytest.raises(PolicyDenied):
        check_action(Click(target=Target(role="button", name="Send email")), policy)


def test_approver_can_allow_consequential() -> None:
    def approver(action, kind) -> bool:
        return "Send email" in action.target.name

    policy = PolicyConfig(approver=approver)
    check_action(Click(target=Target(role="button", name="Send email")), policy)


def test_approver_denial_blocks() -> None:
    policy = PolicyConfig(approver=lambda a, k: False)
    with pytest.raises(PolicyDenied):
        check_action(Click(target=Target(role="button", name="Delete record")), policy)


def test_type_also_checked_for_consequential_targets() -> None:
    # Hypothetical: typing into a "Charge amount" field would be consequential.
    policy = PolicyConfig()
    with pytest.raises(PolicyDenied):
        check_action(
            Type(target=Target(role="textbox", name="Charge amount"), text="100"),
            policy,
        )


def test_redact_hides_obvious_secrets() -> None:
    txt = "my key is gsk_abcdefghijklmnopqrstuvwxyz0123456789 and sk-" + "a" * 40
    out = redact(txt)
    assert "gsk_" not in out
    assert "sk-" not in out or "<redacted>" in out


def test_redact_bearer_header() -> None:
    txt = "Authorization: Bearer eyJhbGciOi.somepayload.andmore"
    out = redact(txt)
    assert "<redacted>" in out
