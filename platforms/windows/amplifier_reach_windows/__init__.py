"""Native Windows desktop adapter; no WSL or model runtime required."""

from .backend import WindowsBackend

__all__ = ["WindowsBackend"]
