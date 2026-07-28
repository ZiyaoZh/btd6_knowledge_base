from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from urllib import error, request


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

    def clean_markdown(
        self,
        markdown: str,
        *,
        title: str,
        source_path: str = "",
        protected_values: dict[str, str] | None = None,
    ) -> str:
        """Clean Markdown while treating structural/link tokens as immutable.

        HTML links are resolved before this method is called.  The converter
        replaces headings and complete Markdown links with tokens, then passes
        their human-readable values here as context.  Exact token validation
        prevents a successful-looking LLM response from silently breaking the
        document graph.
        """
        protected_values = dict(protected_values or {})
        expected_tokens = Counter(PROTECTED_TOKEN_RE.findall(markdown))
        unknown_tokens = set(expected_tokens) - set(protected_values)
        if unknown_tokens:
            raise LLMCleaningError(
                "Markdown 清洗包含未登记的保护 token: "
                + ", ".join(sorted(unknown_tokens)[:5])
            )

        blocks = split_markdown_blocks(markdown)
        chunks = chunk_blocks(
            blocks,
            max_chars=self.config.max_chunk_chars,
            # Overlap is useful for plain-text extraction, but duplicates
            # protected Markdown structures during a rewrite.
            overlap_chars=0,
        )
        if not chunks:
            return markdown

        cleaned_chunks: list[str] = []
        total = len(chunks)
        for index, chunk in enumerate(chunks, start=1):
            chunk_tokens = Counter(PROTECTED_TOKEN_RE.findall(chunk))
            chunk_facts = Counter(FACT_ATOM_RE.findall(chunk))
            token_legend = "\n".join(
                f"- {token}: {protected_values[token]}"
                for token in chunk_tokens
            )
            messages = [
                {
                    "role": "system",
                    "content": (
                        "你是 BTD6 Wiki 的 Markdown 文档清洗器。只删除网页模板噪音、重复导航和无意义残片，"
                        "并改善段落换行；禁止总结、补充事实、修改数值、改写结论或改变原文顺序。"
                        "所有形如 @@KB...@@ 的 token 都代表已经由程序解析好的标题、文档链接或媒体引用，"
                        "必须逐字保留在原有位置，不能删除、复制、改名或放进代码块。"
                        "保留 Markdown 列表、表格和段落结构。只输出清洗后的 Markdown 正文，不要解释。"
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"页面标题: {title or 'unknown'}\n"
                        f"来源路径: {source_path or 'unknown'}\n"
                        f"分块: {index}/{total}\n"
                        "本块受保护 token 的含义如下（仅供理解，不要展开 token）：\n"
                        f"{token_legend or '- 无'}\n\n"
                        "请清洗下面的 Markdown：\n\n"
                        f"{chunk}"
                    ),
                },
            ]
            cleaned = ""
            validation_error: LLMCleaningError | None = None
            semantic_attempts = max(1, min(self.config.max_retries + 1, 3))
            for semantic_attempt in range(1, semantic_attempts + 1):
                cleaned = normalize_markdown_cleaned_text(self._chat(messages))
                validation_error = validate_markdown_chunk(
                    source=chunk,
                    cleaned=cleaned,
                    expected_tokens=chunk_tokens,
                    expected_facts=chunk_facts,
                )
                if validation_error is None:
                    break
                if semantic_attempt < semantic_attempts:
                    messages[1]["content"] = (
                        "上一次输出未通过程序校验："
                        f"{validation_error}。请严格保留全部 token、数值和事实后重试。\n\n"
                        + messages[1]["content"]
                    )
            if validation_error is not None:
                raise validation_error
            cleaned_chunks.append(cleaned)

        result = normalize_markdown_cleaned_text("\n\n".join(cleaned_chunks))
        if Counter(PROTECTED_TOKEN_RE.findall(result)) != expected_tokens:
            raise LLMCleaningError("LLM 清洗后的页面保护 token 校验失败")
        return result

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


PROTECTED_TOKEN_RE = re.compile(r"@@KB(?:HEADING|REF|MEDIA|BLOCK)_\d{6}@@")
FACT_ATOM_RE = re.compile(
    r"(?<![\w])(?:\d+(?:[.,:/-]\d+)*(?:%|倍|级|秒|帧|金币|猴币)?|[A-Z][A-Z0-9-]{1,})(?![\w])"
)


def split_markdown_blocks(markdown: str) -> list[str]:
    """Split Markdown on blank lines without flattening structural blocks."""
    normalized = markdown.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []
    return [block.strip() for block in re.split(r"\n{2,}", normalized) if block.strip()]


def normalize_markdown_cleaned_text(text: str) -> str:
    text = strip_code_fences(text).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def validate_markdown_chunk(
    *,
    source: str,
    cleaned: str,
    expected_tokens: Counter[str],
    expected_facts: Counter[str],
) -> LLMCleaningError | None:
    if Counter(PROTECTED_TOKEN_RE.findall(cleaned)) != expected_tokens:
        return LLMCleaningError("LLM 修改了 Markdown 结构或引用 token，已拒绝该输出")
    if Counter(FACT_ATOM_RE.findall(cleaned)) != expected_facts:
        return LLMCleaningError("LLM 修改了数值、版本号或英文缩写，已拒绝该输出")
    source_plain_len = len(PROTECTED_TOKEN_RE.sub("", source).strip())
    cleaned_plain_len = len(PROTECTED_TOKEN_RE.sub("", cleaned).strip())
    if source_plain_len >= 200 and cleaned_plain_len < source_plain_len * 0.55:
        return LLMCleaningError("LLM 输出相对原文过短，疑似错误总结或删减")
    return None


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
