from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable


FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
LINK_RE = re.compile(r"!?\[([^\]]*)\]\((?:<([^>]+)>|([^\s)]+))\)")
TERM_SPLIT_RE = re.compile(r"[\s,，、;；+|/]+")
WEAK_QUERY_TERMS = {
    "数据",
    "资料",
    "详细",
    "详情",
    "说明",
    "介绍",
    "机制",
    "能不能",
    "可以",
    "看看",
    "查询",
    "查一下",
    "stats",
}

NON_CONTENT_SECTIONS = {
    "目录",
    "相关文档",
    "导航",
    "图片",
    "升级立绘",
    "insta图标",
    "其他",
}


@dataclass(frozen=True)
class MarkdownDocument:
    path: Path
    relative_path: str
    title: str
    metadata: dict[str, Any]
    markdown: str
    searchable_text: str
    headings: tuple[str, ...]
    link_labels: tuple[str, ...]


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def normalize_fold(text: str) -> str:
    return normalize_space(text).lower()


def compact_fold(text: str) -> str:
    return re.sub(r"[\s\-_/，,。！？!?（）()]+", "", normalize_fold(text))


def dedupe(items: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        value = normalize_space(item)
        key = value.lower()
        if not value or key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result


def parse_frontmatter(markdown: str) -> tuple[dict[str, Any], str]:
    match = FRONTMATTER_RE.match(markdown)
    if not match:
        return {}, markdown
    metadata: dict[str, Any] = {}
    for raw_line in match.group(1).splitlines():
        if ":" not in raw_line:
            continue
        key, raw_value = raw_line.split(":", 1)
        key = key.strip()
        raw_value = raw_value.strip()
        if not key:
            continue
        try:
            metadata[key] = json.loads(raw_value)
        except (json.JSONDecodeError, TypeError):
            metadata[key] = raw_value
    return metadata, markdown[match.end() :]


def markdown_to_searchable_text(markdown: str) -> str:
    _, body = parse_frontmatter(markdown)
    body = re.sub(r"```.*?```", " ", body, flags=re.DOTALL)
    body = LINK_RE.sub(lambda match: match.group(1), body)
    body = re.sub(r"<br\s*/?>", "\n", body, flags=re.IGNORECASE)
    body = re.sub(r"^\s*[-*+]\s+", "", body, flags=re.MULTILINE)
    body = re.sub(r"^\s*\d+\.\s+", "", body, flags=re.MULTILINE)
    body = re.sub(r"[`*_~>|]", " ", body)
    return normalize_space(body)


def load_document(path: Path, corpus_dir: Path) -> MarkdownDocument:
    markdown = path.read_text(encoding="utf-8", errors="ignore")
    metadata, body = parse_frontmatter(markdown)
    headings = tuple(normalize_space(match.group(2)) for match in HEADING_RE.finditer(body))
    link_labels = tuple(
        normalize_space(match.group(1))
        for match in LINK_RE.finditer(body)
        if normalize_space(match.group(1))
    )
    title = normalize_space(str(metadata.get("title", "") or ""))
    if not title and headings:
        title = headings[0]
    if not title:
        title = path.stem
    return MarkdownDocument(
        path=path,
        relative_path=path.relative_to(corpus_dir).as_posix(),
        title=title,
        metadata=metadata,
        markdown=markdown,
        searchable_text=markdown_to_searchable_text(markdown),
        headings=headings,
        link_labels=link_labels,
    )


def corpus_signature(corpus_dir: Path) -> tuple[tuple[str, int, int], ...]:
    values: list[tuple[str, int, int]] = []
    for path in corpus_dir.rglob("*.md"):
        rel = path.relative_to(corpus_dir)
        if ".history" in rel.parts or rel.as_posix() == "README.md":
            continue
        stat = path.stat()
        values.append((rel.as_posix(), stat.st_mtime_ns, stat.st_size))
    return tuple(sorted(values))


@lru_cache(maxsize=8)
def _load_corpus_cached(
    corpus_root: str, signature: tuple[tuple[str, int, int], ...]
) -> tuple[MarkdownDocument, ...]:
    root = Path(corpus_root)
    return tuple(load_document(root / rel, root) for rel, _, _ in signature)


def load_corpus(corpus_dir: Path) -> tuple[MarkdownDocument, ...]:
    root = corpus_dir.resolve()
    if not root.exists() or not root.is_dir():
        raise ValueError(f"Markdown corpus directory not found: {corpus_dir}")
    signature = corpus_signature(root)
    return _load_corpus_cached(str(root), signature)


def load_aliases(alias_file: Path | None) -> dict[str, list[str]]:
    if alias_file is None or not alias_file.exists():
        return {}
    try:
        data = json.loads(alias_file.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    aliases: dict[str, list[str]] = {}
    for raw_key, raw_values in data.items():
        key = normalize_fold(str(raw_key))
        values = raw_values if isinstance(raw_values, list) else [raw_values]
        clean_values = dedupe(str(value) for value in values)
        if key and clean_values:
            aliases[key] = clean_values
    return aliases


def expand_terms(terms: Iterable[str], aliases: dict[str, list[str]]) -> list[str]:
    expanded: list[str] = []
    for term in terms:
        clean = normalize_space(term)
        if not clean:
            continue
        expanded.append(clean)
        key = clean.lower()
        expanded.extend(aliases.get(key, []))
        for alias, values in aliases.items():
            if any(normalize_fold(value) == key for value in values):
                expanded.append(alias)
                expanded.extend(values)
    return dedupe(expanded)


def split_query_terms(query: str) -> list[str]:
    return dedupe(part for part in TERM_SPLIT_RE.split(normalize_space(query)) if part)


def _candidate_score(
    document: MarkdownDocument,
    *,
    variants: list[str],
    entity_terms: list[str],
    mechanic_terms: list[str],
    upgrade_terms: list[str],
) -> tuple[float, list[str], str, str]:
    title = normalize_fold(document.title)
    compact_title = compact_fold(document.title)
    stem = normalize_fold(Path(document.relative_path).stem)
    headings = "\n".join(document.headings).lower()
    links = "\n".join(document.link_labels).lower()
    content = document.searchable_text.lower()
    score = 0.0
    reasons: list[str] = []
    best_variant = ""

    for variant in variants:
        folded = normalize_fold(variant)
        compact = compact_fold(variant)
        if not folded:
            continue
        variant_score = 0.0
        if folded == title or compact == compact_title:
            variant_score += 240.0
        elif folded in title or title in folded or (compact and compact in compact_title):
            variant_score += 150.0
        if folded == stem:
            # The URL/file slug is the Wiki article identity.  It must outrank
            # a longer upgrade title that merely contains the same short term
            # (for example 飞机.md versus 间谍飞机.md).
            variant_score += 260.0
        if folded in headings:
            variant_score += 45.0
        if folded in links:
            variant_score += 12.0
        occurrences = content.count(folded)
        variant_score += min(occurrences, 20) * 2.0
        if variant_score > score:
            score = variant_score
            best_variant = variant

    entity_hits = 0
    for entity in entity_terms:
        folded = normalize_fold(entity)
        compact = compact_fold(entity)
        if not folded:
            continue
        if folded == stem:
            score += 300.0
            entity_hits += 1
            reasons.append(f"path_exact:{entity}")
        elif folded == title or compact == compact_title:
            score += 320.0
            entity_hits += 1
            reasons.append(f"title_exact:{entity}")
        elif folded in title or compact in compact_title:
            score += 180.0
            entity_hits += 1
            reasons.append(f"title_contains:{entity}")
        elif folded in content:
            score += 35.0
            entity_hits += 1
            reasons.append(f"content_entity:{entity}")

    mechanic_hits = 0
    for mechanic in mechanic_terms:
        folded = normalize_fold(mechanic)
        if folded and folded in content:
            score += 18.0
            mechanic_hits += 1
    if mechanic_hits:
        reasons.append(f"mechanic_hits:{mechanic_hits}")

    upgrade_hits = 0
    for upgrade in upgrade_terms:
        folded = normalize_fold(upgrade)
        compact = compact_fold(upgrade)
        if folded and (folded in content or compact in compact_fold(content)):
            score += 10.0
            upgrade_hits += 1
    if upgrade_hits:
        reasons.append(f"upgrade_hits:{upgrade_hits}")

    query_terms = dedupe(
        term
        for variant in variants
        for term in split_query_terms(variant)
        if normalize_fold(term) not in WEAK_QUERY_TERMS
    )
    matched_terms = [term for term in query_terms if normalize_fold(term) in content]
    if query_terms:
        coverage = len(matched_terms) / len(query_terms)
        score += coverage * 35.0
        if coverage:
            reasons.append(f"term_coverage:{coverage:.2f}")
    if entity_terms and not entity_hits:
        score *= 0.35
    return score, reasons, best_variant, _make_snippet(document, matched_terms)


def _make_snippet(document: MarkdownDocument, terms: list[str], limit: int = 240) -> str:
    text = document.searchable_text
    lowered = text.lower()
    hit_positions = [lowered.find(normalize_fold(term)) for term in terms]
    hit_positions = [position for position in hit_positions if position >= 0]
    if not hit_positions:
        return text[:limit]
    center = min(hit_positions)
    start = max(0, center - limit // 3)
    end = min(len(text), start + limit)
    return ("..." if start else "") + text[start:end] + ("..." if end < len(text) else "")


def search_file_candidates(
    *,
    corpus_dir: Path,
    query: str,
    top_k: int,
    alias_file: Path | None = None,
    query_variants: list[str] | None = None,
    entity_terms: list[str] | None = None,
    mechanic_terms: list[str] | None = None,
    upgrade_terms: list[str] | None = None,
    **_: Any,
) -> list[dict[str, Any]]:
    aliases = load_aliases(alias_file)
    base_terms = split_query_terms(query)
    expanded_base = expand_terms(base_terms, aliases)
    variants = dedupe([query, *(query_variants or []), *expanded_base])
    entities = expand_terms(entity_terms or [], aliases)
    mechanics = dedupe(mechanic_terms or [])
    upgrades = dedupe(upgrade_terms or [])

    ranked: list[tuple[float, MarkdownDocument, list[str], str, str]] = []
    for document in load_corpus(corpus_dir):
        score, reasons, best_variant, snippet = _candidate_score(
            document,
            variants=variants,
            entity_terms=entities,
            mechanic_terms=mechanics,
            upgrade_terms=upgrades,
        )
        if score <= 0:
            continue
        ranked.append((score, document, reasons, best_variant, snippet))
    ranked.sort(key=lambda item: (-item[0], len(item[1].title), item[1].relative_path))

    if not ranked:
        return []
    top_score = ranked[0][0]
    results: list[dict[str, Any]] = []
    for index, (score, document, reasons, variant, snippet) in enumerate(ranked[: max(1, top_k)]):
        relative_score = score / top_score if top_score > 0 else 0.0
        confidence = min(0.99, max(0.05, 0.52 + relative_score * 0.43 - index * 0.03))
        results.append(
            {
                "path": str(document.path),
                "title": document.title,
                "score": round(score, 4),
                "confidence": round(confidence, 4),
                "reasons": reasons or ["content_match"],
                "query_variant": variant,
                "channel": "markdown_scan",
                "snippet": snippet,
            }
        )
    return results


def search_file_paths(**kwargs: Any) -> list[str]:
    return [str(item["path"]) for item in search_file_candidates(**kwargs)]


def resolve_input_file(file_name: str, corpus_dir: Path) -> Path:
    candidate = Path(file_name)
    if candidate.is_absolute() and candidate.is_file():
        resolved = candidate.resolve()
        if not resolved.is_relative_to(corpus_dir.resolve()):
            raise ValueError(f"File is outside Markdown corpus: {file_name}")
        return resolved
    direct = corpus_dir / candidate
    if direct.is_file():
        return direct.resolve()
    matches = [path for path in corpus_dir.rglob(candidate.name) if ".history" not in path.parts]
    if not matches:
        raise ValueError(f"File not found: {file_name}")
    if len(matches) > 1:
        raise ValueError(f"Multiple files matched: {file_name}")
    return matches[0].resolve()


def split_markdown_sections(markdown: str) -> list[dict[str, Any]]:
    _, body = parse_frontmatter(markdown)
    matches = list(HEADING_RE.finditer(body))
    sections: list[dict[str, Any]] = []
    if not matches:
        text = body.strip()
        return [{"section": "", "level": 0, "content": text}] if text else []
    prefix = body[: matches[0].start()].strip()
    if prefix:
        sections.append({"section": "", "level": 0, "content": prefix})
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        heading = normalize_space(match.group(2))
        content = body[match.start() : end].strip()
        if content:
            sections.append(
                {"section": heading, "level": len(match.group(1)), "content": content}
            )
    return sections


def extract_sections_for_file(
    *,
    file_name: str,
    query: str,
    corpus_dir: Path,
    alias_file: Path | None,
    max_chars: int,
    top_k: int = 8,
    **_: Any,
) -> dict[str, Any]:
    path = resolve_input_file(file_name, corpus_dir)
    markdown = path.read_text(encoding="utf-8", errors="ignore")
    aliases = load_aliases(alias_file)
    terms = expand_terms(split_query_terms(query), aliases)
    ranked: list[tuple[float, int, dict[str, Any]]] = []
    for index, section in enumerate(split_markdown_sections(markdown)):
        if normalize_space(str(section["section"])) in NON_CONTENT_SECTIONS:
            continue
        searchable = markdown_to_searchable_text(str(section["content"]))
        folded = searchable.lower()
        heading = normalize_fold(str(section["section"]))
        score = 0.0
        hits: list[str] = []
        for term in terms:
            key = normalize_fold(term)
            if not key:
                continue
            if key in heading:
                score += 35.0
            count = folded.count(key)
            if count:
                score += min(count, 10) * 5.0
                hits.append(term)
        if score > 0:
            ranked.append((score, index, {**section, "matched_terms": dedupe(hits)}))
    ranked.sort(key=lambda item: (-item[0], item[1]))

    selected: list[tuple[int, dict[str, Any]]] = []
    used_chars = 0
    for score, index, section in ranked[: max(1, top_k)]:
        content = str(section["content"]).strip()
        remaining = max_chars - used_chars - (2 if selected else 0)
        if remaining <= 0:
            break
        if len(content) > remaining:
            content = content[:remaining].rstrip()
        if not content:
            continue
        selected.append(
            (
                index,
                {
                    "section": section["section"],
                    "level": section["level"],
                    "content": content,
                    "score": round(score, 4),
                    "matched_terms": section["matched_terms"],
                },
            )
        )
        used_chars += len(content) + (2 if len(selected) > 1 else 0)
    selected.sort(key=lambda item: item[0])
    paragraphs = [item for _, item in selected]
    merged = "\n\n".join(str(item["content"]) for item in paragraphs)[:max_chars]
    return {
        "file": str(path),
        "query": query,
        "text": merged,
        "chars": len(merged),
        "max_chars": max_chars,
        "paragraphs": paragraphs,
        "mode": "markdown_sections",
    }
