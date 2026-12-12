"""
Sci-Hub CLI package.

A command-line tool for batch downloading academic papers from Sci-Hub.
"""

__version__ = "0.6.0"

from typing import TYPE_CHECKING

from .models import DownloadProgress, DownloadResult

if TYPE_CHECKING:
    from .client import SciHubClient

# Export commonly used classes and functions
__all__ = [
    "SciHubClient",
    "DownloadProgress",
    "DownloadResult",
]


def __getattr__(name: str):
    """Load the client only when callers use the public client interface."""
    if name == "SciHubClient":
        from .client import SciHubClient

        globals()[name] = SciHubClient
        return SciHubClient
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
