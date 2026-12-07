"""Subpackage 2: deterministic polymer-solvent chemical compatibility normalization."""

from .contracts import (
    CompatRule,
    CompatVerdict,
    PolymerCompatResult,
    SolventChemicalProfile,
)
from .service import PolymerCompatNormService

__all__ = [
    "CompatRule",
    "CompatVerdict",
    "PolymerCompatNormService",
    "PolymerCompatResult",
    "SolventChemicalProfile",
]
