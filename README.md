# BTD6 Markdown 知识库

该目录把 BTD6 Wiki 转换为可直接阅读、可直接检索、可增量更新的一组 Markdown 文档。运行时不依赖 SQLite、FTS 或向量数据库；当前约 600 篇正文的规模适合直接扫描文件夹。

## 架构

| 阶段 | 输入 | 输出 | 责任边界 |
| --- | --- | --- | --- |
| 抓取 | Wiki URL | `wiki_data/btd6/**/*.html` | URL 规范化、源码哈希、抓取元数据 |
| DOM 预处理 | 原始 HTML | 结构化 Markdown 草稿 | 选择正文、保留标题/表格/列表、解析链接目标 |
| LLM 清洗 | 带保护 token 的 Markdown | 可读 Markdown 正文 | 只去噪和调整段落，不负责解析链接 |
| 版本化写入 | 清洗结果 + manifest | `knowledge_docs/**/*.md` | 原子写入、版本递增、旧版归档、链接报告 |
| 运行时检索 | 用户查询 | Markdown 文件和章节 | 直接扫描标题、路径、标题层级和正文 |

核心文件：

- `crawler.py`：抓取页面。统一编码/中文 URL、`oldid` URL 和 fragment，并在抓取前过滤特殊命名空间。
- `wiki_to_markdown.py`：HTML 到版本化 Markdown 的转换器。
- `llm_cleaner.py`：OpenAI-compatible LLM 客户端和输出完整性校验。
- `markdown_store.py`：无数据库文件搜索与按章节提取。
- `kb_interface.py`：统一 Python/CLI 接口。
- `aliases.json`：中英文名、俗称和别名。
- `API.md`：详细接口约定。

## 文档目录

```text
knowledge_docs/
├── README.md              # 自动生成的全局文档目录
├── manifest.json          # 每篇文档的版本、源码和内容哈希
├── link_report.json       # 未解析的本地文档引用
├── 忍者猴.md
├── 回合列表.md
├── 回合列表/
│   └── 默认.md
└── .history/
    └── 忍者猴/
        └── v0001.md
```

每篇文档包含：

- YAML front matter：标题、源 URL、源文件、源码 SHA-256、文档版本、转换器版本、转换时间和 LLM 状态。
- 原始 Wiki 标题层级。
- 自动生成的页内目录。
- Markdown 表格、列表、代码块、图片说明和内联文档链接。
- 去重后的“相关文档”列表。

## 快速开始

在本目录执行以下命令。

从已有原始 HTML 增量更新正式文档库，并启用 LLM 清洗：

```bash
python3 kb_interface.py convert \
  --input wiki_data/btd6 \
  --output knowledge_docs \
  --llm-clean \
  --env-file ../../../.env \
  --workers 4
```

相同源码哈希、相同转换器版本和相同清洗配置的文档会被跳过。连续运行该命令不会重复请求 LLM。上次 LLM 失败并回退的页面会在下次运行时自动重试。

只验证确定性转换，不调用 LLM：

```bash
python3 kb_interface.py convert \
  --input wiki_data/btd6 \
  --output /tmp/btd6-knowledge-preview \
  --workers 4
```

直接搜索 Markdown 文件夹：

```bash
python3 kb_interface.py search \
  --query "忍者猴 下路" \
  --top-n 5 \
  --corpus knowledge_docs
```

按标题层级提取相关章节：

```bash
python3 kb_interface.py extract \
  --file "忍者猴.md" \
  --keywords "路线3 DDT" \
  --corpus knowledge_docs \
  --max-chars 8000
```

## Wiki 更新

抓取并转换可以用一条命令完成：

```bash
python3 kb_interface.py ingest \
  --url "https://wiki.biligame.com/btd6/%E9%A6%96%E9%A1%B5" \
  --max-pages 1000 \
  --delay 0.2 \
  --raw-output wiki_data \
  --markdown-output knowledge_docs \
  --overwrite-existing \
  --llm-clean \
  --env-file ../../../.env \
  --workers 4
```

更新流程不会删除正式文档：

1. 爬虫覆盖变化的原始 HTML，并在 `wiki_data/metadata.json` 记录最新源码哈希和历史哈希。
2. 转换器比较 `manifest.json` 中的源码哈希，只转换变化页或上次 LLM 失败页。
3. 覆盖文档前，将当前版本复制到 `.history/<文档路径>/vNNNN.md`。
4. 新文档的 `document_version` 加一，并原子替换目标文件。
5. 重建全局目录与 `link_report.json`。

`--force` 会强制重建全部页面并产生新版本，通常只在转换器行为需要重新验证时使用。

## 链接保护

链接转换不交给模型猜测。转换器先在完整 DOM 中读取每个 `<a href>`，将 Wiki URL 规范化并计算相对 `.md` 路径，然后用 `@@KBREF_NNNNNN@@` 代替完整链接。标题、表格、代码块和媒体引用也使用各自的保护 token。

LLM 能看到 token 对应的标题或目标文档说明，但只能返回 token。输出必须同时满足：

- 所有保护 token 的名称和数量完全一致。
- 所有数值、百分比、版本号、升级码和大写缩写完全一致。
- 正文长度没有异常缩短。
- 没有代码围栏包装整个响应。

校验通过后程序才恢复 Markdown 标题和链接。语义校验失败会定向重试；连续失败时，非严格模式回退为确定性 Markdown，并在 manifest 写入 `llm_cleaned=false` 和错误原因。`--llm-clean-strict` 用于小批量验收，不建议直接用于首次全量更新。

## 版本字段

`manifest.json` 中每篇文档记录：

- `source_sha256`：原始 HTML 内容哈希。
- `content_sha256`：最终 Markdown 内容哈希。
- `document_version`：该文档的单调递增版本。
- `generator_version`：转换规则版本。
- `cleaning_profile`：是否启用 LLM 以及模型名。
- `history`：历史版本哈希和归档路径。
- `internal_references`：该文档引用的其他本地文档。
- `llm_cleaned` / `llm_error`：模型清洗结果。

源码从本次抓取集合消失时，manifest 将其标记为 `source_missing`，不会自动删除现有文档，避免抓取异常造成资料丢失。

## 环境变量

知识库只读取 `KB_LLM_*`，不会回退到聊天模型的 `LLM_*`：

- `KB_LLM_API_KEY`：必填。
- `KB_LLM_API_BASE_URL`：OpenAI-compatible API 根地址。
- `KB_LLM_MODEL`：清洗模型。
- `KB_LLM_MAX_CHUNK_CHARS`：单块最大字符数，默认 `6000`。
- `KB_LLM_REQUEST_TIMEOUT`：单请求超时，默认 `60` 秒。
- `KB_LLM_MAX_RETRIES`：HTTP 和语义校验重试基数，默认 `3`。
- `KB_LLM_RETRY_DELAY`：HTTP 重试等待基数。
- `KB_LLM_TEMPERATURE`：默认 `0.0`。
- `KB_LLM_MAX_OUTPUT_TOKENS`：可选；留空时不传 `max_tokens`。

## 验证

```bash
python3 ../tests/test_markdown_knowledge_base.py -v
python3 ../tests/evaluate_knowledge_search.py
python3 ../tests/evaluate_knowledge_grounding.py
```

上线前至少确认：转换结果 `failed=0`、最终重跑结果 `llm_failed=0`、`link_report.json` 中只剩已确认的源站缺页，以及搜索评测首位命中率没有回退。
