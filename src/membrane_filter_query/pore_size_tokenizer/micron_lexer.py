"""Byte-aligned fullwidth/Greek/superscript lexer for membrane filter queries."""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

from .contracts import MicronSpan, PoreNormalizationError, PoreTokenResult, RawTextNormalizationInfo

SUPERSCRIPT_MAP: dict[str, str] = {
    "⁰": "0",
    "¹": "1",
    "²": "2",
    "³": "3",
    "⁴": "4",
    "⁵": "5",
    "⁶": "6",
    "⁷": "7",
    "⁸": "8",
    "⁹": "9",
    "⁻": "-",
    "⁺": "+",
}

GREEK_MICRO_CHARS: frozenset[str] = frozenset({"\u03bc", "\u00b5", "㎛"})

FILTER_DEVICE_KEYWORDS: tuple[str, ...] = (
    "针头滤器",
    "针头式过滤器",
    "针头过滤器",
    "微孔滤膜",
    "滤膜",
    "滤器",
    "过滤器",
    "除菌过滤",
    "除菌级",
    "syringe filter",
    "membrane",
    "filter",
)

NON_FILTER_PENALTY_KEYWORDS: tuple[str, ...] = (
    "离心管",
    "移液器吸头",
    "移液枪吸头",
    "吸头",
    "烧杯",
    "量筒",
    "培养皿",
    "比色皿",
    "centrifuge tube",
    "pipette tip",
)

SCIENTIFIC_PORE_RE = re.compile(
    r"(?<!\d)(\d+(?:\.\d+)?)\s*(?:x|\*)\s*10\^([+-]?\d+)\s*m\b",
    re.IGNORECASE,
)
MICRON_PORE_RE = re.compile(
    r"(?<!\d)(\d+(?:\.\d+)?)\s*(um|micron|microns|微米)",
    re.IGNORECASE,
)
NANOMETER_PORE_RE = re.compile(
    r"(?<!\d)(\d+(?:\.\d+)?)\s*(nm|纳米)",
    re.IGNORECASE,
)
MESH_RE = re.compile(r"(?<!\d)(\d{2,4})\s*(目|mesh)", re.IGNORECASE)
DIAMETER_MM_RE = re.compile(r"(?<!\d)(\d+(?:\.\d+)?)\s*(mm|毫米)", re.IGNORECASE)


def _fold_char(ch: str) -> tuple[str, bool, bool, bool]:
    """Fold one raw character into ASCII-normalized lowercase while flagging anomalies."""
    is_fullwidth = 0xFF01 <= ord(ch) <= 0xFF5E or ch in {"　", "．"}
    is_greek = ch in GREEK_MICRO_CHARS
    is_super = ch in SUPERSCRIPT_MAP

    if ch == "\u03bc" or ch == "\u00b5":
        return "u", is_fullwidth, True, is_super
    if ch == "㎛":
        return "um", is_fullwidth, True, is_super
    if ch == "㎜":
        return "mm", is_fullwidth, is_greek, is_super
    if ch == "×":
        return "x", is_fullwidth, is_greek, is_super
    if ch == "．":
        return ".", True, is_greek, is_super
    if ch in SUPERSCRIPT_MAP:
        mapped = SUPERSCRIPT_MAP[ch]
        if mapped in {"2", "3"}:
            return f"^{mapped}", is_fullwidth, is_greek, True
        return mapped, is_fullwidth, is_greek, True

    nfkc = unicodedata.normalize("NFKC", ch).lower()
    if nfkc in {"\u03bc", "\u00b5"}:
        return "u", is_fullwidth, True, is_super
    return nfkc, is_fullwidth, is_greek, is_super


class MicronLexer:
    """Tokenizes laboratory filter queries while preserving exact UTF-8 byte offsets."""

    def __init__(
        self,
        polymer_aliases: dict[str, list[str]],
        solvent_aliases: dict[str, list[str]],
        mesh_to_micron: dict[str, float],
    ) -> None:
        self.polymer_lookup: list[tuple[str, str]] = []
        for canon, aliases in polymer_aliases.items():
            for alias in aliases:
                self.polymer_lookup.append((alias.lower(), canon))
        self.polymer_lookup.sort(key=lambda item: (-len(item[0]), item[1]))

        self.solvent_lookup: list[tuple[str, str]] = []
        for canon, aliases in solvent_aliases.items():
            for alias in aliases:
                self.solvent_lookup.append((alias.lower(), canon))
        self.solvent_lookup.sort(key=lambda item: (-len(item[0]), item[1]))

        self.mesh_to_micron = {int(k): float(v) for k, v in mesh_to_micron.items()}

    def build_alignment(
        self, raw_text: str
    ) -> tuple[str, list[tuple[int, int]], list[int], list[int], RawTextNormalizationInfo]:
        """Normalize raw_text and return norm_idx -> raw char/byte projection tables."""
        if not isinstance(raw_text, str):
            raise PoreNormalizationError("raw_text must be a string")

        raw_bytes = raw_text.encode("utf-8")
        char_byte_starts: list[int] = []
        char_byte_ends: list[int] = []
        byte_cursor = 0
        for ch in raw_text:
            blen = len(ch.encode("utf-8"))
            char_byte_starts.append(byte_cursor)
            byte_cursor += blen
            char_byte_ends.append(byte_cursor)

        norm_parts: list[str] = []
        norm_to_raw_char: list[tuple[int, int]] = []
        had_fullwidth = False
        had_greek = False
        had_super = False

        for idx, ch in enumerate(raw_text):
            folded, fw, gk, sp = _fold_char(ch)
            # Re-attach ^-exponent when raw text uses superscript minus before superscript digits
            if sp and ch in {"²", "³"} and norm_parts and norm_parts[-1] == "-":
                folded = SUPERSCRIPT_MAP[ch]
            had_fullwidth = had_fullwidth or fw
            had_greek = had_greek or gk
            had_super = had_super or sp
            for sub_ch in folded:
                norm_parts.append(sub_ch)
                norm_to_raw_char.append((idx, idx + 1))

        # Normalize 10^-7 style tokens: insert '^' before '-' when preceded by '10'
        normalized_text = "".join(norm_parts)
        info = RawTextNormalizationInfo(
            raw_text=raw_text,
            normalized_text=normalized_text,
            raw_utf8_bytes=len(raw_bytes),
            had_fullwidth=had_fullwidth,
            had_greek_micro=had_greek,
            had_superscript=had_super,
        )
        return normalized_text, norm_to_raw_char, char_byte_starts, char_byte_ends, info

    def _project_span(
        self,
        raw_text: str,
        raw_bytes: bytes,
        norm_start: int,
        norm_end: int,
        norm_to_raw_char: list[tuple[int, int]],
        char_byte_starts: list[int],
        char_byte_ends: list[int],
        kind: str,
        normalized_value: str,
        numeric_value: float | None,
    ) -> MicronSpan:
        raw_c_start = norm_to_raw_char[norm_start][0]
        raw_c_end = norm_to_raw_char[norm_end - 1][1]
        raw_b_start = char_byte_starts[raw_c_start]
        raw_b_end = char_byte_ends[raw_c_end - 1]
        raw_surface = raw_text[raw_c_start:raw_c_end]
        decoded_slice = raw_bytes[raw_b_start:raw_b_end].decode("utf-8")
        if decoded_slice != raw_surface:
            raise PoreNormalizationError(
                f"Byte offset alignment mismatch: {decoded_slice!r} != {raw_surface!r}"
            )
        return MicronSpan(
            kind=kind,
            normalized_value=normalized_value,
            numeric_value=numeric_value,
            raw_surface=raw_surface,
            raw_char_start=raw_c_start,
            raw_char_end=raw_c_end,
            raw_byte_start=raw_b_start,
            raw_byte_end=raw_b_end,
        )

    def _find_keyword_spans(
        self,
        norm_text: str,
        patterns: Iterable[tuple[str, str]],
        kind: str,
    ) -> list[tuple[int, int, str]]:
        hits: list[tuple[int, int, str]] = []
        occupied: list[tuple[int, int]] = []
        for surface, canon in patterns:
            start = 0
            while True:
                idx = norm_text.find(surface, start)
                if idx == -1:
                    break
                end = idx + len(surface)
                is_ascii_word = surface.isascii() and surface.replace("-", "").isalnum()
                if is_ascii_word:
                    left_ok = idx == 0 or not norm_text[idx - 1].isascii() or not norm_text[idx - 1].isalnum()
                    right_ok = end == len(norm_text) or not norm_text[end].isascii() or not norm_text[end].isalnum()
                    if not (left_ok and right_ok):
                        start = idx + 1
                        continue
                overlaps = any(not (end <= s or idx >= e) for s, e in occupied)
                if not overlaps:
                    hits.append((idx, end, canon))
                    occupied.append((idx, end))
                start = end
        return hits

    def tokenize(self, raw_text: str) -> PoreTokenResult:
        """Extract byte-aligned pore sizes, diameters, polymers, and solvent mentions."""
        if not raw_text or not raw_text.strip():
            empty_info = RawTextNormalizationInfo(
                raw_text=raw_text or "",
                normalized_text="",
                raw_utf8_bytes=len((raw_text or "").encode("utf-8")),
                had_fullwidth=False,
                had_greek_micro=False,
                had_superscript=False,
            )
            return PoreTokenResult(
                raw_query=raw_text or "",
                normalized_query="",
                norm_info=empty_info,
                is_empty_or_whitespace=True,
                membrane_signal_score=0.0,
            )

        norm_raw, norm_to_raw_char, char_b_starts, char_b_ends, info = self.build_alignment(raw_text)
        raw_bytes = raw_text.encode("utf-8")
        # Support 10-7m when superscript minus folded directly after 10
        sci_text = re.sub(r"10(-\d+m\b)", r"10^\1", norm_raw)
        # Keep alignment indices only on norm_raw; detect scientific pattern on norm_raw directly
        sci_direct_re = re.compile(
            r"(?<!\d)(\d+(?:\.\d+)?)\s*(?:x|\*)\s*10\^?([+-]?\d+)\s*m\b",
            re.IGNORECASE,
        )
        spans: list[MicronSpan] = []
        pore_values: list[float] = []
        diameter_values: list[float] = []
        occupied_ranges: list[tuple[int, int]] = []

        for m in sci_direct_re.finditer(norm_raw):
            coeff = float(m.group(1))
            exp = int(m.group(2))
            um_val = round(coeff * (10.0 ** exp) * 1_000_000.0, 6)
            occupied_ranges.append((m.start(), m.end()))
            pore_values.append(um_val)
            spans.append(
                self._project_span(
                    raw_text, raw_bytes, m.start(), m.end(),
                    norm_to_raw_char, char_b_starts, char_b_ends,
                    "PORE_UM", f"{um_val}um", um_val,
                )
            )

        for m in MICRON_PORE_RE.finditer(norm_raw):
            if any(not (m.end() <= s or m.start() >= e) for s, e in occupied_ranges):
                continue
            um_val = round(float(m.group(1)), 6)
            occupied_ranges.append((m.start(), m.end()))
            pore_values.append(um_val)
            spans.append(
                self._project_span(
                    raw_text, raw_bytes, m.start(), m.end(),
                    norm_to_raw_char, char_b_starts, char_b_ends,
                    "PORE_UM", f"{um_val}um", um_val,
                )
            )

        for m in NANOMETER_PORE_RE.finditer(norm_raw):
            nm_val = float(m.group(1))
            um_val = round(nm_val / 1000.0, 6)
            pore_values.append(um_val)
            spans.append(
                self._project_span(
                    raw_text, raw_bytes, m.start(), m.end(),
                    norm_to_raw_char, char_b_starts, char_b_ends,
                    "PORE_UM", f"{um_val}um", um_val,
                )
            )

        for m in MESH_RE.finditer(norm_raw):
            mesh_num = int(m.group(1))
            um_val = self.mesh_to_micron.get(mesh_num, round(15000.0 / max(1, mesh_num), 2))
            pore_values.append(um_val)
            spans.append(
                self._project_span(
                    raw_text, raw_bytes, m.start(), m.end(),
                    norm_to_raw_char, char_b_starts, char_b_ends,
                    "MESH", f"{mesh_num}mesh->{um_val}um", um_val,
                )
            )

        for m in DIAMETER_MM_RE.finditer(norm_raw):
            mm_val = round(float(m.group(1)), 3)
            diameter_values.append(mm_val)
            spans.append(
                self._project_span(
                    raw_text, raw_bytes, m.start(), m.end(),
                    norm_to_raw_char, char_b_starts, char_b_ends,
                    "DIAMETER_MM", f"{mm_val}mm", mm_val,
                )
            )

        polymers: list[str] = []
        for s_idx, e_idx, canon in self._find_keyword_spans(norm_raw, self.polymer_lookup, "POLYMER"):
            if canon not in polymers:
                polymers.append(canon)
            spans.append(
                self._project_span(
                    raw_text, raw_bytes, s_idx, e_idx,
                    norm_to_raw_char, char_b_starts, char_b_ends,
                    "POLYMER", canon, None,
                )
            )

        solvent_terms: list[str] = []
        for s_idx, e_idx, canon in self._find_keyword_spans(norm_raw, self.solvent_lookup, "SOLVENT"):
            if canon not in solvent_terms:
                solvent_terms.append(canon)
            spans.append(
                self._project_span(
                    raw_text, raw_bytes, s_idx, e_idx,
                    norm_to_raw_char, char_b_starts, char_b_ends,
                    "SOLVENT", canon, None,
                )
            )

        device_hits = 0
        for kw in FILTER_DEVICE_KEYWORDS:
            idx = norm_raw.find(kw)
            if idx != -1:
                device_hits += 1
                spans.append(
                    self._project_span(
                        raw_text, raw_bytes, idx, idx + len(kw),
                        norm_to_raw_char, char_b_starts, char_b_ends,
                        "FILTER_DEVICE", kw, None,
                    )
                )

        penalty_hits = sum(1 for kw in NON_FILTER_PENALTY_KEYWORDS if kw in norm_raw)
        hydro_hint = None
        if "亲水" in norm_raw or "hydrophilic" in norm_raw:
            hydro_hint = "HYDROPHILIC"
        elif "疏水" in norm_raw or "hydrophobic" in norm_raw:
            hydro_hint = "HYDROPHOBIC"

        sterile_requested = any(
            marker in norm_raw for marker in ("除菌", "无菌", "sterile", "支原体")
        ) or any(p <= 0.22 for p in pore_values)

        signal = 0.0
        if pore_values:
            signal += 0.38
        if polymers:
            signal += 0.34
        if diameter_values:
            signal += 0.16
        if device_hits > 0:
            signal += 0.24
        if solvent_terms:
            signal += 0.12
        if penalty_hits > 0:
            signal -= 0.75 * penalty_hits
        signal = max(0.0, min(1.0, signal))

        spans.sort(key=lambda sp: (sp.raw_byte_start, sp.raw_byte_end, sp.kind))
        _ = sci_text  # kept for clarity of scientific normalization trace
        return PoreTokenResult(
            raw_query=raw_text,
            normalized_query=norm_raw,
            norm_info=info,
            spans=tuple(spans),
            pore_um_values=tuple(pore_values),
            diameter_mm_values=tuple(diameter_values),
            polymers=tuple(polymers),
            hydrophilicity_hint=hydro_hint,
            solvent_terms=tuple(solvent_terms),
            sterile_requested=sterile_requested,
            is_empty_or_whitespace=False,
            membrane_signal_score=signal,
        )
