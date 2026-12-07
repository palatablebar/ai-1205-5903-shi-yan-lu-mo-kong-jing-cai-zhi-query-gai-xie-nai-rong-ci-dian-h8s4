"""Data contracts for pore-size tokenization and UTF-8 byte-offset alignment."""

from __future__ import annotations

from dataclasses import dataclass, field


class PoreNormalizationError(ValueError):
    """Raised when a query cannot be safely tokenized or violates encoding invariants."""


@dataclass(frozen=True)
class MicronSpan:
    """Single extracted token with exact raw UTF-8 byte and character offsets."""

    kind: str  # PORE_UM | DIAMETER_MM | POLYMER | SOLVENT | FILTER_DEVICE | MESH
    normalized_value: str
    numeric_value: float | None
    raw_surface: str
    raw_char_start: int
    raw_char_end: int
    raw_byte_start: int
    raw_byte_end: int

    def to_dict(self) -> dict[str, object]:
        """Serialize span to a JSON-compatible dictionary."""
        return {
            "kind": self.kind,
            "normalized_value": self.normalized_value,
            "numeric_value": self.numeric_value,
            "raw_surface": self.raw_surface,
            "raw_char_start": self.raw_char_start,
            "raw_char_end": self.raw_char_end,
            "raw_byte_start": self.raw_byte_start,
            "raw_byte_end": self.raw_byte_end,
        }


@dataclass(frozen=True)
class RawTextNormalizationInfo:
    """Diagnostic metadata describing fullwidth, Greek, and superscript folding."""

    raw_text: str
    normalized_text: str
    raw_utf8_bytes: int
    had_fullwidth: bool
    had_greek_micro: bool
    had_superscript: bool

    def to_dict(self) -> dict[str, object]:
        """Serialize normalization metadata."""
        return {
            "raw_text": self.raw_text,
            "normalized_text": self.normalized_text,
            "raw_utf8_bytes": self.raw_utf8_bytes,
            "had_fullwidth": self.had_fullwidth,
            "had_greek_micro": self.had_greek_micro,
            "had_superscript": self.had_superscript,
        }


@dataclass(frozen=True)
class PoreTokenResult:
    """Complete structured output from the pore-size and chemical lexer."""

    raw_query: str
    normalized_query: str
    norm_info: RawTextNormalizationInfo
    spans: tuple[MicronSpan, ...] = field(default_factory=tuple)
    pore_um_values: tuple[float, ...] = field(default_factory=tuple)
    diameter_mm_values: tuple[float, ...] = field(default_factory=tuple)
    polymers: tuple[str, ...] = field(default_factory=tuple)
    hydrophilicity_hint: str | None = None
    solvent_terms: tuple[str, ...] = field(default_factory=tuple)
    sterile_requested: bool = False
    is_empty_or_whitespace: bool = False
    membrane_signal_score: float = 0.0

    def primary_pore_um(self) -> float | None:
        """Return the primary parsed pore diameter in micrometers, if present."""
        return self.pore_um_values[0] if self.pore_um_values else None

    def primary_diameter_mm(self) -> float | None:
        """Return the primary filter housing/disc diameter in millimeters, if present."""
        return self.diameter_mm_values[0] if self.diameter_mm_values else None

    def to_dict(self) -> dict[str, object]:
        """Serialize token result for downstream services and API responses."""
        return {
            "raw_query": self.raw_query,
            "normalized_query": self.normalized_query,
            "norm_info": self.norm_info.to_dict(),
            "spans": [s.to_dict() for s in self.spans],
            "pore_um_values": list(self.pore_um_values),
            "diameter_mm_values": list(self.diameter_mm_values),
            "polymers": list(self.polymers),
            "hydrophilicity_hint": self.hydrophilicity_hint,
            "solvent_terms": list(self.solvent_terms),
            "sterile_requested": self.sterile_requested,
            "is_empty_or_whitespace": self.is_empty_or_whitespace,
            "membrane_signal_score": round(self.membrane_signal_score, 4),
        }
