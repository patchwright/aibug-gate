"""aibug-gate: provenance-pinned quality gate for AI-generated code.

Each lint rule is pinned to a real bug an AI code generator shipped, with the
upstream fix linked inline in every finding. The corpus grows as the gift-PR
fleet finds and fixes more real bugs.
"""

from __future__ import annotations

__version__ = "0.2.1"

from .runner import main  # noqa: E402  (re-exported for console_scripts)

__all__ = ["main", "__version__"]
