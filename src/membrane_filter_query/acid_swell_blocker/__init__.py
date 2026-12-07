"""Subpackage 4: chemical swelling/leaching blocker and incompatibility sheet generator."""

from .contracts import (
    SwellBlockDecision,
    SwellBlockRule,
    SwellInhibitionItem,
    SwellInhibitionSheet,
)
from .service import AcidSwellBlockerService

__all__ = [
    "AcidSwellBlockerService",
    "SwellBlockDecision",
    "SwellBlockRule",
    "SwellInhibitionItem",
    "SwellInhibitionSheet",
]
