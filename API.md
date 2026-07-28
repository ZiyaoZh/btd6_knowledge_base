# BTD6 Markdown 知识库 API

## CLI

### `convert`

从已有 Wiki HTML 增量生成 Markdown 文档：

```bash
python3 kb_interface.py convert \
  [--input wiki_data/btd6] \
  [--output knowledge_docs] \
  [--llm-clean] \
  [--env-file .env] \
  [--llm-clean-max-chars 6000] \
  [--llm-clean-overlap-chars 300] \
  [--llm-clean-strict] \
  [--workers 4] \
  [--force]
```

返回对象的主要字段：

| 字段 | 含义 |
| --- | --- |
| `source_documents` | 路径过滤和编码去重后的源页面数 |
| `converted` | 本轮成功写入的文档数 |
| `skipped_unchanged` | 源码与清洗配置未变化的跳过数 |
| `source_missing` | 本轮首次发现源码缺失的文档数 |
| `llm_failed` | LLM 连续校验失败后回退的页面数 |
| `failed` | 没有成功生成文档的页面数 |
| `unresolved_links` | 指向当前文档集外本地目标的链接数 |
| `manifest` | 版本 manifest 路径 |

### `ingest`

抓取 Wiki 后立即执行增量转换：

```bash
python3 kb_interface.py ingest \
  --url URL \
  [--max-pages 500] \
  [--delay 0.2] \
  [--raw-output wiki_data] \
  [--markdown-output knowledge_docs] \
  [--resume] \
  [--overwrite-existing] \
  [convert 的全部 LLM 参数]
```

`--resume` 跳过 metadata 中已经访问过的 URL；刷新现有页面时应使用普通模式和 `--overwrite-existing`。

### `search`

```bash
python3 kb_interface.py search \
  --query "关键词" \
  [--top-n 10] \
  [--corpus knowledge_docs] \
  [--alias-file aliases.json]
```

返回匹配 Markdown 文件路径数组。搜索直接读取文件夹，不读取或创建数据库。

### `extract`

```bash
python3 kb_interface.py extract \
  --file "忍者猴.md" \
  --keywords "路线3 DDT" \
  [--corpus knowledge_docs] \
  [--alias-file aliases.json] \
  [--max-chars 8000] \
  [--top-k 8]
```

返回按相关度选出的 Markdown 章节，最终文本保持文档顺序。

## Python 接口

### `kb_interface.interface_convert`

```python
interface_convert(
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
) -> dict[str, Any]
```

### `kb_interface.interface_search_with_metadata`

```python
interface_search_with_metadata(
    query: str,
    top_n: int,
    corpus_dir: Path = Path("knowledge_docs"),
    alias_file: Path | None = Path("aliases.json"),
    query_variants: list[str] | None = None,
    entity_terms: list[str] | None = None,
    mechanic_terms: list[str] | None = None,
    upgrade_terms: list[str] | None = None,
) -> list[dict]
```

候选包含：

- `path`、`title`
- `score`、`confidence`
- `reasons`、`query_variant`
- `channel="markdown_scan"`
- `snippet`

### `kb_interface.interface_search`

参数与元数据接口一致，返回候选路径列表。

### `kb_interface.interface_extract_paragraphs`

按 Markdown 标题拆分章节并返回：

```json
{
  "file": "/absolute/path/忍者猴.md",
  "query": "路线3 DDT",
  "text": "### 路线3\n...",
  "chars": 1234,
  "max_chars": 8000,
  "paragraphs": [
    {
      "section": "路线3",
      "level": 3,
      "content": "### 路线3\n...",
      "score": 45.0,
      "matched_terms": ["路线3"]
    }
  ],
  "mode": "markdown_sections"
}
```

## 转换器接口

```python
wiki_to_markdown.transform_dataset(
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
) -> dict[str, Any]
```

转换器写入单篇文档时使用同目录临时文件和原子替换。manifest、全局目录和链接报告在页面处理结束后统一更新。

## Manifest 契约

`knowledge_docs/manifest.json` 顶层包含：

- `schema_version`
- `generator_version`
- `updated_at`
- `source_root` / `output_root`
- `cleaning_profile`
- `documents`

`documents` 以相对 Markdown 路径为键。状态取值：

- `active`：源码存在且文档可用。
- `source_missing`：源码未出现在本轮输入中；文档保留但不进入自动目录。

历史版本位于 `.history`，运行时搜索和目录生成均明确排除该目录。

## 运行时契约

- 机器人通过 `interface_search*` 搜索 `knowledge_docs`，通过 `interface_extract_paragraphs` 按标题层级提取内容。
- 搜索和提取接口只接收 Markdown 语料目录，不接受索引数据库参数。
- `knowledge_docs` 是唯一运行时语料目录；原始 `wiki_data` 只用于增量转换。
