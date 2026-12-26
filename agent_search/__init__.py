"""Agent Search: find, inspect, open. Three calls, one job."""

from .engine import find, inspect, open_slice as open  # noqa: A004

__all__ = ["find", "inspect", "open"]
