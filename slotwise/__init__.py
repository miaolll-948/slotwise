"""Slotwise: meeting slots that survive time zones (Precision lane)."""

from .errors import SlotwiseError
from .solver import solve

__all__ = ["SlotwiseError", "solve"]
__version__ = "0.1.0"
