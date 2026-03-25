import argparse
import os
import shutil
from pathlib import Path
from typing import Dict, Iterable, Optional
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


def iter_files(root: Path) -> Iterable[Path]:
    for current_root, _, files in os.walk(root):
        # Prefer readable filenames over percent-encoded variants when collisions happen.
        files.sort(key=lambda n: ("%" in n, n))
        for file_name in files:
            yield Path(current_root) / file_name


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


def transform_dataset(input_root: Path, output_root: Path) -> None:
    if not input_root.exists() or not input_root.is_dir():
        raise ValueError(f"Input directory not found: {input_root}")

    if output_root.exists() and any(output_root.iterdir()):
        raise ValueError(f"Output directory is not empty: {output_root}")

    output_root.mkdir(parents=True, exist_ok=True)
    mapping = build_path_map(input_root, output_root)

    html_count = 0
    copied_count = 0
    skipped_duplicate_count = 0

    for src_file in iter_files(input_root):
        src_parent = src_file.parent
        dst_parent = mapping[src_parent]

        decoded_name = decode_component(src_file.name)
        dst_file = dst_parent / decoded_name

        if dst_file.exists():
            skipped_duplicate_count += 1
            continue

        if src_file.suffix.lower() == ".html":
            raw = src_file.read_text(encoding="utf-8", errors="ignore")
            cleaned = clean_html_content(raw)
            dst_file.write_text(cleaned, encoding="utf-8")
            html_count += 1
        else:
            shutil.copy2(src_file, dst_file)
            copied_count += 1

    print(
        "Done. "
        f"cleaned_html={html_count}, "
        f"copied_other_files={copied_count}, "
        f"skipped_duplicate_decoded_names={skipped_duplicate_count}"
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

    args = parser.parse_args()
    input_root = Path(args.input)
    output_root = Path(args.output)
    transform_dataset(input_root, output_root)


if __name__ == "__main__":
    main()