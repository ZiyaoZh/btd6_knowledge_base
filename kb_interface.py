import argparse
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List

from search_framework import extract_paragraphs_for_file, search_file_candidates, search_file_paths


DEFAULT_CLEAN_CORPUS = Path("wiki_data_cleaned/btd6")
DEFAULT_INDEX_CORPUS = Path("wiki_data_second_cleaned/btd6")
DEFAULT_DB = Path("search_index.db")
DEFAULT_EXTRACT_MAX_CHARS = 8000


def interface_ingest(
    url: str,
    max_pages: int,
    delay: float,
    raw_output: Path,
    clean_output: Path,
    second_clean_output: Path,
    db_path: Path,
    resume: bool,
    overwrite_existing: bool = False,
    llm_clean: bool = False,
    env_file: Path | None = None,
    llm_clean_max_chars: int | None = None,
    llm_clean_overlap_chars: int | None = None,
    llm_clean_strict: bool = False,
) -> dict:
    """Interface 1: crawl -> clean -> build index in one shot."""
    from crawler import WikiSpider
    from decode_and_clean_html import transform_dataset
    from search_framework import build_index

    spider = WikiSpider(
        base_url=url,
        output_dir=str(raw_output),
        max_pages=max_pages,
        delay=delay,
        resume=resume,
        overwrite_existing=overwrite_existing,
    )
    spider.run()

    raw_btd6_dir = raw_output / "btd6"
    if not raw_btd6_dir.exists():
        raise ValueError(f"Crawler output folder not found: {raw_btd6_dir}")

    if clean_output.exists():
        shutil.rmtree(clean_output)

    transform_dataset(
        raw_btd6_dir,
        clean_output,
        llm_clean=llm_clean,
        env_file=env_file,
        llm_clean_max_chars=llm_clean_max_chars,
        llm_clean_overlap_chars=llm_clean_overlap_chars,
        llm_clean_strict=llm_clean_strict,
    )
    build_index(corpus_dir=clean_output, db_path=db_path, second_clean_output=second_clean_output)

    return {
        "url": url,
        "raw_output": str(raw_output.as_posix()),
        "clean_output": str(clean_output.as_posix()),
        "second_clean_output": str(second_clean_output.as_posix()),
        "db_path": str(db_path.as_posix()),
        "crawled_pages": len(spider.visited_urls),
        "failed_pages": len(spider.failed_urls),
        "overwrite_existing": overwrite_existing,
        "llm_clean": llm_clean,
    }


def interface_search(
    query: str,
    top_n: int,
    db_path: Path,
    corpus_dir: Path,
    alias_file: Path | None,
) -> List[str]:
    """Interface 2: query text + top_n -> return matched file paths."""
    return search_file_paths(
        db_path=db_path,
        query=query,
        top_k=top_n,
        corpus_dir=corpus_dir,
        alias_file=alias_file,
    )


def interface_search_with_metadata(
    query: str,
    top_n: int,
    db_path: Path,
    corpus_dir: Path,
    alias_file: Path | None,
    query_variants: List[str] | None = None,
    entity_terms: List[str] | None = None,
    mechanic_terms: List[str] | None = None,
    upgrade_terms: List[str] | None = None,
) -> List[dict]:
    """Interface 2b: multi-variant search -> scored candidate dictionaries."""
    return search_file_candidates(
        db_path=db_path,
        query=query,
        top_k=top_n,
        corpus_dir=corpus_dir,
        alias_file=alias_file,
        query_variants=query_variants,
        entity_terms=entity_terms,
        mechanic_terms=mechanic_terms,
        upgrade_terms=upgrade_terms,
    )


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def split_keywords(query: str) -> List[str]:
    parts = re.split(r"[\s,，、;；+|]+", query)
    keywords: List[str] = []
    seen = set()
    for part in parts:
        key = normalize_text(part)
        if not key:
            continue
        fold = key.lower()
        if fold in seen:
            continue
        seen.add(fold)
        keywords.append(key)
    return keywords


def build_compound_keywords(keywords: List[str]) -> List[str]:
    """Build high-priority compound keywords from multi-keyword input.

    Example: ["78", "回合"] -> ["78回合"]
    """
    if len(keywords) < 2:
        return []

    compounds: List[str] = []
    seen = set()

    full_join = normalize_text("".join(keywords))
    if full_join:
        fold = full_join.lower()
        seen.add(fold)
        compounds.append(full_join)

    # Keep adjacent pair joins as secondary compound candidates.
    for i in range(len(keywords) - 1):
        pair = normalize_text(keywords[i] + keywords[i + 1])
        if not pair:
            continue
        fold = pair.lower()
        if fold in seen:
            continue
        seen.add(fold)
        compounds.append(pair)

    return compounds


def resolve_input_file(file_name: str, corpus_dir: Path) -> Path:
    candidate = Path(file_name)
    if candidate.exists() and candidate.is_file():
        return candidate

    under_corpus = corpus_dir / candidate
    if under_corpus.exists() and under_corpus.is_file():
        return under_corpus

    matches: List[Path] = []
    base_name = candidate.name
    for current_root, _, files in os.walk(corpus_dir):
        if base_name in files:
            matches.append(Path(current_root) / base_name)

    if not matches:
        raise ValueError(f"File not found: {file_name}")
    if len(matches) > 1:
        options = ", ".join(str(p.as_posix()) for p in matches[:5])
        raise ValueError(f"Multiple files matched '{file_name}'. Please use a more specific path. Candidates: {options}")
    return matches[0]


def extract_text_blocks(raw_html: str) -> List[str]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "canvas", "iframe"]):
        tag.decompose()

    block_tags = ["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "th", "td", "blockquote", "pre", "code", "dt", "dd"]
    blocks: List[str] = []
    seen = set()
    for node in soup.find_all(block_tags):
        if node.find_parent(block_tags):
            continue
        text = normalize_text(node.get_text(" ", strip=True))
        if not text:
            continue
        if text in seen:
            continue
        seen.add(text)
        blocks.append(text)

    if blocks:
        return blocks

    fallback_text = normalize_text((soup.body or soup).get_text(" ", strip=True))
    return [fallback_text] if fallback_text else []


def assemble_blocks_by_keyword_order(blocks: List[str], keywords: List[str], max_chars: int) -> str:
    def clip_block_around_keyword(block: str, keyword: str, limit: int) -> str:
        """Clip long block around the first keyword hit to keep relevant context."""
        if limit <= 0:
            return ""
        if len(block) <= limit:
            return block

        low_block = block.lower()
        low_keyword = keyword.lower()
        hit = low_block.find(low_keyword) if low_keyword else -1
        if hit < 0:
            return block[:limit]

        # Keep a centered window around the match when the block is too long.
        center = hit + max(len(keyword), 1) // 2
        start = max(0, center - limit // 2)
        end = min(len(block), start + limit)
        if end - start < limit:
            start = max(0, end - limit)
        return block[start:end]

    compounds = build_compound_keywords(keywords)
    folded_keywords = [k.lower() for k in keywords]
    folded_compounds = [k.lower() for k in compounds]

    ranked_matches = []
    for idx, block in enumerate(blocks):
        low_block = block.lower()

        compound_hits = [c for c in folded_compounds if c in low_block]
        keyword_hits = [k for k in folded_keywords if k in low_block]
        if not compound_hits and not keyword_hits:
            continue

        # Compound hits outrank single-keyword hits.
        score = len(compound_hits) * 100 + len(keyword_hits)
        focus_term = compound_hits[0] if compound_hits else keyword_hits[0]
        ranked_matches.append((score, idx, block, focus_term))

    ranked_matches.sort(key=lambda item: (-item[0], item[1]))

    selected: List[str] = []
    current_length = 0
    for _, _, block, focus_term in ranked_matches:
        sep_len = 2 if selected else 0
        remaining = max_chars - current_length - sep_len
        if remaining <= 0:
            break

        if len(block) <= remaining:
            selected.append(block)
            current_length += sep_len + len(block)
        else:
            selected.append(clip_block_around_keyword(block, focus_term, remaining))
            break

    return "\n\n".join(selected)


def interface_extract(
    file_name: str,
    keywords_query: str,
    corpus_dir: Path,
    max_chars: int,
) -> dict:
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")

    resolved_file = resolve_input_file(file_name, corpus_dir)
    raw_html = resolved_file.read_text(encoding="utf-8", errors="ignore")
    blocks = extract_text_blocks(raw_html)
    keywords = split_keywords(keywords_query)
    if not keywords:
        raise ValueError("No valid keywords provided")

    merged_text = assemble_blocks_by_keyword_order(blocks, keywords, max_chars)
    return {
        "file": str(resolved_file.as_posix()),
        "keywords": keywords,
        "text": merged_text,
        "chars": len(merged_text),
        "max_chars": max_chars,
    }


def interface_extract_paragraphs(
    file_name: str,
    keywords_query: str,
    db_path: Path,
    corpus_dir: Path,
    alias_file: Path | None,
    max_chars: int,
    top_k: int = 8,
) -> Dict[str, Any]:
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    if not normalize_text(keywords_query):
        raise ValueError("No valid keywords provided")

    resolved_file = resolve_input_file(file_name, corpus_dir)
    return extract_paragraphs_for_file(
        db_path=db_path,
        file_name=str(resolved_file),
        query=keywords_query,
        corpus_dir=corpus_dir,
        alias_file=alias_file,
        max_chars=max_chars,
        top_k=top_k,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Unified KB interfaces for crawling, indexing, and search")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", help="Interface 1: crawl -> clean -> index")
    p_ingest.add_argument("--url", required=True, help="Start URL to crawl")
    p_ingest.add_argument("--max-pages", type=int, default=500, help="Maximum pages to crawl")
    p_ingest.add_argument("--delay", type=float, default=0.2, help="Request delay seconds")
    p_ingest.add_argument("--raw-output", default="wiki_data", help="Crawler raw output directory")
    p_ingest.add_argument("--clean-output", default=str(DEFAULT_CLEAN_CORPUS), help="Clean corpus output directory")
    p_ingest.add_argument(
        "--second-clean-output",
        default=str(DEFAULT_INDEX_CORPUS),
        help="Second-pass cleaned corpus output directory",
    )
    p_ingest.add_argument("--db", default=str(DEFAULT_DB), help="SQLite index path")
    p_ingest.add_argument("--resume", action="store_true", help="Resume mode for crawler")
    p_ingest.add_argument(
        "--overwrite-existing",
        action="store_true",
        help="Overwrite existing crawled HTML files to refresh changed wiki pages.",
    )
    p_ingest.add_argument(
        "--llm-clean",
        action="store_true",
        help="Enable LLM-assisted cleaning after deterministic HTML cleanup.",
    )
    p_ingest.add_argument(
        "--env-file",
        default=".env",
        help="Env file for KB_LLM_API_KEY, KB_LLM_API_BASE_URL and KB_LLM_MODEL (default: .env).",
    )
    p_ingest.add_argument(
        "--llm-clean-max-chars",
        type=int,
        default=None,
        help="Maximum input characters per LLM cleaning chunk.",
    )
    p_ingest.add_argument(
        "--llm-clean-overlap-chars",
        type=int,
        default=None,
        help="Overlap characters between LLM cleaning chunks.",
    )
    p_ingest.add_argument(
        "--llm-clean-strict",
        action="store_true",
        help="Fail the whole ingest if one LLM chunk/page fails.",
    )

    p_search = sub.add_parser("search", help="Interface 2: query + top_n -> file paths")
    p_search.add_argument("--query", required=True, help="Search query")
    p_search.add_argument("--top-n", type=int, default=10, help="Top N paths to return")
    p_search.add_argument("--db", default=str(DEFAULT_DB), help="SQLite index path")
    p_search.add_argument("--corpus", default=str(DEFAULT_INDEX_CORPUS), help="Indexed corpus root")
    p_search.add_argument("--alias-file", default="aliases.json", help="Alias JSON file path")

    p_build = sub.add_parser("build", help="Rebuild index from cleaned corpus")
    p_build.add_argument("--corpus", default=str(DEFAULT_CLEAN_CORPUS), help="First-pass cleaned corpus root")
    p_build.add_argument(
        "--second-clean-output",
        default=str(DEFAULT_INDEX_CORPUS),
        help="Second-pass cleaned corpus output root",
    )
    p_build.add_argument("--db", default=str(DEFAULT_DB), help="SQLite index path")

    p_build_second = sub.add_parser(
        "build-second",
        aliases=["direct-build"],
        help="Build index directly from second-pass cleaned corpus",
    )
    p_build_second.add_argument("--corpus", default=str(DEFAULT_INDEX_CORPUS), help="Second-pass cleaned corpus root")
    p_build_second.add_argument("--db", default=str(DEFAULT_DB), help="SQLite index path")

    p_extract = sub.add_parser("extract", help="Extract related text blocks from a file by keywords")
    p_extract.add_argument("--file", required=True, help="File path or file name")
    p_extract.add_argument("--keywords", required=True, help="Keywords, supports multi-keyword separators")
    p_extract.add_argument("--corpus", default=str(DEFAULT_INDEX_CORPUS), help="Corpus root for file resolving")
    p_extract.add_argument("--max-chars", type=int, default=DEFAULT_EXTRACT_MAX_CHARS, help="Max output chars")

    p_extract_paragraphs = sub.add_parser(
        "extract-paragraphs",
        help="Extract related indexed paragraphs from a file by keywords",
    )
    p_extract_paragraphs.add_argument("--file", required=True, help="File path or file name")
    p_extract_paragraphs.add_argument("--keywords", required=True, help="Keywords, supports multi-keyword separators")
    p_extract_paragraphs.add_argument("--db", default=str(DEFAULT_DB), help="SQLite index path")
    p_extract_paragraphs.add_argument("--corpus", default=str(DEFAULT_INDEX_CORPUS), help="Corpus root for file resolving")
    p_extract_paragraphs.add_argument("--alias-file", default="aliases.json", help="Alias JSON file path")
    p_extract_paragraphs.add_argument("--max-chars", type=int, default=DEFAULT_EXTRACT_MAX_CHARS, help="Max output chars")
    p_extract_paragraphs.add_argument("--top-k", type=int, default=8, help="Top paragraph count before max-char clipping")

    return parser.parse_args()


def main() -> None:
    args = parse_args()

    if args.command == "ingest":
        result = interface_ingest(
            url=args.url,
            max_pages=args.max_pages,
            delay=args.delay,
            raw_output=Path(args.raw_output),
            clean_output=Path(args.clean_output),
            second_clean_output=Path(args.second_clean_output),
            db_path=Path(args.db),
            resume=args.resume,
            overwrite_existing=args.overwrite_existing,
            llm_clean=args.llm_clean,
            env_file=Path(args.env_file) if args.env_file else None,
            llm_clean_max_chars=args.llm_clean_max_chars,
            llm_clean_overlap_chars=args.llm_clean_overlap_chars,
            llm_clean_strict=args.llm_clean_strict,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    if args.command == "search":
        alias_file = Path(args.alias_file) if args.alias_file else None
        paths = interface_search(
            query=args.query,
            top_n=args.top_n,
            db_path=Path(args.db),
            corpus_dir=Path(args.corpus),
            alias_file=alias_file,
        )
        print(json.dumps(paths, ensure_ascii=False, indent=2))
        return

    if args.command == "build":
        from search_framework import build_index

        build_index(
            corpus_dir=Path(args.corpus),
            db_path=Path(args.db),
            second_clean_output=Path(args.second_clean_output),
        )
        return

    if args.command == "build-second":
        from search_framework import build_index_from_second_clean

        build_index_from_second_clean(
            corpus_dir=Path(args.corpus),
            db_path=Path(args.db),
        )
        return

    if args.command == "extract":
        result = interface_extract(
            file_name=args.file,
            keywords_query=args.keywords,
            corpus_dir=Path(args.corpus),
            max_chars=args.max_chars,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    if args.command == "extract-paragraphs":
        alias_file = Path(args.alias_file) if args.alias_file else None
        result = interface_extract_paragraphs(
            file_name=args.file,
            keywords_query=args.keywords,
            db_path=Path(args.db),
            corpus_dir=Path(args.corpus),
            alias_file=alias_file,
            max_chars=args.max_chars,
            top_k=args.top_k,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
