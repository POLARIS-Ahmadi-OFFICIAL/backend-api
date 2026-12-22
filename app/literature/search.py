"""Local literature retrieval logic. This module owns query tokenising and stopword
lists, lexical ranking of evidence documents, ontology-based query planning and
matching, the cached reading of paper summaries, and small text helpers for
titles, excerpts and search-query normalisation.
"""

from __future__ import annotations

import difflib
import json
import math
import os
import re
from pathlib import Path
from typing import Any

EVIDENCE_QUERY_STOPWORDS = {
    "about", "according", "also", "analysis", "and", "answer", "are", "based", "can",
    "been", "being", "between", "could", "direct", "does", "evidence", "experiment",
    "experiments", "explain", "for", "formation", "from", "further", "have", "having",
    "continue", "exploring", "how", "hypothesis", "hypothesized", "idea", "identify", "interpretation", "into", "literature",
    "mechanism", "mechanistic", "needed", "paper", "papers", "possible", "promote",
    "question", "report", "reported", "research", "result", "results", "say", "should", "systematic",
    "show", "studies", "study", "support", "test", "testing", "that", "the", "their", "type",
    "them", "there", "these", "this", "through", "under", "use", "used", "using",
    "underlying", "what", "when", "where", "whether", "which", "while", "with", "would",
}

QUERY_GENERIC_TERMS = {
    "approach", "change", "changes", "effect", "effects", "impact", "improve", "improved",
    "material", "materials", "property", "properties", "quality", "system", "systems", "variation",
}

QUERY_GENERIC_CONCEPTS = {
    "characterization", "device", "experimental", "performance", "processing", "stability", "structural",
}

QUERY_GENERIC_MATCHES = {
    "alpha phase", "black phase", "device", "film", "films", "material", "materials", "performance",
    "perovskite", "perovskites", "phase", "processing", "stability",
}

_ONTOLOGY_CACHE: dict[str, tuple[tuple, list[dict[str, Any]]]] = {}

_SUMMARY_CACHE: dict[str, dict[str, tuple[float, str]]] = {}


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _read_summaries_cached(summaries_dir: Path) -> list[tuple[Path, str]]:
    """Return (path, text) for every summary, re-reading only files whose mtime changed."""
    if not summaries_dir.is_dir():
        return []
    previous = _SUMMARY_CACHE.get(str(summaries_dir), {})
    current: dict[str, tuple[float, str]] = {}
    result: list[tuple[Path, str]] = []
    with os.scandir(summaries_dir) as entries:
        for entry in entries:
            if not entry.name.endswith("_summary.txt") or not entry.is_file():
                continue
            mtime = entry.stat().st_mtime
            hit = previous.get(entry.name)
            if hit and hit[0] == mtime:
                text = hit[1]
            else:
                text = Path(entry.path).read_text(encoding="utf-8", errors="ignore")
            current[entry.name] = (mtime, text)
            result.append((Path(entry.path), text))
    _SUMMARY_CACHE[str(summaries_dir)] = current
    result.sort(key=lambda item: item[0].name)
    return result


def _evidence_terms(query: str) -> list[str]:
    raw_terms = re.findall(r"[A-Za-z0-9][A-Za-z0-9+]{1,}", str(query or ""))
    terms: list[str] = []
    seen: set[str] = set()
    for raw in raw_terms:
        term = raw.lower().strip("+")
        keep_short = any(char.isdigit() for char in term) or raw.isupper()
        if (len(term) < 3 and not keep_short) or term in EVIDENCE_QUERY_STOPWORDS or term in seen:
            continue
        seen.add(term)
        terms.append(term)
    return terms


def _normalized_phrase(value: str) -> str:
    value = re.sub(r"<[^>]+>", " ", str(value or ""))
    value = (
        value.replace("α", " alpha ").replace("β", " beta ").replace("γ", " gamma ")
        .replace("δ", " delta ").replace("Δ", " delta ")
    )
    value = re.sub(r"[^A-Za-z0-9+]+", " ", value.lower())
    return " ".join(value.split())


def _phrase_present(text: str, phrase: str) -> bool:
    normalized_text = f" {_normalized_phrase(text)} "
    normalized_phrase = _normalized_phrase(phrase)
    return bool(normalized_phrase and f" {normalized_phrase} " in normalized_text)


def _ontology_alias_groups(path: str | Path) -> list[dict[str, Any]]:
    key = (str(path), _mtime(Path(path)))
    cached = _ONTOLOGY_CACHE.get(key[0])
    if cached and cached[0] == key:
        return cached[1]
    groups = _load_ontology_alias_groups(path)
    _ONTOLOGY_CACHE[key[0]] = (key, groups)
    return groups


def _load_ontology_alias_groups(path: str | Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    groups: list[dict[str, Any]] = []

    def walk(value: Any, trail: list[str]) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                walk(child, trail + [str(key)])
        elif isinstance(value, list) and value and all(isinstance(item, str) for item in value):
            canonical = trail[-1] if trail else "concept"
            aliases = list(dict.fromkeys([canonical, *[str(item) for item in value]]))
            groups.append({"concept": canonical, "aliases": aliases, "ontology_path": ".".join(trail)})
        elif isinstance(value, list):
            for child in value:
                walk(child, trail)

    walk(payload, [])
    return groups


def build_literature_query_plan(query: str, ontology_path: str | Path) -> dict[str, Any]:
    """Build a compact, auditable and domain-configurable retrieval plan."""
    query = str(query or "").strip()
    matched_groups: list[dict[str, Any]] = []
    seen_concepts: set[str] = set()
    for group in _ontology_alias_groups(ontology_path):
        matched = [alias for alias in group["aliases"] if _phrase_present(query, alias)]
        if not matched:
            continue
        concept_key = _normalized_phrase(group["concept"])
        if concept_key in QUERY_GENERIC_CONCEPTS:
            continue
        if all(_normalized_phrase(alias) in QUERY_GENERIC_MATCHES for alias in matched):
            continue
        if concept_key in seen_concepts:
            continue
        seen_concepts.add(concept_key)
        expanded = sorted(
            group["aliases"],
            key=lambda alias: (
                0 if alias in matched else 1,
                0 if (" " in alias or "-" in alias or any(ch.isdigit() for ch in alias)) else 1,
                len(alias),
            ),
        )
        aliases = list(dict.fromkeys([*matched, *expanded]))[:12]
        representative = next(
            (alias for alias in matched if len(_normalized_phrase(alias)) > 3),
            next((alias for alias in aliases if len(_normalized_phrase(alias)) > 3), group["concept"]),
        )
        matched_groups.append({
            "concept": group["concept"],
            "aliases": aliases,
            "matched_aliases": matched,
            "representative": representative,
            "ontology_path": group["ontology_path"],
        })

    # Prefer the most specific matched ontology concepts and remove groups whose
    # matched aliases are fully contained by a stronger group.
    matched_groups.sort(
        key=lambda group: (
            -max((len(_normalized_phrase(alias)) for alias in group["matched_aliases"]), default=0),
            len(group.get("aliases") or []),
        ),
    )
    required_groups: list[dict[str, Any]] = []
    for group in matched_groups:
        matched_norm = {_normalized_phrase(alias) for alias in group["matched_aliases"]}
        if any(matched_norm and matched_norm <= {
            _normalized_phrase(alias) for alias in kept["matched_aliases"]
        } for kept in required_groups):
            continue
        required_groups.append(group)
        if len(required_groups) >= 5:
            break

    terms = [
        term for term in _evidence_terms(query)
        if term not in QUERY_GENERIC_TERMS
        and not any(_phrase_present(alias, term) for group in required_groups for alias in group["aliases"])
    ]
    if not required_groups:
        fallback_terms = [term for term in terms if len(term) >= 4 or any(ch.isdigit() for ch in term)][:5]
        required_groups = [
            {"concept": term, "aliases": [term], "matched_aliases": [term], "representative": term, "ontology_path": "fallback"}
            for term in fallback_terms
        ]

    representatives = [str(group["representative"]) for group in required_groups]

    # Crossref keyword search is sensitive to nomenclature. Rotate close ontology
    # aliases between attempts while keeping the same concept-level hard gate.
    alternate_representatives = []
    for group, representative in zip(required_groups, representatives):
        representative_norm = _normalized_phrase(representative)
        alternatives = []
        if re.search(r"\d", representative_norm):
            alternate_representatives.append(representative)
            continue
        for alias in group.get("aliases") or []:
            alias_norm = _normalized_phrase(alias)
            if not alias_norm or alias_norm == representative_norm:
                continue
            if bool(re.search(r"\d", representative_norm)) != bool(re.search(r"\d", alias_norm)):
                continue
            similarity = difflib.SequenceMatcher(None, representative_norm, alias_norm).ratio()
            if similarity >= 0.72:
                alternatives.append((similarity, len(alias_norm), str(alias)))
        alternatives.sort(key=lambda item: (-item[0], item[1], item[2].lower()))
        alternate_representatives.append(alternatives[0][2] if alternatives else representative)

    support_terms = terms[:8]
    variant_candidates = [
        " ".join([*representatives, *support_terms[:5]]),
        " ".join([*alternate_representatives, *support_terms[2:7]]),
        " ".join([*representatives, *support_terms[:2]]),
    ]
    variants = list(dict.fromkeys(" ".join(value.split()) for value in variant_candidates if value.strip()))
    min_required_groups = 1 if len(required_groups) <= 1 else 2
    return {
        "version": "polaris_query_plan_v1",
        "source_query": query,
        "required_groups": required_groups,
        "minimum_required_groups": min_required_groups,
        "support_terms": support_terms,
        "search_variants": variants or [query],
    }


def query_plan_matches_text(plan: dict[str, Any], *values: Any) -> tuple[bool, dict[str, Any]]:
    groups = list(plan.get("required_groups") or [])
    if not groups:
        return True, {"matched_groups": [], "minimum_required_groups": 0}
    text = f" {_normalized_phrase(' '.join(str(value or '') for value in values))} "
    matched_groups = []
    matched_aliases: dict[str, list[str]] = {}
    for group in groups:
        aliases = [
            str(alias) for alias in group.get("aliases") or []
            if (normalized := _normalized_phrase(alias)) and f" {normalized} " in text
        ]
        if aliases:
            concept = str(group.get("concept") or "concept")
            matched_groups.append(concept)
            matched_aliases[concept] = aliases[:6]
    minimum = max(1, int(plan.get("minimum_required_groups") or 1))
    diagnostics = {
        "matched_groups": matched_groups,
        "matched_aliases": matched_aliases,
        "required_group_count": len(groups),
        "minimum_required_groups": minimum,
    }
    return len(matched_groups) >= minimum, diagnostics


def _rank_evidence_documents(
    query: str, documents: list[dict[str, Any]], limit: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    terms = _evidence_terms(query)
    if not terms or not documents:
        return [], {"query_terms": terms, "distinctive_terms": [], "minimum_coverage": 0.0}

    prepared = []
    for document in documents:
        search_text = re.sub(r"[-–—/]", " ", str(document.get("search_text") or "").lower())
        tokens = re.findall(r"[a-z0-9][a-z0-9+]{1,}", search_text)
        prepared.append((document, tokens, set(tokens)))

    document_count = len(prepared)
    document_frequency = {
        term: sum(1 for _, _, token_set in prepared if term in token_set)
        for term in terms
    }
    weights = {
        term: math.log((document_count + 1.0) / (document_frequency[term] + 1.0)) + 1.0
        for term in terms
    }
    distinctive_count = max(1, min(8, (len(terms) + 1) // 2))
    distinctive_terms = sorted(terms, key=lambda term: (weights[term], len(term)), reverse=True)[:distinctive_count]
    total_weight = sum(weights.values()) or 1.0
    minimum_matches = 1 if len(terms) <= 2 else 2
    minimum_coverage = 0.0 if len(terms) <= 2 else 0.16
    minimum_distinctive_matches = 1 if len(terms) <= 4 else 2

    phrases: list[str] = []
    for size in (3, 2):
        for index in range(len(terms) - size + 1):
            phrase = " ".join(terms[index:index + size])
            if phrase not in phrases:
                phrases.append(phrase)

    ranked = []
    for document, tokens, token_set in prepared:
        matched_terms = [term for term in terms if term in token_set]
        matched_weight = sum(weights[term] for term in matched_terms)
        coverage = matched_weight / total_weight
        distinctive_matches = [term for term in distinctive_terms if term in token_set]
        normalized_text = " ".join(tokens)
        matched_phrases = [
            phrase for phrase in phrases
            if phrase in normalized_text and any(term in distinctive_terms for term in phrase.split())
        ]
        if not (
            len(matched_terms) >= minimum_matches
            and coverage >= minimum_coverage
            and (len(distinctive_matches) >= minimum_distinctive_matches or len(terms) <= 2)
        ):
            continue

        frequency_score = sum(
            weights[term] * (1.0 + math.log1p(min(tokens.count(term), 3)))
            for term in matched_terms
        )
        title_tokens = set(re.findall(
            r"[a-z0-9][a-z0-9+]{1,}", re.sub(r"[-–—/]", " ", str(document.get("title_text") or "").lower())
        ))
        title_bonus = sum(weights[term] for term in matched_terms if term in title_tokens) * 1.5
        phrase_bonus = sum(2.0 + 0.5 * len(phrase.split()) for phrase in matched_phrases)
        score = frequency_score + title_bonus + phrase_bonus + coverage * 5.0
        distinctive_coverage = len(distinctive_matches) / max(1, len(distinctive_terms))
        strong_relevance = (
            len(terms) <= 2
            or (
                len(distinctive_matches) >= 2
                and distinctive_coverage >= 0.5
                and coverage >= 0.25
            )
        )
        payload = dict(document.get("payload") or {})
        payload.update({
            "score": round(score, 4),
            "query_coverage": round(coverage, 4),
            "matched_query_terms": matched_terms,
            "matched_distinctive_terms": distinctive_matches,
            "distinctive_query_coverage": round(distinctive_coverage, 4),
            "matched_query_phrases": matched_phrases[:8],
            "relevance_passed": True,
            "strong_relevance_passed": strong_relevance,
        })
        ranked.append((score, coverage, payload))

    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    diagnostics = {
        "query_terms": terms,
        "distinctive_terms": distinctive_terms,
        "term_document_frequency": document_frequency,
        "minimum_matches": minimum_matches,
        "minimum_coverage": minimum_coverage,
        "minimum_distinctive_matches": minimum_distinctive_matches,
        "documents_considered": document_count,
        "documents_relevant": len(ranked),
        "documents_strongly_relevant": sum(
            1 for _, _, payload in ranked if payload.get("strong_relevance_passed")
        ),
    }
    return [payload for _, _, payload in ranked[:limit]], diagnostics


def _normalize_query(query: str) -> str:
    return " ".join(re.findall(r"[a-z0-9+\-]{2,}", str(query).lower()))


def _build_external_search_query(query: str, max_terms: int = 18) -> str:
    """Turn a conversational request into a concise, domain-neutral search query."""
    terms = _evidence_terms(query)
    if not terms:
        return str(query or "").strip()
    return " ".join(terms[:max(4, int(max_terms))])


def _title_from_summary(text: str) -> str | None:
    for line in text.splitlines()[:12]:
        cleaned = line.strip().strip("#").strip()
        if cleaned and len(cleaned) > 8 and not cleaned.lower().startswith(("paper summary", "executive summary")):
            return cleaned
    return None


def _excerpt(text: str, terms: list[str], radius: int = 900) -> str:
    lowered = text.lower()
    positions = [pos for term in terms if (pos := lowered.find(term)) >= 0]
    start = max(0, (min(positions) if positions else 0) - 200)
    return " ".join(text[start : start + radius].split())
