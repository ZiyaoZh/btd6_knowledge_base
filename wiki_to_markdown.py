from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import re
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup, Comment, NavigableString, Tag


WIKI_ORIGIN = "https://wiki.biligame.com"
WIKI_PATH_PREFIX = "/btd6/"
GENERATOR_VERSION = "2"
MANIFEST_SCHEMA_VERSION = 1
DEFAULT_SOURCE = Path("wiki_data/btd6")
DEFAULT_OUTPUT = Path("knowledge_docs")

NOISY_NAMESPACES = (
    "特殊:",
    "模板:",
    "模块:",
    "分类:",
    "文件:",
    "MediaWiki:",
    "Widget:",
    "气球塔防6:",
)

DROP_SELECTORS = (
    ".mw-editsection",
    ".mw-jump-link",
    ".mw-indicators",
    ".printfooter",
    ".catlinks",
    ".navbox",
    ".reference",
    ".references",
    ".mw-authority-control",
    ".bread-edit",
    ".noprint",
    ".mw-collapsible-toggle",
    "#toc",
)

DROP_TAGS = {
    "script",
    "style",
    "noscript",
    "iframe",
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

BLOCK_TAGS = {
    "address",
    "article",
    "blockquote",
    "caption",
    "dd",
    "div",
    "dl",
    "dt",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "li",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "ul",
}

PROTECTED_TOKEN_RE = re.compile(r"@@KB(?:HEADING|REF|MEDIA|BLOCK)_\d{6}@@")


@dataclass(frozen=True)
class SourceDocument:
    source_path: Path
    source_rel_path: str
    output_rel_path: str
    source_url: str
    source_sha256: str
    fetched_at: str


@dataclass(frozen=True)
class DocumentReference:
    token: str
    markdown: str
    label: str
    target: str
    internal: bool
    target_document: str


@dataclass
class RenderedPage:
    title: str
    protected_markdown: str
    protected_values: dict[str, str]
    replacements: dict[str, str]
    headings: list[tuple[int, str, str]]
    references: list[DocumentReference]
    categories: list[str]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)


def write_json_atomic(path: Path, value: Any) -> None:
    write_text_atomic(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def decode_component(name: str) -> str:
    decoded = unquote(name).replace("/", "／").replace("\\", "＼").strip()
    return decoded or "_"


def decoded_relative_path(path: Path) -> PurePosixPath:
    return PurePosixPath(*(decode_component(part) for part in path.parts))


def should_skip_document(path: PurePosixPath) -> bool:
    if path.name in {"index.php.html", "index.html"}:
        return True
    return any(part.startswith(NOISY_NAMESPACES) for part in path.parts)


def source_path_to_output(path: Path) -> str | None:
    decoded = decoded_relative_path(path)
    if should_skip_document(decoded) or decoded.suffix.lower() != ".html":
        return None
    return decoded.with_suffix(".md").as_posix()


def wiki_page_name_from_url(url: str) -> tuple[str, str] | None:
    parsed = urlparse(url)
    if parsed.netloc and parsed.netloc != urlparse(WIKI_ORIGIN).netloc:
        return None
    path = unquote(parsed.path)
    if path == "/btd6/index.php":
        title = normalize_space(parse_qs(parsed.query).get("title", [""])[0])
        if not title:
            return None
        page_name = title
    elif path.startswith(WIKI_PATH_PREFIX):
        page_name = path[len(WIKI_PATH_PREFIX) :].strip("/")
    else:
        return None
    if not page_name:
        page_name = "首页"
    return page_name, unquote(parsed.fragment or "")


def wiki_url_to_output(url: str) -> tuple[str, str] | None:
    page = wiki_page_name_from_url(url)
    if page is None:
        return None
    page_name, fragment = page
    decoded = decoded_relative_path(Path(page_name + ".html"))
    if should_skip_document(decoded):
        return None
    return decoded.with_suffix(".md").as_posix(), fragment


def canonical_wiki_url(url: str) -> str:
    parsed = urlparse(urljoin(WIKI_ORIGIN, url))
    page = wiki_page_name_from_url(parsed.geturl())
    if page is None:
        return urlunparse(parsed._replace(fragment=""))
    page_name, _ = page
    encoded_name = quote(page_name, safe="/:()（）·•,，_-.!！")
    return f"{WIKI_ORIGIN}{WIKI_PATH_PREFIX}{encoded_name}"


def source_url_from_relative_path(path: str) -> str:
    decoded = decoded_relative_path(Path(path)).with_suffix("").as_posix()
    return canonical_wiki_url(f"{WIKI_PATH_PREFIX}{decoded}")


def slugify_heading(text: str) -> str:
    text = normalize_space(unquote(text)).lower()
    text = re.sub(r"[\u0000-\u001f]", "", text)
    text = re.sub(r"[\s]+", "-", text)
    text = re.sub(r"[!\"#$%&'()*+,./:;<=>?@\[\\\]^`{|}~，。！？；：“”‘’（）【】《》]+", "", text)
    return text.strip("-") or "section"


def markdown_destination(target: str) -> str:
    if any(char.isspace() for char in target) or any(char in target for char in "()<>\\"):
        return f"<{target.replace('>', '%3E')}>"
    return target


def find_content_root(soup: BeautifulSoup) -> Tag | BeautifulSoup:
    for selector in (
        "#mw-content-text .mw-parser-output",
        "#mw-content-text",
        ".mw-parser-output",
        "#content",
        "main",
        "article",
        "body",
    ):
        node = soup.select_one(selector)
        if node is not None:
            return node
    return soup


def extract_page_title(soup: BeautifulSoup, fallback: str) -> str:
    heading = soup.select_one("#firstHeading")
    if heading:
        title = normalize_space(heading.get_text(" ", strip=True))
        if title:
            return title
    if soup.title:
        title = normalize_space(soup.title.get_text(" ", strip=True))
        title = re.sub(r"\s*[-_]\s*BTD6.*$", "", title, flags=re.IGNORECASE)
        if title:
            return title
    return fallback


def extract_categories(soup: BeautifulSoup) -> list[str]:
    categories: list[str] = []
    for link in soup.select(".mw-normal-catlinks a, .catlinks a"):
        text = normalize_space(link.get_text(" ", strip=True))
        if text and text not in {"分类", "页面分类"} and text not in categories:
            categories.append(text)
    return categories


def clean_content_tree(content: Tag | BeautifulSoup) -> None:
    for comment in content.find_all(string=lambda item: isinstance(item, Comment)):
        comment.extract()
    for tag_name in DROP_TAGS:
        for node in content.find_all(tag_name):
            node.decompose()
    for selector in DROP_SELECTORS:
        for node in content.select(selector):
            node.decompose()
    for node in content.select("[style]"):
        # A previous selector may have decomposed an ancestor; BeautifulSoup
        # leaves such descendants with ``attrs=None`` in the precomputed list.
        if node.attrs is None:
            continue
        style = str(node.get("style", "")).replace(" ", "").lower()
        if "display:none" in style or "visibility:hidden" in style:
            node.decompose()


class MarkdownRenderer:
    def __init__(self, *, page_url: str, output_rel_path: str) -> None:
        self.page_url = page_url
        self.output_rel_path = output_rel_path
        self.references: list[DocumentReference] = []
        self.protected_values: dict[str, str] = {}
        self.replacements: dict[str, str] = {}
        self.headings: list[tuple[int, str, str]] = []
        self._heading_counts: dict[str, int] = {}

    def render(self, raw_html: str, *, fallback_title: str) -> RenderedPage:
        soup = BeautifulSoup(raw_html, "html.parser")
        title = extract_page_title(soup, fallback_title)
        categories = extract_categories(soup)
        content_root = find_content_root(soup)
        content = BeautifulSoup(str(content_root), "html.parser")
        clean_content_tree(content)

        title_token = self._protect_heading(1, title)
        body = self._render_block_children(content).strip()
        if body.startswith(title_token):
            protected = body
        else:
            protected = f"{title_token}\n\n{body}".strip()
        reachable = self._reachable_tokens(protected)
        return RenderedPage(
            title=title,
            protected_markdown=protected,
            protected_values={
                token: value
                for token, value in self.protected_values.items()
                if token in reachable
            },
            replacements={
                token: value
                for token, value in self.replacements.items()
                if token in reachable
            },
            headings=self.headings,
            references=[ref for ref in self.references if ref.token in reachable],
            categories=categories,
        )

    def _reachable_tokens(self, markdown: str) -> set[str]:
        reachable = set(PROTECTED_TOKEN_RE.findall(markdown))
        pending = list(reachable)
        while pending:
            token = pending.pop()
            for nested in PROTECTED_TOKEN_RE.findall(self.replacements.get(token, "")):
                if nested not in reachable:
                    reachable.add(nested)
                    pending.append(nested)
        return reachable

    def _new_token(self, kind: str, value: str, description: str) -> str:
        token = f"@@KB{kind}_{len(self.replacements) + 1:06d}@@"
        self.replacements[token] = value
        self.protected_values[token] = description
        return token

    def _protect_heading(self, level: int, text: str) -> str:
        clean = normalize_space(text)
        base_slug = slugify_heading(clean)
        count = self._heading_counts.get(base_slug, 0)
        self._heading_counts[base_slug] = count + 1
        slug = base_slug if count == 0 else f"{base_slug}-{count}"
        self.headings.append((level, clean, slug))
        markdown = f"{'#' * level} {clean}"
        return self._new_token("HEADING", markdown, f"{level} 级标题“{clean}”")

    def _protect_reference(
        self,
        *,
        markdown: str,
        label: str,
        target: str,
        internal: bool,
        target_document: str = "",
        media: bool = False,
    ) -> str:
        kind = "MEDIA" if media else "REF"
        token = self._new_token(kind, markdown, f"引用“{label}” -> {target}")
        self.references.append(
            DocumentReference(
                token=token,
                markdown=markdown,
                label=label,
                target=target,
                internal=internal,
                target_document=target_document,
            )
        )
        return token

    def _render_block_children(self, node: Tag | BeautifulSoup) -> str:
        blocks: list[str] = []
        inline_parts: list[str] = []

        def flush_inline() -> None:
            text = normalize_space("".join(inline_parts))
            inline_parts.clear()
            if text:
                blocks.append(text)

        for child in node.children:
            if isinstance(child, NavigableString):
                inline_parts.append(str(child))
                continue
            if not isinstance(child, Tag):
                continue
            if child.name in BLOCK_TAGS:
                flush_inline()
                rendered = self._render_block(child).strip()
                if rendered:
                    blocks.append(rendered)
            else:
                inline_parts.append(self._render_inline(child))
        flush_inline()
        return "\n\n".join(blocks)

    def _render_block(self, node: Tag) -> str:
        name = node.name.lower()
        if re.fullmatch(r"h[1-6]", name):
            text = normalize_space(node.get_text(" ", strip=True))
            return self._protect_heading(int(name[1]), text) if text else ""
        if name == "p":
            return normalize_space(self._render_inline_children(node))
        if name in {"ul", "ol"}:
            return self._render_list(node)
        if name == "table":
            return self._render_table(node)
        if name == "blockquote":
            text = self._render_block_children(node) or self._render_inline_children(node)
            return "\n".join(f"> {line}" if line else ">" for line in text.splitlines())
        if name == "pre":
            text = node.get_text("", strip=False).strip("\n")
            fence = "````" if "```" in text else "```"
            if not text:
                return ""
            markdown = f"{fence}\n{text}\n{fence}"
            return self._new_token("BLOCK", markdown, "预格式化数据块（由程序原样保留）")
        if name == "hr":
            return "---"
        if name == "dl":
            parts: list[str] = []
            for child in node.find_all(["dt", "dd"], recursive=False):
                text = normalize_space(self._render_inline_children(child))
                if not text:
                    continue
                parts.append(f"**{text}**" if child.name == "dt" else f": {text}")
            return "\n".join(parts)
        if name in {"li", "dt", "dd", "caption"}:
            return normalize_space(self._render_inline_children(node))
        return self._render_block_children(node)

    def _render_inline_children(self, node: Tag) -> str:
        return "".join(self._render_inline(child) for child in node.children)

    def _render_inline(self, node: Tag | NavigableString) -> str:
        if isinstance(node, NavigableString):
            return re.sub(r"\s+", " ", str(node))
        if not isinstance(node, Tag):
            return ""
        name = node.name.lower()
        if name == "br":
            return "<br>"
        if name == "a":
            label = normalize_space(node.get_text(" ", strip=True))
            image = node.find("img")
            if not label and image is not None:
                label = normalize_space(str(image.get("alt", "")))
            href = str(node.get("href", "") or "").strip()
            if not href or href.lower().startswith(("javascript:", "mailto:")):
                return label
            return self._render_link(href=href, label=label or href)
        if name == "img":
            src = str(node.get("src", "") or "").strip()
            alt = normalize_space(str(node.get("alt", "") or "")) or "图片"
            if not src:
                return f"[图片: {alt}]"
            target = urljoin(self.page_url, src)
            markdown = f"![{alt}]({markdown_destination(target)})"
            return self._protect_reference(
                markdown=markdown,
                label=alt,
                target=target,
                internal=False,
                media=True,
            )
        inner = self._render_inline_children(node)
        if name in {"strong", "b"} and inner.strip():
            return f"**{inner.strip()}**"
        if name in {"em", "i"} and inner.strip():
            return f"*{inner.strip()}*"
        if name == "code" and inner.strip():
            marker = "``" if "`" in inner else "`"
            return f"{marker}{inner.strip()}{marker}"
        if name in {"s", "del"} and inner.strip():
            return f"~~{inner.strip()}~~"
        if name in BLOCK_TAGS:
            return self._render_block(node)
        return inner

    def _render_link(self, *, href: str, label: str) -> str:
        absolute = urljoin(self.page_url, href)
        parsed = urlparse(absolute)
        internal_target = wiki_url_to_output(absolute)
        if internal_target is not None:
            target_document, fragment = internal_target
            current_parent = PurePosixPath(self.output_rel_path).parent.as_posix()
            relative = posixpath.relpath(target_document, current_parent)
            if not relative.startswith("."):
                relative = "./" + relative
            if fragment:
                relative += "#" + slugify_heading(fragment)
            markdown = f"[{label}]({markdown_destination(relative)})"
            return self._protect_reference(
                markdown=markdown,
                label=label,
                target=relative,
                internal=True,
                target_document=target_document,
            )
        target = urlunparse(parsed)
        markdown = f"[{label}]({markdown_destination(target)})"
        return self._protect_reference(
            markdown=markdown,
            label=label,
            target=target,
            internal=False,
        )

    def _render_list(self, node: Tag, *, depth: int = 0) -> str:
        ordered = node.name.lower() == "ol"
        lines: list[str] = []
        index = 1
        for item in node.find_all("li", recursive=False):
            inline: list[str] = []
            nested: list[Tag] = []
            for child in item.children:
                if isinstance(child, Tag) and child.name in {"ul", "ol"}:
                    nested.append(child)
                else:
                    inline.append(self._render_inline(child))
            text = normalize_space("".join(inline))
            marker = f"{index}." if ordered else "-"
            if text:
                lines.append(f"{'  ' * depth}{marker} {text}")
            for child_list in nested:
                nested_text = self._render_list(child_list, depth=depth + 1)
                if nested_text:
                    lines.append(nested_text)
            index += 1
        return "\n".join(lines)

    def _render_table(self, table: Tag) -> str:
        caption = table.find("caption", recursive=False)
        caption_text = (
            normalize_space(self._render_inline_children(caption)) if caption else ""
        )
        rows: list[list[str]] = []
        for row in table.find_all("tr"):
            if row.find_parent("table") is not table:
                continue
            cells: list[str] = []
            for cell in row.find_all(["th", "td"], recursive=False):
                value = normalize_space(self._render_inline_children(cell))
                value = value.replace("|", "\\|").replace("\n", "<br>")
                colspan = max(1, _safe_int(cell.get("colspan"), 1))
                cells.append(value)
                cells.extend([""] * (colspan - 1))
            if cells:
                rows.append(cells)
        if not rows:
            return caption_text
        width = max(len(row) for row in rows)
        rows = [row + [""] * (width - len(row)) for row in rows]
        lines = ["| " + " | ".join(row) + " |" for row in rows]
        lines.insert(1, "| " + " | ".join(["---"] * width) + " |")
        table_text = "\n".join(lines)
        markdown = f"**{caption_text}**\n\n{table_text}" if caption_text else table_text
        return self._new_token("BLOCK", markdown, "结构化数据表（由程序原样保留）")


def _safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def restore_protected_values(markdown: str, replacements: dict[str, str]) -> str:
    result = markdown
    # Container blocks are registered after the references nested inside them.
    # Restore in reverse order so nested tokens become visible before their turn.
    for token, value in reversed(list(replacements.items())):
        count = result.count(token)
        if count != 1:
            raise ValueError(f"Protected token count mismatch for {token}: {count}")
        if token.startswith(("@@KBHEADING_", "@@KBBLOCK_")):
            value = f"\n\n{value}\n\n"
        result = result.replace(token, value)
    if PROTECTED_TOKEN_RE.search(result):
        raise ValueError("Unresolved protected token in Markdown")
    return normalize_structural_spacing(result)


def normalize_structural_spacing(markdown: str) -> str:
    """Restore block boundaries that prose-cleaning models may compact."""
    text = markdown.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"(?<!\n)\n(?=#{1,6}\s)", "\n\n", text)
    text = re.sub(r"^(#{1,6}\s+[^\n]+)\n(?!\n|\Z)", r"\1\n\n", text, flags=re.MULTILINE)
    text = re.sub(
        r"(?<!\n)\n(?=\|[^\n]+\|\n\|\s*(?::?-{3,}))",
        "\n\n",
        text,
    )
    return text.strip()


def repair_existing_document_spacing(
    output_root: Path, documents: dict[str, Any]
) -> int:
    repaired = 0
    for output_path, record in documents.items():
        if not isinstance(record, dict) or record.get("status") != "active":
            continue
        path = output_root / output_path
        if not path.is_file():
            continue
        original = path.read_text(encoding="utf-8", errors="ignore")
        normalized = normalize_structural_spacing(original) + "\n"
        if normalized == original:
            continue
        write_text_atomic(path, normalized)
        record["content_sha256"] = sha256_text(normalized)
        repaired += 1
    return repaired


def build_toc(headings: list[tuple[int, str, str]]) -> str:
    visible = [(level, text, slug) for level, text, slug in headings if level >= 2]
    if not visible:
        return ""
    base_level = min(level for level, _, _ in visible)
    lines = ["## 目录", ""]
    for level, text, slug in visible:
        indent = "  " * max(0, level - base_level)
        lines.append(f"{indent}- [{text}](#{slug})")
    return "\n".join(lines)


def build_related_documents(
    references: Iterable[DocumentReference], *, current_document: str
) -> str:
    rows: list[str] = []
    seen: set[str] = set()
    for reference in references:
        if not reference.internal or not reference.target_document:
            continue
        if reference.target_document == current_document:
            continue
        key = reference.target_document.lower()
        if key in seen:
            continue
        seen.add(key)
        rows.append(f"- {reference.markdown}")
    if not rows:
        return ""
    return "## 相关文档\n\n" + "\n".join(rows)


def yaml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def render_frontmatter(metadata: dict[str, Any]) -> str:
    lines = ["---"]
    for key, value in metadata.items():
        lines.append(f"{key}: {yaml_scalar(value)}")
    lines.append("---")
    return "\n".join(lines)


def assemble_document(
    page: RenderedPage,
    cleaned_protected_markdown: str,
    *,
    metadata: dict[str, Any],
    output_rel_path: str,
) -> str:
    body = restore_protected_values(cleaned_protected_markdown, page.replacements)
    body_lines = body.splitlines()
    title_line = body_lines[0] if body_lines and body_lines[0].startswith("# ") else f"# {page.title}"
    remainder = "\n".join(body_lines[1:]).strip() if body_lines else body.strip()
    parts = [render_frontmatter(metadata), title_line]
    toc = build_toc(page.headings)
    if toc:
        parts.append(toc)
    if remainder:
        parts.append(remainder)
    related = build_related_documents(page.references, current_document=output_rel_path)
    if related:
        parts.append(related)
    return "\n\n".join(part.strip() for part in parts if part.strip()) + "\n"


def load_crawler_metadata(input_root: Path) -> tuple[dict[str, dict[str, Any]], str]:
    candidates = [input_root.parent / "metadata.json", input_root / "metadata.json"]
    for path in candidates:
        if not path.exists():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        records = raw.get("pages", {}) if isinstance(raw, dict) else {}
        by_path: dict[str, dict[str, Any]] = {}
        if isinstance(records, dict):
            for url, item in records.items():
                if not isinstance(item, dict):
                    continue
                rel_path = str(item.get("path", "") or "").strip()
                if rel_path.startswith(input_root.name + "/"):
                    rel_path = rel_path[len(input_root.name) + 1 :]
                if rel_path:
                    by_path[rel_path] = {**item, "url": str(item.get("url", url) or url)}
        return by_path, str(raw.get("base_url", "") or "")
    return {}, ""


def collect_source_documents(input_root: Path) -> list[SourceDocument]:
    metadata_by_path, _ = load_crawler_metadata(input_root)
    selected: dict[str, SourceDocument] = {}
    for source_path in sorted(input_root.rglob("*.html")):
        rel_path = source_path.relative_to(input_root).as_posix()
        output_rel = source_path_to_output(Path(rel_path))
        if output_rel is None:
            continue
        raw_bytes = source_path.read_bytes()
        record = metadata_by_path.get(rel_path, {})
        source_url = canonical_wiki_url(
            str(record.get("url", "") or source_url_from_relative_path(rel_path))
        )
        document = SourceDocument(
            source_path=source_path,
            source_rel_path=rel_path,
            output_rel_path=output_rel,
            source_url=source_url,
            source_sha256=sha256_bytes(raw_bytes),
            fetched_at=str(record.get("fetched_at", "") or ""),
        )
        previous = selected.get(output_rel)
        if previous is None or _source_preference(document) < _source_preference(previous):
            selected[output_rel] = document
    return sorted(selected.values(), key=lambda item: item.output_rel_path)


def _source_preference(document: SourceDocument) -> tuple[int, int, int, str]:
    return (
        0 if document.fetched_at else 1,
        document.source_rel_path.count("%"),
        len(document.source_rel_path),
        document.source_rel_path,
    )


def load_manifest(output_root: Path) -> dict[str, Any]:
    path = output_root / "manifest.json"
    if not path.exists():
        return {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "generator_version": GENERATOR_VERSION,
            "documents": {},
        }
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"Invalid knowledge manifest: {path}") from exc
    if not isinstance(value, dict) or not isinstance(value.get("documents"), dict):
        raise ValueError(f"Invalid knowledge manifest structure: {path}")
    return value


def read_document_frontmatter(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---\n", 4)
    if end < 0:
        return {}
    metadata: dict[str, Any] = {}
    for raw_line in text[4:end].splitlines():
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
    return metadata


def reconcile_interrupted_documents(
    *,
    output_root: Path,
    documents: dict[str, Any],
    cleaning_profile: str,
) -> int:
    """Recover per-document writes made after the last manifest checkpoint."""
    reconciled = 0
    for output_path, previous in list(documents.items()):
        if not isinstance(previous, dict):
            continue
        target = output_root / output_path
        metadata = read_document_frontmatter(target)
        disk_version = _safe_int(metadata.get("document_version"), 0)
        manifest_version = _safe_int(previous.get("document_version"), 0)
        if disk_version <= manifest_version:
            continue
        if str(metadata.get("source_sha256", "")) != str(previous.get("source_sha256", "")):
            continue

        history = list(previous.get("history", []) or [])
        archived = (
            output_root
            / ".history"
            / Path(output_path).with_suffix("")
            / f"v{manifest_version:04d}.md"
        )
        if manifest_version > 0 and not any(
            _safe_int(item.get("document_version"), 0) == manifest_version
            for item in history
            if isinstance(item, dict)
        ):
            history.append(
                {
                    "document_version": manifest_version,
                    "source_sha256": str(previous.get("source_sha256", "")),
                    "content_sha256": str(previous.get("content_sha256", "")),
                    "converted_at": str(previous.get("converted_at", "")),
                    "archive_path": archived.relative_to(output_root).as_posix()
                    if archived.exists()
                    else "",
                }
            )
        current_text = target.read_text(encoding="utf-8", errors="ignore")
        updated = dict(previous)
        updated.update(metadata)
        updated.update(
            {
                "content_sha256": sha256_text(current_text),
                "status": "active",
                "history": history,
                "cleaning_profile": cleaning_profile,
                "llm_error": "",
            }
        )
        documents[output_path] = updated
        reconciled += 1
    return reconciled


def archive_previous_document(
    *, output_root: Path, output_rel_path: str, version: int
) -> str:
    current = output_root / output_rel_path
    if not current.exists():
        return ""
    history_path = (
        output_root
        / ".history"
        / Path(output_rel_path).with_suffix("")
        / f"v{version:04d}.md"
    )
    history_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(current, history_path)
    return history_path.relative_to(output_root).as_posix()


def build_catalog(output_root: Path, documents: dict[str, Any]) -> None:
    active = [
        (path, record)
        for path, record in documents.items()
        if isinstance(record, dict)
        and record.get("status") == "active"
        and (output_root / path).is_file()
    ]
    active.sort(key=lambda item: (str(item[1].get("title", "")), item[0]))
    lines = [
        "# BTD6 Wiki 文档目录",
        "",
        f"> 文档数：{len(active)}。本目录由转换器自动生成。",
        "",
    ]
    grouped: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for path, record in active:
        title = str(record.get("title", "") or Path(path).stem)
        group = title[0].upper() if title and title[0].isascii() else (title[0] if title else "_")
        grouped.setdefault(group, []).append((path, record))
    for group in sorted(grouped):
        lines.extend([f"## {group}", ""])
        for path, record in grouped[group]:
            title = str(record.get("title", "") or Path(path).stem)
            version = _safe_int(record.get("document_version"), 1)
            lines.append(f"- [{title}]({markdown_destination('./' + path)}) (v{version})")
        lines.append("")
    write_text_atomic(output_root / "README.md", "\n".join(lines).rstrip() + "\n")


def validate_local_links(output_root: Path, documents: dict[str, Any]) -> dict[str, Any]:
    unresolved: list[dict[str, str]] = []
    active_paths = {
        path
        for path, record in documents.items()
        if isinstance(record, dict) and record.get("status") == "active"
    }
    for path, record in documents.items():
        if not isinstance(record, dict) or record.get("status") != "active":
            continue
        for target in record.get("internal_references", []) or []:
            target_path = str(target or "")
            if target_path and target_path not in active_paths:
                unresolved.append({"source": path, "target": target_path})
    report = {
        "checked_at": utc_now_iso(),
        "active_documents": len(active_paths),
        "unresolved_count": len(unresolved),
        "unresolved": unresolved,
    }
    write_json_atomic(output_root / "link_report.json", report)
    return report


def _convert_one(
    document: SourceDocument,
    *,
    cleaner: Any,
    llm_clean_strict: bool,
    document_version: int,
) -> tuple[str, dict[str, Any]]:
    raw_html = document.source_path.read_text(encoding="utf-8", errors="ignore")
    renderer = MarkdownRenderer(
        page_url=document.source_url,
        output_rel_path=document.output_rel_path,
    )
    page = renderer.render(raw_html, fallback_title=Path(document.output_rel_path).stem)
    protected = page.protected_markdown
    llm_cleaned = False
    llm_error = ""
    if cleaner is not None:
        try:
            protected = cleaner.clean_markdown(
                protected,
                title=page.title,
                source_path=document.source_rel_path,
                protected_values=page.protected_values,
            )
            llm_cleaned = True
        except Exception as exc:
            if llm_clean_strict:
                raise
            llm_error = f"{type(exc).__name__}: {exc}"

    converted_at = utc_now_iso()
    metadata = {
        "title": page.title,
        "source_url": document.source_url,
        "source_path": document.source_rel_path,
        "source_sha256": document.source_sha256,
        "document_version": document_version,
        "generator_version": GENERATOR_VERSION,
        "converted_at": converted_at,
        "llm_cleaned": llm_cleaned,
    }
    if document.fetched_at:
        metadata["source_fetched_at"] = document.fetched_at
    markdown = assemble_document(
        page,
        protected,
        metadata=metadata,
        output_rel_path=document.output_rel_path,
    )
    internal_references = sorted(
        {
            ref.target_document
            for ref in page.references
            if ref.internal and ref.target_document
        }
    )
    record = {
        **metadata,
        "output_path": document.output_rel_path,
        "content_sha256": sha256_text(markdown),
        "status": "active",
        "categories": page.categories,
        "internal_references": internal_references,
        "reference_count": len(page.references),
        "llm_error": llm_error,
    }
    return markdown, record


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
    force: bool = False,
) -> dict[str, Any]:
    if not input_root.exists() or not input_root.is_dir():
        raise ValueError(f"Input directory not found: {input_root}")
    output_root.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(output_root)
    documents_manifest: dict[str, Any] = manifest.setdefault("documents", {})
    source_documents = collect_source_documents(input_root)

    cleaner = None
    llm_model = ""
    if llm_clean:
        from llm_cleaner import LLMKnowledgeCleaner, config_from_env

        config = config_from_env(
            env_file=env_file,
            max_chunk_chars=llm_clean_max_chars,
            chunk_overlap_chars=llm_clean_overlap_chars,
        )
        cleaner = LLMKnowledgeCleaner(config)
        llm_model = config.model

    desired_profile = f"markdown-v{GENERATOR_VERSION}:llm={llm_model or 'off'}"
    reconciled = reconcile_interrupted_documents(
        output_root=output_root,
        documents=documents_manifest,
        cleaning_profile=desired_profile,
    )
    manifest.update(
        {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "generator_version": GENERATOR_VERSION,
            "updated_at": utc_now_iso(),
            "source_root": str(input_root.as_posix()),
            "output_root": str(output_root.as_posix()),
            "cleaning_profile": desired_profile,
            "documents": documents_manifest,
        }
    )
    if reconciled:
        write_json_atomic(output_root / "manifest.json", manifest)
    tasks: list[tuple[SourceDocument, int]] = []
    skipped = 0
    active_source_paths = {item.output_rel_path for item in source_documents}
    for document in source_documents:
        previous = documents_manifest.get(document.output_rel_path, {})
        unchanged = (
            isinstance(previous, dict)
            and previous.get("source_sha256") == document.source_sha256
            and previous.get("cleaning_profile") == desired_profile
            and (not llm_clean or bool(previous.get("llm_cleaned")))
            and (output_root / document.output_rel_path).is_file()
        )
        if unchanged and not force:
            previous["status"] = "active"
            skipped += 1
            continue
        previous_version = _safe_int(previous.get("document_version"), 0) if isinstance(previous, dict) else 0
        tasks.append((document, previous_version + 1))

    converted = 0
    llm_failed = 0
    failures: list[dict[str, str]] = []
    changes_since_checkpoint = 0

    def handle_result(document: SourceDocument, version: int, result: tuple[str, dict[str, Any]]) -> None:
        nonlocal converted, llm_failed, changes_since_checkpoint
        markdown, record = result
        previous = documents_manifest.get(document.output_rel_path, {})
        history = list(previous.get("history", []) or []) if isinstance(previous, dict) else []
        if isinstance(previous, dict) and previous.get("document_version"):
            old_version = _safe_int(previous.get("document_version"), version - 1)
            archived_path = archive_previous_document(
                output_root=output_root,
                output_rel_path=document.output_rel_path,
                version=old_version,
            )
            history.append(
                {
                    "document_version": old_version,
                    "source_sha256": str(previous.get("source_sha256", "")),
                    "content_sha256": str(previous.get("content_sha256", "")),
                    "converted_at": str(previous.get("converted_at", "")),
                    "archive_path": archived_path,
                }
            )
        record["history"] = history
        record["cleaning_profile"] = desired_profile
        write_text_atomic(output_root / document.output_rel_path, markdown)
        documents_manifest[document.output_rel_path] = record
        converted += 1
        changes_since_checkpoint += 1
        if llm_clean and not record.get("llm_cleaned"):
            llm_failed += 1
        if changes_since_checkpoint >= 10:
            manifest["updated_at"] = utc_now_iso()
            write_json_atomic(output_root / "manifest.json", manifest)
            changes_since_checkpoint = 0

    workers = max(1, int(workers))
    if workers == 1:
        for document, version in tasks:
            try:
                handle_result(
                    document,
                    version,
                    _convert_one(
                        document,
                        cleaner=cleaner,
                        llm_clean_strict=llm_clean_strict,
                        document_version=version,
                    ),
                )
            except Exception as exc:
                failures.append({"source": document.source_rel_path, "error": f"{type(exc).__name__}: {exc}"})
                if llm_clean_strict:
                    raise
    else:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_map = {
                executor.submit(
                    _convert_one,
                    document,
                    cleaner=cleaner,
                    llm_clean_strict=llm_clean_strict,
                    document_version=version,
                ): (document, version)
                for document, version in tasks
            }
            for future in as_completed(future_map):
                document, version = future_map[future]
                try:
                    handle_result(document, version, future.result())
                except Exception as exc:
                    failures.append({"source": document.source_rel_path, "error": f"{type(exc).__name__}: {exc}"})
                    if llm_clean_strict:
                        raise

    missing = 0
    for output_path, record in documents_manifest.items():
        if output_path not in active_source_paths and isinstance(record, dict):
            if record.get("status") != "source_missing":
                missing += 1
            record["status"] = "source_missing"

    spacing_repaired = repair_existing_document_spacing(output_root, documents_manifest)

    manifest.update(
        {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "generator_version": GENERATOR_VERSION,
            "updated_at": utc_now_iso(),
            "source_root": str(input_root.as_posix()),
            "output_root": str(output_root.as_posix()),
            "cleaning_profile": desired_profile,
            "documents": documents_manifest,
        }
    )
    write_json_atomic(output_root / "manifest.json", manifest)
    build_catalog(output_root, documents_manifest)
    link_report = validate_local_links(output_root, documents_manifest)
    summary = {
        "source_documents": len(source_documents),
        "reconciled_after_interruption": reconciled,
        "converted": converted,
        "skipped_unchanged": skipped,
        "source_missing": missing,
        "spacing_repaired": spacing_repaired,
        "llm_enabled": llm_clean,
        "llm_model": llm_model,
        "llm_failed": llm_failed,
        "failed": len(failures),
        "failures": failures,
        "unresolved_links": link_report["unresolved_count"],
        "output_root": str(output_root.as_posix()),
        "manifest": str((output_root / "manifest.json").as_posix()),
    }
    return summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Convert crawled BTD6 Wiki HTML into a versioned Markdown document folder"
    )
    parser.add_argument("--input", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--llm-clean", action="store_true")
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--llm-clean-max-chars", type=int, default=None)
    parser.add_argument("--llm-clean-overlap-chars", type=int, default=None)
    parser.add_argument("--llm-clean-strict", action="store_true")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--force", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    result = transform_dataset(
        args.input,
        args.output,
        llm_clean=args.llm_clean,
        env_file=args.env_file,
        llm_clean_max_chars=args.llm_clean_max_chars,
        llm_clean_overlap_chars=args.llm_clean_overlap_chars,
        llm_clean_strict=args.llm_clean_strict,
        workers=args.workers,
        force=args.force,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
