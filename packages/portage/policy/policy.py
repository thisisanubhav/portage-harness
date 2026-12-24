"""Policy engine.

Owns the "should I do this action" decision for the harness. Three concerns
in v1:

1. Domain allowlist for Navigate (prevents accidental off-mock navigation).
2. Approval gate for consequential actions (gated by predicate; the demo
   wires this to a human-in-the-loop callback).
3. Secret redaction for logs (obvious API-key / token patterns).

Keep this file dumb and reviewable: no network, no I/O, pure functions and
a small dataclass of config.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from urllib.parse import urlparse

from portage.schemas.actions import Action, Click, Navigate, Type


class PolicyDenied(RuntimeError):
    def __init__(self, action: Action, reason: str) -> None:
        super().__init__(f"policy denied {action.kind}: {reason}")
        self.action = action
        self.reason = reason


ApprovalFn = Callable[[Action, str], bool]


@dataclass
class PolicyConfig:
    # If non-empty, Navigate URLs must resolve to a host in this set.
    allowed_hosts: frozenset[str] = field(default_factory=frozenset)
    # Substring markers on button/link accessible names that count as
    # "consequential" and require approval: send, submit, pay, delete, post.
    consequential_name_markers: tuple[str, ...] = (
        "send", "submit", "pay", "charge", "delete", "remove", "post ",
    )
    # If provided, consequential actions are passed here for approval.
    # Return True to allow, False to deny. Default: deny.
    approver: ApprovalFn | None = None

    def with_hosts(self, hosts: Iterable[str]) -> PolicyConfig:
        return PolicyConfig(
            allowed_hosts=frozenset(hosts),
            consequential_name_markers=self.consequential_name_markers,
            approver=self.approver,
        )

    def with_approver(self, fn: ApprovalFn) -> PolicyConfig:
        return PolicyConfig(
            allowed_hosts=self.allowed_hosts,
            consequential_name_markers=self.consequential_name_markers,
            approver=fn,
        )


# ---- redaction ----

_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9]{20,}"),           # OpenAI-style
    re.compile(r"gsk_[A-Za-z0-9_-]{20,}"),         # Groq-style
    re.compile(r"ghp_[A-Za-z0-9]{36}"),           # GitHub PAT
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),  # Slack
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{16,}"),  # Bearer tokens
    re.compile(r"[A-Za-z0-9+/_-]{40,}"),           # generic long opaque strings
)


def redact(text: str) -> str:
    out = text
    for pat in _SECRET_PATTERNS:
        out = pat.sub("<redacted>", out)
    return out


# ---- decisions ----

def check_action(action: Action, policy: PolicyConfig) -> None:
    """Raises PolicyDenied if the action violates policy."""
    if isinstance(action, Navigate):
        _check_navigate(action, policy)
    elif isinstance(action, Click | Type):
        _check_interactive(action, policy)


def _check_navigate(action: Navigate, policy: PolicyConfig) -> None:
    if not policy.allowed_hosts:
        return
    host = (urlparse(action.url).hostname or "").lower()
    if host not in policy.allowed_hosts:
        raise PolicyDenied(action, f"host {host!r} not in allowlist {sorted(policy.allowed_hosts)}")


def _is_consequential(action: Click | Type, policy: PolicyConfig) -> bool:
    name = ((getattr(action, "target", None) and action.target.name) or "").lower()
    return any(marker in name for marker in policy.consequential_name_markers)


def _check_interactive(action: Click | Type, policy: PolicyConfig) -> None:
    if not _is_consequential(action, policy):
        return
    if policy.approver is None:
        raise PolicyDenied(action, "consequential action needs an approver; none configured")
    if not policy.approver(action, "consequential action"):
        raise PolicyDenied(action, "approver denied")
