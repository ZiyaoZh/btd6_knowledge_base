from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from markdown_store import (
    extract_sections_for_file,
    search_file_candidates,
    search_file_paths,
)


DEFAULT_RAW_CORPUS = Path("wiki_data")
DEFAULT_MARKDOWN_CORPUS = Path("knowledge_docs")
DEFAULT_ALIASES = Path("aliases.json")
DEFAULT_EXTRACT_MAX_CHARS = 8000


def interface_ingest(
    url: str,
    max_pages: int,
    delay: float,
    raw_output: Path,
    resume: bool = False,
    overwrite_existing: bool = False,
    llm_clean: bool = False,
    env_file: Path | None = None,
    llm_clean_max_chars: int | None = None,
    llm_clean_overlap_chars: int | None = None,
    llm_clean_strict: bool = False,
    markdown_output: Path | None = None,
    workers: int = 1,
    force: bool = False,
) -> dict[str, Any]:
    """Crawl and incrementally update the Markdown document folder."""
    from crawler import WikiSpider
    from wiki_to_markdown import transform_dataset

    output = markdown_output or DEFAULT_MARKDOWN_CORPUS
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
    conversion = transform_dataset(
        raw_btd6_dir,
        output,
        llm_clean=llm_clean,
        env_file=env_file,
        llm_clean_max_chars=llm_clean_max_chars,
        llm_clean_overlap_chars=llm_clean_overlap_chars,
        llm_clean_strict=llm_clean_strict,
        workers=workers,
        force=force,
    )
    return {
        "url": url,
        "raw_output": str(raw_output.as_posix()),
        "markdown_output": str(output.as_posix()),
        "crawled_pages": len(spider.visited_urls),
        "failed_pages": len(spider.failed_urls),
        "overwrite_existing": overwrite_existing,
        "conversion": conversion,
    }


def interface_convert(
    *,
    raw_input: Path,
    markdown_output: Path,
    llm_clean: bool = False,
    env_file: Path | None = None,
    llm_clean_max_chars: int | None = None,
    llm_clean_overlap_chars: int | None = None,
    llm_clean_strict: bool = False,
    workers: int = 1,
    force: bool = False,
) -> dict[str, Any]:
    from wiki_to_markdown import transform_dataset

    return transform_dataset(
        raw_input,
        markdown_output,
        llm_clean=llm_clean,
        env_file=env_file,
        llm_clean_max_chars=llm_clean_max_chars,
        llm_clean_overlap_chars=llm_clean_overlap_chars,
        llm_clean_strict=llm_clean_strict,
        workers=workers,
        force=force,
    )


def interface_search(
    query: str,
    top_n: int,
    corpus_dir: Path = DEFAULT_MARKDOWN_CORPUS,
    alias_file: Path | None = DEFAULT_ALIASES,
) -> list[str]:
    return search_file_paths(
        query=query,
        top_k=top_n,
        corpus_dir=corpus_dir,
        alias_file=alias_file,
    )


def interface_search_with_metadata(
    query: str,
    top_n: int,
    corpus_dir: Path = DEFAULT_MARKDOWN_CORPUS,
    alias_file: Path | None = DEFAULT_ALIASES,
    query_variants: list[str] | None = None,
    entity_terms: list[str] | None = None,
    mechanic_terms: list[str] | None = None,
    upgrade_terms: list[str] | None = None,
) -> list[dict[str, Any]]:
    return search_file_candidates(
        query=query,
        top_k=top_n,
        corpus_dir=corpus_dir,
        alias_file=alias_file,
        query_variants=query_variants,
        entity_terms=entity_terms,
        mechanic_terms=mechanic_terms,
        upgrade_terms=upgrade_terms,
    )


def interface_extract(
    file_name: str,
    keywords_query: str,
    corpus_dir: Path,
    max_chars: int,
) -> dict[str, Any]:
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    if not keywords_query.strip():
        raise ValueError("No valid keywords provided")
    result = extract_sections_for_file(
        file_name=file_name,
        query=keywords_query,
        corpus_dir=corpus_dir,
        alias_file=None,
        max_chars=max_chars,
        top_k=8,
    )
    result["keywords"] = [
        part for part in keywords_query.replace("，", " ").split() if part
    ]
    return result


def interface_extract_paragraphs(
    file_name: str,
    keywords_query: str,
    corpus_dir: Path,
    alias_file: Path | None,
    max_chars: int,
    top_k: int = 8,
) -> dict[str, Any]:
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    if not keywords_query.strip():
        raise ValueError("No valid keywords provided")
    return extract_sections_for_file(
        file_name=file_name,
        query=keywords_query,
        corpus_dir=corpus_dir,
        alias_file=alias_file,
        max_chars=max_chars,
        top_k=top_k,
    )


def add_llm_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--llm-clean", action="store_true")
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--llm-clean-max-chars", type=int, default=None)
    parser.add_argument("--llm-clean-overlap-chars", type=int, default=None)
    parser.add_argument("--llm-clean-strict", action="store_true")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--force", action="store_true")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="BTD6 versioned Markdown knowledge-folder interface"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    ingest = sub.add_parser("ingest", help="crawl and update Markdown documents")
    ingest.add_argument("--url", required=True)
    ingest.add_argument("--max-pages", type=int, default=500)
    ingest.add_argument("--delay", type=float, default=0.2)
    ingest.add_argument("--raw-output", type=Path, default=DEFAULT_RAW_CORPUS)
    ingest.add_argument("--markdown-output", type=Path, default=DEFAULT_MARKDOWN_CORPUS)
    ingest.add_argument("--resume", action="store_true")
    ingest.add_argument("--overwrite-existing", action="store_true")
    add_llm_arguments(ingest)

    convert = sub.add_parser("convert", help="update Markdown documents from existing HTML")
    convert.add_argument("--input", type=Path, default=DEFAULT_RAW_CORPUS / "btd6")
    convert.add_argument("--output", type=Path, default=DEFAULT_MARKDOWN_CORPUS)
    add_llm_arguments(convert)

    search = sub.add_parser("search", help="scan Markdown documents directly")
    search.add_argument("--query", required=True)
    search.add_argument("--top-n", type=int, default=10)
    search.add_argument("--corpus", type=Path, default=DEFAULT_MARKDOWN_CORPUS)
    search.add_argument("--alias-file", type=Path, default=DEFAULT_ALIASES)

    extract = sub.add_parser("extract", help="extract matching Markdown sections")
    extract.add_argument("--file", required=True)
    extract.add_argument("--keywords", required=True)
    extract.add_argument("--corpus", type=Path, default=DEFAULT_MARKDOWN_CORPUS)
    extract.add_argument("--alias-file", type=Path, default=DEFAULT_ALIASES)
    extract.add_argument("--max-chars", type=int, default=DEFAULT_EXTRACT_MAX_CHARS)
    extract.add_argument("--top-k", type=int, default=8)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.command == "ingest":
        result = interface_ingest(
            url=args.url,
            max_pages=args.max_pages,
            delay=args.delay,
            raw_output=args.raw_output,
            resume=args.resume,
            overwrite_existing=args.overwrite_existing,
            llm_clean=args.llm_clean,
            env_file=args.env_file,
            llm_clean_max_chars=args.llm_clean_max_chars,
            llm_clean_overlap_chars=args.llm_clean_overlap_chars,
            llm_clean_strict=args.llm_clean_strict,
            markdown_output=args.markdown_output,
            workers=args.workers,
            force=args.force,
        )
    elif args.command == "convert":
        result = interface_convert(
            raw_input=args.input,
            markdown_output=args.output,
            llm_clean=args.llm_clean,
            env_file=args.env_file,
            llm_clean_max_chars=args.llm_clean_max_chars,
            llm_clean_overlap_chars=args.llm_clean_overlap_chars,
            llm_clean_strict=args.llm_clean_strict,
            workers=args.workers,
            force=args.force,
        )
    elif args.command == "search":
        alias_file = args.alias_file if args.alias_file.exists() else None
        result = interface_search(
            query=args.query,
            top_n=max(1, args.top_n),
            corpus_dir=args.corpus,
            alias_file=alias_file,
        )
    else:
        result = extract_sections_for_file(
            file_name=args.file,
            query=args.keywords,
            corpus_dir=args.corpus,
            alias_file=args.alias_file if args.alias_file.exists() else None,
            max_chars=max(1, args.max_chars),
            top_k=max(1, args.top_k),
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
