import argparse
import os
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, Iterable
from urllib.parse import unquote

from bs4 import BeautifulSoup, Comment


KEEP_TAGS = {
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "p",
    "br",
    "hr",
    "ul",
    "ol",
    "li",
    "dl",
    "dt",
    "dd",
    "table",
    "thead",
    "tbody",
    "tfoot",
    "tr",
    "th",
    "td",
    "caption",
    "blockquote",
    "pre",
    "code",
    "strong",
    "b",
    "em",
    "i",
    "u",
    "s",
    "span",
    "div",
}

REMOVE_SELECTORS = [
    ".mw-editsection",
    ".mw-jump-link",
    ".mw-indicators",
    ".printfooter",
    ".catlinks",
    ".navbox",
    ".reference",
    ".references",
    ".mw-authority-control",
    "#toc",
]

NOISY_PATH_PREFIXES = (
    "特殊:",
    "模板:",
    "模块:",
    "分类:",
    "文件:",
    "MediaWiki:",
    "Widget:",
    "气球塔防6:",
)

NOISY_FILE_NAMES = {
    "index.php.html",
}

DROP_TAGS = {
    "script",
    "style",
    "noscript",
    "iframe",
    "svg",
    "canvas",
    "form",
    "input",
    "button",
    "select",
    "option",
    "textarea",
    "header",
    "footer",
    "nav",
    "aside",
}


def decode_component(name: str) -> str:
    decoded = unquote(name)
    decoded = decoded.replace("/", "／").replace("\\", "＼").strip()
    if not decoded:
        return "_"
    return decoded


def unique_name(parent: Path, name: str) -> str:
    candidate = name
    index = 1
    stem = Path(name).stem
    suffix = Path(name).suffix
    while (parent / candidate).exists():
        candidate = f"{stem}__dup{index}{suffix}"
        index += 1
    return candidate


def find_content_root(soup: BeautifulSoup):
    selectors = [
        "#mw-content-text .mw-parser-output",
        "#mw-content-text",
        ".mw-parser-output",
        "#content",
        "main",
        "article",
        "body",
    ]
    for selector in selectors:
        node = soup.select_one(selector)
        if node is not None:
            return node
    return soup


def strip_noise(content_soup: BeautifulSoup) -> None:
    for comment in content_soup.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()

    for tag_name in DROP_TAGS:
        for node in content_soup.find_all(tag_name):
            node.decompose()

    for selector in REMOVE_SELECTORS:
        for node in content_soup.select(selector):
            node.decompose()

    for img in content_soup.find_all("img"):
        alt_text = (img.get("alt") or "").strip()
        if alt_text:
            img.replace_with(content_soup.new_string(f"[图片: {alt_text}]"))
        else:
            img.decompose()

    for a_tag in content_soup.find_all("a"):
        a_tag.unwrap()


def keep_readable_tags(content_soup: BeautifulSoup) -> None:
    for tag in content_soup.find_all(True):
        if tag.name not in KEEP_TAGS:
            tag.unwrap()
            continue

        if tag.name in {"th", "td"}:
            attrs = {}
            for key in ("rowspan", "colspan", "scope"):
                if key in tag.attrs:
                    attrs[key] = tag.attrs[key]
            tag.attrs = attrs
        else:
            tag.attrs = {}


def remove_empty_blocks(content_soup: BeautifulSoup) -> None:
    block_tags = {
        "p",
        "li",
        "dt",
        "dd",
        "div",
        "span",
        "blockquote",
        "pre",
        "code",
        "th",
        "td",
    }
    for _ in range(3):
        for node in content_soup.find_all(block_tags):
            text = node.get_text(" ", strip=True)
            if not text and not node.find(["table", "ul", "ol", "dl", "hr", "br"]):
                node.decompose()


def clean_html_content(raw_html: str) -> str:
    soup = BeautifulSoup(raw_html, "html.parser")
    title = ""

    heading = soup.select_one("#firstHeading")
    if heading:
        title = heading.get_text(" ", strip=True)
    elif soup.title:
        title = soup.title.get_text(" ", strip=True)

    content_root = find_content_root(soup)
    content_soup = BeautifulSoup(str(content_root), "html.parser")

    strip_noise(content_soup)
    keep_readable_tags(content_soup)
    remove_empty_blocks(content_soup)

    body_inner = content_soup.decode(formatter="html")
    if title:
        body_inner = f"<h1>{title}</h1>\n" + body_inner

    return (
        "<!doctype html>\n"
        "<html lang=\"zh-CN\">\n"
        "<head>\n"
        "  <meta charset=\"utf-8\">\n"
        f"  <title>{title or 'wiki content'}</title>\n"
        "</head>\n"
        "<body>\n"
        f"{body_inner}\n"
        "</body>\n"
        "</html>\n"
    )


def extract_html_title(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    if h1:
        return h1.get_text(" ", strip=True)
    if soup.title:
        return soup.title.get_text(" ", strip=True)
    return "wiki content"


def iter_files(root: Path) -> Iterable[Path]:
    for current_root, _, files in os.walk(root):
        # Prefer readable filenames over percent-encoded variants when collisions happen.
        files.sort(key=lambda n: ("%" in n, n))
        for file_name in files:
            yield Path(current_root) / file_name


def should_skip_decoded_path(path: Path) -> bool:
    if path.name in NOISY_FILE_NAMES:
        return True
    return any(part.startswith(NOISY_PATH_PREFIXES) for part in path.parts)


def build_path_map(input_root: Path, output_root: Path) -> Dict[Path, Path]:
    mapping: Dict[Path, Path] = {input_root: output_root}
    for current_root, dirs, _ in os.walk(input_root):
        dirs.sort(key=lambda n: ("%" in n, n))
        src_root = Path(current_root)
        out_root = mapping[src_root]
        out_root.mkdir(parents=True, exist_ok=True)

        decoded_to_dst: Dict[str, Path] = {}

        for dir_name in dirs:
            src_dir = src_root / dir_name
            decoded = decode_component(dir_name)
            if decoded in decoded_to_dst:
                # Two source dirs decode to the same target name; merge into one dir.
                dst_dir = decoded_to_dst[decoded]
            else:
                dst_dir = out_root / decoded
                decoded_to_dst[decoded] = dst_dir
                dst_dir.mkdir(parents=True, exist_ok=True)
            mapping[src_dir] = dst_dir
    return mapping


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(
        f"{path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    )
    tmp_path.write_text(text, encoding="utf-8")
    tmp_path.replace(path)


def copy_file_atomic(src_file: Path, dst_file: Path) -> None:
    dst_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst_file.with_name(
        f"{dst_file.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    )
    shutil.copy2(src_file, tmp_path)
    tmp_path.replace(dst_file)


def process_file_task(
    src_file: Path,
    dst_file: Path,
    source_rel_path: str,
    *,
    cleaner,
    llm_clean_strict: bool,
) -> Dict[str, int]:
    if src_file.suffix.lower() == ".html":
        raw = src_file.read_text(encoding="utf-8", errors="ignore")
        cleaned = clean_html_content(raw)
        llm_cleaned_count = 0
        llm_failed_count = 0
        if cleaner is not None:
            try:
                cleaned = cleaner.clean_html(
                    cleaned,
                    title=extract_html_title(cleaned),
                    source_path=source_rel_path,
                )
                llm_cleaned_count = 1
            except Exception as exc:
                llm_failed_count = 1
                if llm_clean_strict:
                    raise
                print(
                    "LLM clean failed, fallback to deterministic clean: "
                    f"{src_file} ({type(exc).__name__}: {exc})"
                )
        write_text_atomic(dst_file, cleaned)
        return {
            "cleaned_html": 1,
            "llm_cleaned_html": llm_cleaned_count,
            "llm_failed_html": llm_failed_count,
            "copied_other_files": 0,
        }

    copy_file_atomic(src_file, dst_file)
    return {
        "cleaned_html": 0,
        "llm_cleaned_html": 0,
        "llm_failed_html": 0,
        "copied_other_files": 1,
    }


def transform_dataset(
    input_root: Path,
    output_root: Path,
    *,
    llm_clean: bool = False,
    env_file: Path | None = None,
    llm_clean_max_chars: int | None = None,
    llm_clean_overlap_chars: int | None = None,
    llm_clean_strict: bool = False,
    workers: int = 1,
    resume_output: bool = False,
) -> None:
    if not input_root.exists() or not input_root.is_dir():
        raise ValueError(f"Input directory not found: {input_root}")

    if output_root.exists() and any(output_root.iterdir()) and not resume_output:
        raise ValueError(f"Output directory is not empty: {output_root}")

    workers = max(1, workers)
    output_root.mkdir(parents=True, exist_ok=True)
    if resume_output:
        for tmp_file in output_root.rglob("*.tmp.*"):
            tmp_file.unlink()

    mapping = build_path_map(input_root, output_root)

    html_count = 0
    llm_cleaned_count = 0
    llm_failed_count = 0
    copied_count = 0
    skipped_noise_count = 0
    skipped_duplicate_count = 0
    skipped_existing_count = 0
    cleaner = None

    if llm_clean:
        from llm_cleaner import LLMKnowledgeCleaner, config_from_env

        cleaner = LLMKnowledgeCleaner(
            config_from_env(
                env_file=env_file,
                max_chunk_chars=llm_clean_max_chars,
                chunk_overlap_chars=llm_clean_overlap_chars,
            )
        )

    planned_outputs: set[Path] = set()
    tasks: list[tuple[Path, Path, str]] = []
    for src_file in iter_files(input_root):
        src_parent = src_file.parent
        dst_parent = mapping[src_parent]

        decoded_name = decode_component(src_file.name)
        dst_file = dst_parent / decoded_name
        decoded_rel_path = dst_file.relative_to(output_root)

        if should_skip_decoded_path(decoded_rel_path):
            skipped_noise_count += 1
            continue

        if dst_file in planned_outputs:
            skipped_duplicate_count += 1
            continue

        planned_outputs.add(dst_file)

        if resume_output and dst_file.exists():
            skipped_existing_count += 1
            continue

        tasks.append((src_file, dst_file, str(src_file.relative_to(input_root).as_posix())))

    def apply_result(result: Dict[str, int]) -> None:
        nonlocal html_count, llm_cleaned_count, llm_failed_count, copied_count
        html_count += result["cleaned_html"]
        llm_cleaned_count += result["llm_cleaned_html"]
        llm_failed_count += result["llm_failed_html"]
        copied_count += result["copied_other_files"]

    total_tasks = len(tasks)
    if workers == 1 or total_tasks <= 1:
        for index, (src_file, dst_file, source_rel_path) in enumerate(tasks, start=1):
            result = process_file_task(
                src_file,
                dst_file,
                source_rel_path,
                cleaner=cleaner,
                llm_clean_strict=llm_clean_strict,
            )
            apply_result(result)
            if total_tasks and (index % 10 == 0 or index == total_tasks):
                print(f"Progress: processed={index}/{total_tasks}")
    else:
        print(f"Starting parallel clean: workers={workers}, tasks={total_tasks}")
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [
                executor.submit(
                    process_file_task,
                    src_file,
                    dst_file,
                    source_rel_path,
                    cleaner=cleaner,
                    llm_clean_strict=llm_clean_strict,
                )
                for src_file, dst_file, source_rel_path in tasks
            ]
            for index, future in enumerate(as_completed(futures), start=1):
                try:
                    result = future.result()
                except Exception:
                    for pending in futures:
                        pending.cancel()
                    raise
                apply_result(result)
                if index % 10 == 0 or index == total_tasks:
                    print(f"Progress: processed={index}/{total_tasks}")

    print(
        "Done. "
        f"cleaned_html={html_count}, "
        f"llm_cleaned_html={llm_cleaned_count}, "
        f"llm_failed_html={llm_failed_count}, "
        f"copied_other_files={copied_count}, "
        f"skipped_noise_files={skipped_noise_count}, "
        f"skipped_duplicate_decoded_names={skipped_duplicate_count}, "
        f"skipped_existing_files={skipped_existing_count}"
    )
    print(f"Output: {output_root}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Decode wiki_data/btd6 path names and clean HTML into a new output folder "
            "without modifying original files."
        )
    )
    parser.add_argument(
        "--input",
        default="wiki_data/btd6",
        help="Input root directory (default: wiki_data/btd6)",
    )
    parser.add_argument(
        "--output",
        default="wiki_data_cleaned/btd6",
        help="Output root directory (must be empty or not exist)",
    )
    parser.add_argument(
        "--llm-clean",
        action="store_true",
        help="Enable LLM-assisted cleaning after deterministic HTML cleanup.",
    )
    parser.add_argument(
        "--env-file",
        default=".env",
        help="Env file for KB_LLM_API_KEY, KB_LLM_API_BASE_URL and KB_LLM_MODEL (default: .env).",
    )
    parser.add_argument(
        "--llm-clean-max-chars",
        type=int,
        default=None,
        help="Maximum input characters per LLM cleaning chunk. Defaults to KB_LLM_MAX_CHUNK_CHARS or 6000.",
    )
    parser.add_argument(
        "--llm-clean-overlap-chars",
        type=int,
        default=None,
        help="Overlap characters between LLM cleaning chunks. Defaults to KB_LLM_CHUNK_OVERLAP_CHARS or 300.",
    )
    parser.add_argument(
        "--llm-clean-strict",
        action="store_true",
        help="Fail the whole cleaning run if one LLM chunk/page fails. By default deterministic cleaned HTML is kept for failed pages.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Parallel worker count for file cleaning. Useful for LLM cleaning because requests are I/O-bound.",
    )
    parser.add_argument(
        "--resume-output",
        action="store_true",
        help="Allow a non-empty output directory and skip destination files that already exist.",
    )

    args = parser.parse_args()
    input_root = Path(args.input)
    output_root = Path(args.output)
    transform_dataset(
        input_root,
        output_root,
        llm_clean=args.llm_clean,
        env_file=Path(args.env_file) if args.env_file else None,
        llm_clean_max_chars=args.llm_clean_max_chars,
        llm_clean_overlap_chars=args.llm_clean_overlap_chars,
        llm_clean_strict=args.llm_clean_strict,
        workers=args.workers,
        resume_output=args.resume_output,
    )


if __name__ == "__main__":
    main()
