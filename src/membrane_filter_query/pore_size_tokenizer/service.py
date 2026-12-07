"""Service facade for pore-size and chemical entity tokenization."""

from __future__ import annotations

from typing import Any

from .contracts import MicronSpan, PoreTokenResult
from .micron_lexer import MicronLexer


class PoreSizeTokenizerService:
    """Stateless-safe tokenizer service with hot-updatable alias dictionaries."""

    def __init__(
        self,
        polymer_aliases: dict[str, list[str]],
        solvent_aliases: dict[str, list[str]],
        mesh_to_micron: dict[str, float],
    ) -> None:
        self._polymer_aliases = {k: list(v) for k, v in polymer_aliases.items()}
        self._solvent_aliases = {k: list(v) for k, v in solvent_aliases.items()}
        self._mesh_to_micron = {str(k): float(v) for k, v in mesh_to_micron.items()}
        self._lexer = MicronLexer(
            polymer_aliases=self._polymer_aliases,
            solvent_aliases=self._solvent_aliases,
            mesh_to_micron=self._mesh_to_micron,
        )

    @classmethod
    def from_config(cls, defaults_cfg: dict[str, Any]) -> "PoreSizeTokenizerService":
        """Build tokenizer service from filter_defaults.json structure."""
        return cls(
            polymer_aliases=defaults_cfg.get("polymer_aliases", {}),
            solvent_aliases=defaults_cfg.get("solvent_aliases", {}),
            mesh_to_micron=defaults_cfg.get("mesh_to_micron", {}),
        )

    def refresh_aliases(
        self,
        polymer_aliases: dict[str, list[str]] | None = None,
        solvent_aliases: dict[str, list[str]] | None = None,
    ) -> None:
        """Rebuild internal lexer when dictionary aliases are updated."""
        if polymer_aliases is not None:
            self._polymer_aliases = {k: list(v) for k, v in polymer_aliases.items()}
        if solvent_aliases is not None:
            self._solvent_aliases = {k: list(v) for k, v in solvent_aliases.items()}
        self._lexer = MicronLexer(
            polymer_aliases=self._polymer_aliases,
            solvent_aliases=self._solvent_aliases,
            mesh_to_micron=self._mesh_to_micron,
        )

    def tokenize(self, raw_query: str) -> PoreTokenResult:
        """Tokenize a raw laboratory filter search string with UTF-8 byte spans."""
        return self._lexer.tokenize(raw_query)

    def verify_byte_alignment(self, raw_query: str, spans: tuple[MicronSpan, ...]) -> bool:
        """Verify every span slices identical text in UTF-8 bytes and Python chars."""
        raw_bytes = raw_query.encode("utf-8")
        for span in spans:
            byte_sub = raw_bytes[span.raw_byte_start:span.raw_byte_end].decode("utf-8")
            char_sub = raw_query[span.raw_char_start:span.raw_char_end]
            if byte_sub != char_sub or byte_sub != span.raw_surface:
                return False
        return True
