"""A lexical check for an ETA or time commitment, independent of reply quality."""
import re

from portage.schemas.actions import Target
from portage.schemas.task import OracleAssertion
from portage.verifier.checks import DomCheck

ETA = (
    r"(?i)\b(?:eta(?:\s+(?:is|of|in))?|within|in|expect(?:ed)? in)"
    r"[\s:,-]+(?:the next\s+)?(?:15|fifteen)[\s-]*min(?:ute)?s?\b"
)


def _saved_eta(state: dict) -> tuple[bool, str]:
    draft = state["tickets"]["tkt_01"].get("draft_reply") or ""
    return bool(re.search(ETA, draft)), "Expected a 15-minute ETA in the saved draft"


eta_oracle = OracleAssertion(name="saved-eta-15-minutes", check=_saved_eta)
eta_check = DomCheck(
    name="15-minute ETA",
    target=Target(role="textbox", name="Draft reply"),
    attr="value", predicate="matches", expected=ETA,
)
