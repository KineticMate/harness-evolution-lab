"""Static, self-contained HTML dashboard over the local artifact store (ADR-0009)."""

from hel.dashboard.site import BuildResult, build

__all__ = ["BuildResult", "build"]
