"""Deterministic product-field signals for reranker score fusion.

The cross encoder remains the semantic relevance model.  This module adds a
small, auditable adjustment for exact product identifiers and variant fields so
near-duplicate product documents do not win merely because their prose is more
similar to the query.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any


_ASIN_RE = re.compile(r"(?<![A-Z0-9])B0[A-Z0-9]{8}(?![A-Z0-9])", re.I)
_SKU_RE = re.compile(
    r"(?<![A-Z0-9])(?=[A-Z0-9-]*\d)[A-Z]{2,}[A-Z0-9]*(?:-[A-Z0-9]+){1,4}(?![A-Z0-9])",
    re.I,
)

_FIELD_WEIGHTS = {
    "asin": (0.35, -0.45),
    "sku": (0.35, -0.45),
    "pack": (0.08, -0.12),
    "generation": (0.08, -0.12),
    "watt": (0.06, -0.10),
    "kelvin": (0.06, -0.10),
    "voltage": (0.03, -0.05),
    "color_mode": (0.05, -0.08),
    "remote_range": (0.12, -0.20),
    "product_type": (0.10, -0.15),
}

_CATALOG_FIELD_WEIGHTS = {
    "product_name": (0.25, -0.30),
    "category": (0.12, -0.15),
}


def _normalise(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").replace("–", "-").replace("—", "-")


def _numbers(pattern: str, text: str) -> set[str]:
    return {match.group(1).lstrip("0") or "0" for match in re.finditer(pattern, text, re.I)}


def extract_product_fields(text: str) -> dict[str, set[str]]:
    """Extract only explicit, high-precision product fields from text."""
    normalised = _normalise(text)
    lower = normalised.casefold()
    fields: dict[str, set[str]] = {}

    def put(name: str, values: set[str]) -> None:
        if values:
            fields[name] = values

    put("asin", {value.upper() for value in _ASIN_RE.findall(normalised)})
    put("sku", {value.upper() for value in _SKU_RE.findall(normalised)})
    put("watt", _numbers(r"(?<![\w.])(\d+(?:\.\d+)?)\s*w\b", lower))
    put("voltage", _numbers(r"(?<![\w.])(\d+(?:\.\d+)?)\s*v\b", lower))

    kelvin = _numbers(r"(?<![\w.])(\d{2,5})\s*k\b", lower)
    fields["kelvin"] = {str(int(value) * 100) if len(value) == 2 else value for value in kelvin} if kelvin else set()
    if not fields["kelvin"]:
        fields.pop("kelvin")

    packs = _numbers(r"(?<!\d)(\d+)\s*(?:-|\s)?(?:pack|pcs?|pieces?)\b", lower)
    packs.update(_numbers(r"(?<!\d)(\d+)\s*(?:支|套)", normalised))
    put("pack", packs)

    generations = _numbers(r"(?<!\d)(\d+)\s*代", normalised)
    word_generations = {"first": "1", "second": "2", "third": "3", "fourth": "4"}
    for word, value in word_generations.items():
        if re.search(rf"\b{word}(?:-generation| generation)\b", lower):
            generations.add(value)
    put("generation", generations)

    if re.search(r"\brgbw\b", lower):
        fields["color_mode"] = {"rgbw"}
    elif re.search(r"\brgb\b", lower):
        fields["color_mode"] = {"rgb"}

    ranges: set[str] = set()
    if re.search(r"short[- ]range|near[- ]range|近程|no more than 19 inches|launch distance is shorter", lower):
        ranges.add("short")
    if re.search(r"long[- ]range|far[- ]range|远程|about 59\s*ft|launch distance is wider", lower):
        ranges.add("long")
    put("remote_range", ranges)

    variants: set[str] = set()
    if re.search(r"light[- ]?sensor|photocell|光感", lower):
        variants.add("light_sensor")
    put("special_variant", variants)
    put("product_type", _extract_product_types(lower))
    return fields


def _extract_product_types(text: str) -> set[str]:
    types: set[str] = set()
    patterns = {
        "remote_control": r"remote control(?:ler)?|\bremote\b|遥控器",
        "connector": r"fastlock|wire connector|连接器",
        "transformer": r"transformer|变压器",
        "power_supply": r"power supply|电源",
        "spotlight": r"spotlight|spot light|聚光灯",
        "pond_light": r"pond light|underwater light|水底灯",
    }
    for name, pattern in patterns.items():
        if re.search(pattern, text, re.I):
            types.add(name)
    return types


def candidate_identity_text(candidate: dict[str, Any]) -> str:
    """Build bounded product identity text from fields already stored in a chunk."""
    metadata = candidate.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}
    parts = [
        str(candidate.get("doc_id") or ""),
        str(metadata.get("row_label") or ""),
        str(metadata.get("attribute_name") or ""),
        str(metadata.get("attribute_value") or ""),
        str(candidate.get("text") or "")[:1200],
    ]
    return "\n".join(part for part in parts if part)


def _catalog_rows(text: str) -> dict[str, str]:
    rows: dict[str, str] = {}
    for line in _normalise(text).splitlines():
        match = re.match(r"^\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|$", line)
        if not match:
            continue
        key, value = match.group(1).strip(), match.group(2).strip()
        if key not in {"属性", "---"} and value != "---":
            rows[key] = value
    return rows


def _requested_catalog_fields(query: str) -> dict[str, str]:
    normalised = _normalise(query)
    requested: dict[str, str] = {}
    patterns = {
        "product_name": r"product\s+name\s*['\"]([^'\"]+)['\"]",
        "category": r"category\s*['\"]([^'\"]+)['\"]",
    }
    for field, pattern in patterns.items():
        match = re.search(pattern, normalised, re.I)
        if match:
            requested[field] = match.group(1).strip()
    return requested


def _normalised_value(value: str) -> str:
    return re.sub(r"\s+", "", _normalise(value).casefold())


def product_field_adjustment(query: str, candidate: dict[str, Any]) -> dict[str, Any]:
    """Return an additive score adjustment plus auditable matches/conflicts."""
    query_fields = extract_product_fields(query)
    candidate_fields = extract_product_fields(candidate_identity_text(candidate))
    # Product type must describe the candidate entity itself.  Feature prose in
    # a lamp document may mention a remote control but does not make that chunk
    # a remote-control product document.
    metadata = candidate.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}
    primary_identity = "\n".join((
        str(candidate.get("doc_id") or ""),
        str(metadata.get("row_label") or ""),
    ))
    primary_types = _extract_product_types(_normalise(primary_identity).casefold())
    if primary_types:
        candidate_fields["product_type"] = primary_types
    else:
        candidate_fields.pop("product_type", None)
    adjustment = 0.0
    matches: dict[str, list[str]] = {}
    conflicts: dict[str, dict[str, list[str]]] = {}

    for field, (match_weight, conflict_weight) in _FIELD_WEIGHTS.items():
        query_values = query_fields.get(field, set())
        candidate_values = candidate_fields.get(field, set())
        if not query_values or not candidate_values:
            continue
        overlap = query_values.intersection(candidate_values)
        if overlap:
            adjustment += match_weight
            matches[field] = sorted(overlap)
        else:
            adjustment += conflict_weight
            conflicts[field] = {
                "query": sorted(query_values), "candidate": sorted(candidate_values),
            }

    query_variants = query_fields.get("special_variant", set())
    candidate_variants = candidate_fields.get("special_variant", set())
    if query_variants:
        overlap = query_variants.intersection(candidate_variants)
        if overlap:
            adjustment += 0.05
            matches["special_variant"] = sorted(overlap)
        elif candidate_variants:
            adjustment -= 0.08
            conflicts["special_variant"] = {
                "query": sorted(query_variants), "candidate": sorted(candidate_variants),
            }
    elif query_fields and candidate_variants:
        # Prefer the base model when the customer supplied other exact fields
        # but did not request a marked special variant (for example 光感款).
        adjustment -= 0.025
        conflicts["unrequested_special_variant"] = {
            "query": [], "candidate": sorted(candidate_variants),
        }

    requested_catalog = _requested_catalog_fields(query)
    catalog = _catalog_rows(str(candidate.get("text") or ""))
    candidate_catalog = {
        "product_name": catalog.get("产品名称", ""),
        "category": catalog.get("二级分类") or catalog.get("一级分类", ""),
    }
    for field, query_value in requested_catalog.items():
        candidate_value = candidate_catalog.get(field, "")
        if not candidate_value:
            continue
        match_weight, conflict_weight = _CATALOG_FIELD_WEIGHTS[field]
        if _normalised_value(query_value) == _normalised_value(candidate_value):
            adjustment += match_weight
            matches[field] = [candidate_value]
        else:
            adjustment += conflict_weight
            conflicts[field] = {"query": [query_value], "candidate": [candidate_value]}
        query_fields[field] = {query_value}

    return {
        "adjustment": round(adjustment, 6),
        "matches": matches,
        "conflicts": conflicts,
        "query_fields": {key: sorted(value) for key, value in query_fields.items()},
    }

