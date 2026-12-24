"""Browser executor subpackage."""
from portage.executor.executor import BrowserExecutor
from portage.executor.observation import format_snapshot, snapshot_page
from portage.executor.resolver import ResolutionFailure, Resolved, resolve

__all__ = [
    "BrowserExecutor",
    "ResolutionFailure",
    "Resolved",
    "format_snapshot",
    "resolve",
    "snapshot_page",
]
