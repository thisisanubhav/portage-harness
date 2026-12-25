"""The action menu the model sees must match what the executor can do."""
from __future__ import annotations

from portage.runtime.prompts import build_system_prompt

_SHAPE = '{"kind": "screenshot"}'


def test_screenshot_absent_when_disabled() -> None:
    p = build_system_prompt(screenshots_enabled=False)
    assert _SHAPE not in p, "disabled run must not advertise screenshot"
    # The anti-speculation guidance stays regardless.
    assert "do not need a screenshot" in p


def test_screenshot_present_when_enabled() -> None:
    p = build_system_prompt(screenshots_enabled=True)
    assert _SHAPE in p, "enabled run must advertise screenshot"


def test_both_menus_render_without_stray_placeholders() -> None:
    for enabled in (True, False):
        p = build_system_prompt(screenshots_enabled=enabled)
        assert "{screenshot}" not in p  # .format() placeholder fully resolved
        # The other action shapes survive in both.
        for kind in ("navigate", "click", "type", "extract", "wait", "done"):
            assert f'"kind": "{kind}"' in p
