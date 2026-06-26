from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Iterable
from urllib import error, request

from bs4 import BeautifulSoup


class LLMCleaningError(RuntimeError):
    """Raised when LLM-assisted knowledge cleaning fails."""


@dataclass(frozen=True)
class LLMCleanerConfig:
    api_key: str
    api_base_url: str
    model: str
    request_timeout: int = 60
    max_retries: int = 3
    retry_delay: float = 0.8
    temperature: float = 0.0
    max_chunk_chars: int = 6000
    chunk_overlap_chars: int = 300
    max_output_tokens: int = 0


def load_env_file(path: Path) -> None:
    if not path.exists() or not path.is_file():
        return

    for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key in os.environ:
            continue
        value = value.strip()
        if (value.startswith('"') and value.endswith('"')) or (
            value.startswith("'") and value.endswith("'")
        ):
            value = value[1:-1]
        os.environ[key] = value


def config_from_env(
    *,
    env_file: Path | None = None,
    max_chunk_chars: int | None = None,
    chunk_overlap_chars: int | None = None,
) -> LLMCleanerConfig:
    if env_file is not None:
        load_env_file(env_file)

    api_key = os.getenv("KB_LLM_API_KEY", "").strip()
    if not api_key:
        raise LLMCleaningError("缺少环境变量 KB_LLM_API_KEY，无法启用知识库 LLM 清洗")

    api_base_url = (
        os.getenv("KB_LLM_API_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
    )
    model = os.getenv("KB_LLM_MODEL", "gpt-4o-mini").strip()
    if "," in model:
        model = model.split(",", 1)[0].strip()
    if not model:
        raise LLMCleaningError("缺少环境变量 KB_LLM_MODEL，无法启用知识库 LLM 清洗")

    return LLMCleanerConfig(
        api_key=api_key,
        api_base_url=api_base_url,
        model=model,
        request_timeout=_env_int("KB_LLM_REQUEST_TIMEOUT", 60),
        max_retries=_env_int("KB_LLM_MAX_RETRIES", 3),
        retry_delay=_env_float("KB_LLM_RETRY_DELAY", 0.8),
        temperature=_env_float("KB_LLM_TEMPERATURE", 0.0),
        max_chunk_chars=max_chunk_chars
        or _env_int("KB_LLM_MAX_CHUNK_CHARS", 6000),
        chunk_overlap_chars=chunk_overlap_chars
        if chunk_overlap_chars is not None
        else _env_int("KB_LLM_CHUNK_OVERLAP_CHARS", 300),
        max_output_tokens=_env_int("KB_LLM_MAX_OUTPUT_TOKENS", 0),
    )


class LLMKnowledgeCleaner:
    def __init__(self, config: LLMCleanerConfig) -> None:
        if config.max_chunk_chars < 1000:
            raise ValueError("max_chunk_chars must be at least 1000")
        if config.chunk_overlap_chars < 0:
            raise ValueError("chunk_overlap_chars must be non-negative")
        self.config = config

    def clean_html(self, html: str, *, title: str, source_path: str = "") -> str:
        blocks = extract_readable_blocks(html)
        if not blocks:
            return html

        chunks = chunk_blocks(
            blocks,
            max_chars=self.config.max_chunk_chars,
            overlap_chars=min(self.config.chunk_overlap_chars, self.config.max_chunk_chars // 4),
        )
        cleaned_chunks: list[str] = []
        total = len(chunks)
        for index, chunk in enumerate(chunks, start=1):
            cleaned_chunks.append(
                self.clean_chunk(
                    chunk,
                    title=title,
                    source_path=source_path,
                    chunk_index=index,
                    chunk_count=total,
                )
            )

        cleaned_text = normalize_cleaned_text("\n\n".join(cleaned_chunks))
        return render_cleaned_text_html(title=title, text=cleaned_text)

    def clean_chunk(
        self,
        text: str,
        *,
        title: str,
        source_path: str,
        chunk_index: int,
        chunk_count: int,
    ) -> str:
        messages = [
            {
                "role": "system",
                "content": (
                    "你是 BTD6 Wiki 知识库清洗器。你的任务是清洗噪音，保留事实，"
                    "禁止总结、改写结论、补充外部知识或删除有效数据。"
                    "必须保留所有数值、升级码、英文缩写、中文专名、版本号、价格、伤害、穿透、攻速、射程和表格行信息。"
                    "删除导航、编辑入口、重复页脚、无意义图片文件名和页面模板噪音。"
                    "输出纯文本，不要 Markdown 标题，不要代码块，不要解释。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"页面标题: {title or 'unknown'}\n"
                    f"来源路径: {source_path or 'unknown'}\n"
                    f"分块: {chunk_index}/{chunk_count}\n\n"
                    "请清洗下面这段文本。保留原始事实和顺序，表格内容可整理为紧凑文本行。\n\n"
                    f"{text}"
                ),
            },
        ]
        return self._chat(messages)

    def _chat(self, messages: list[dict[str, str]]) -> str:
        payload: dict[str, object] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
        }
        if self.config.max_output_tokens > 0:
            payload["max_tokens"] = self.config.max_output_tokens

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = request.Request(
            url=f"{self.config.api_base_url}/chat/completions",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.config.api_key}",
            },
        )

        last_error: Exception | None = None
        for attempt in range(1, self.config.max_retries + 2):
            try:
                with request.urlopen(req, timeout=self.config.request_timeout) as resp:
                    raw = resp.read().decode("utf-8")
                data = json.loads(raw)
                choice = data["choices"][0]
                finish_reason = str(choice.get("finish_reason", "") or "")
                if finish_reason == "length":
                    raise LLMCleaningError(
                        "LLM 清洗输出被截断，请调小 --llm-clean-max-chars 或提高 KB_LLM_MAX_OUTPUT_TOKENS"
                    )
                content = str(choice.get("message", {}).get("content", "") or "").strip()
                if not content:
                    raise LLMCleaningError("LLM 清洗返回空内容")
                return strip_code_fences(content)
            except error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="ignore")
                last_error = LLMCleaningError(f"LLM 接口 HTTP 错误: {exc.code} {detail}")
            except (error.URLError, TimeoutError, json.JSONDecodeError, KeyError, IndexError) as exc:
                last_error = exc

            if attempt <= self.config.max_retries:
                time.sleep(self.config.retry_delay * attempt)

        raise LLMCleaningError(f"LLM 清洗失败: {last_error}") from last_error


def extract_readable_blocks(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "canvas", "iframe"]):
        tag.decompose()

    block_tags = [
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "p",
        "li",
        "th",
        "td",
        "blockquote",
        "pre",
        "code",
        "dt",
        "dd",
        "caption",
    ]
    blocks: list[str] = []
    seen: set[str] = set()
    for node in soup.find_all(block_tags):
        if node.find_parent(block_tags):
            continue
        text = normalize_inline_text(node.get_text(" ", strip=True))
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        blocks.append(text)

    if blocks:
        return blocks

    fallback = normalize_inline_text((soup.body or soup).get_text(" ", strip=True))
    return [fallback] if fallback else []


def chunk_blocks(blocks: Iterable[str], *, max_chars: int, overlap_chars: int) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    def flush() -> None:
        nonlocal current, current_len
        if not current:
            return
        chunks.append("\n".join(current).strip())
        if overlap_chars > 0:
            overlap: list[str] = []
            overlap_len = 0
            for block in reversed(current):
                add_len = len(block) + (1 if overlap else 0)
                if overlap and overlap_len + add_len > overlap_chars:
                    break
                overlap.append(block)
                overlap_len += add_len
            current = list(reversed(overlap))
            current_len = overlap_len
        else:
            current = []
            current_len = 0

    for raw_block in blocks:
        block = raw_block.strip()
        if not block:
            continue
        if len(block) > max_chars:
            flush()
            current = []
            current_len = 0
            chunks.extend(split_long_block(block, max_chars=max_chars, overlap_chars=overlap_chars))
            continue

        add_len = len(block) + (1 if current else 0)
        if current and current_len + add_len > max_chars:
            flush()
            add_len = len(block) + (1 if current else 0)
        current.append(block)
        current_len += add_len

    flush()
    return [chunk for chunk in chunks if chunk]


def split_long_block(text: str, *, max_chars: int, overlap_chars: int) -> list[str]:
    chunks: list[str] = []
    start = 0
    overlap = min(overlap_chars, max_chars // 4)
    while start < len(text):
        end = min(len(text), start + max_chars)
        if end < len(text):
            split_at = max(
                text.rfind("。", start, end),
                text.rfind("；", start, end),
                text.rfind("，", start, end),
                text.rfind(" ", start, end),
            )
            if split_at > start + max(200, max_chars // 3):
                end = split_at + 1
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


def render_cleaned_text_html(*, title: str, text: str) -> str:
    safe_title = escape(title or "wiki content")
    paragraphs = [
        f"<p>{escape(part)}</p>"
        for part in re.split(r"\n{2,}", text)
        if part.strip()
    ]
    body = "\n".join(paragraphs) if paragraphs else "<p></p>"
    return (
        "<!doctype html>\n"
        "<html lang=\"zh-CN\">\n"
        "<head>\n"
        "  <meta charset=\"utf-8\">\n"
        f"  <title>{safe_title}</title>\n"
        "</head>\n"
        "<body>\n"
        f"<h1>{safe_title}</h1>\n"
        f"{body}\n"
        "</body>\n"
        "</html>\n"
    )


def normalize_inline_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def normalize_cleaned_text(text: str) -> str:
    lines = [normalize_inline_text(line) for line in text.splitlines()]
    compact = "\n".join(line for line in lines if line)
    return re.sub(r"\n{3,}", "\n\n", compact).strip()


def strip_code_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    return stripped.strip()


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default
