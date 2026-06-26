# btd6_knowledge_base

BTD6 Wiki 本地知识库工具链，提供从页面爬取、清洗、建库到检索的完整流程。

项目核心能力：

- 爬取 BTD6 Wiki 页面并保存原始 HTML
- 一次清洗：解码 URL 路径、合并编码/中文重名副本，并过滤非正文 Wiki 命名空间页面
- 可选 LLM 辅助清洗：读取 `.env` 中的 `KB_LLM_API_KEY`、`KB_LLM_API_BASE_URL`、`KB_LLM_MODEL`，按分块清洗长页面
- 二次清洗：建库时提取可检索文本并输出标准化语料
- SQLite FTS5 全文检索（支持中文关键词组合、别名扩展、大小写不敏感）
- 文件内文本块提取（按文件名 + 多关键词，按关键词顺序拼接，字符数可控）

## 1. 目录结构

- `crawler.py`：爬虫
- `decode_and_clean_html.py`：一次清洗（原 `clean_wiki_html.py` 已改名）
- `clean_index_text.py`：二次清洗逻辑
- `search_framework.py`：建库与检索底层实现
- `kb_interface.py`：统一 CLI 入口（推荐使用）
- `aliases.json`：别名配置
- `API.md`：接口文档

数据目录：

- `wiki_data/btd6`：原始爬取数据
- `wiki_data_cleaned/btd6`：一次清洗输出
- `wiki_data_second_cleaned/btd6`：二次清洗输出（索引语料）
- `search_index.db`：SQLite 索引

当前清洗口径：

- 保留游戏正文页面、回合列表、更新历史和常规资料页。
- 跳过 `特殊:`、`模板:`、`模块:`、`分类:`、`文件:`、`MediaWiki:`、`Widget:`、`气球塔防6:` 等非正文命名空间页面。
- 跳过 `index.php.html` 这类登录/差异页面。
- URL 编码路径和中文路径解码后重名时，只保留一个可读路径副本。
- 建库阶段会再次应用同样的路径过滤，防止旧清洗目录或手工文件把噪声重新写入索引。

## 2. 环境要求

- Python 3.10+
- 推荐使用虚拟环境

安装依赖（按当前代码最小依赖）：

```bash
pip install requests beautifulsoup4
```

## 3. 快速开始

### 3.1 一条命令从爬取到可检索

```bash
python kb_interface.py ingest \
  --url "https://wiki.biligame.com/btd6/%E9%A6%96%E9%A1%B5" \
  --max-pages 500 \
  --delay 0.2
```

刷新已存在页面时加 `--overwrite-existing`，否则爬虫会保持旧行为：已存在的 HTML 文件不覆盖。

```bash
python kb_interface.py ingest \
  --url "https://wiki.biligame.com/btd6/%E9%A6%96%E9%A1%B5" \
  --max-pages 500 \
  --delay 0.2 \
  --overwrite-existing
```

如需启用 LLM 辅助清洗：

```bash
python kb_interface.py ingest \
  --url "https://wiki.biligame.com/btd6/%E9%A6%96%E9%A1%B5" \
  --max-pages 500 \
  --overwrite-existing \
  --llm-clean \
  --env-file ../../../.env \
  --llm-clean-max-chars 6000
```

LLM 清洗会先执行确定性 HTML 清洗，再将清洗后的文本按块发送给 OpenAI-compatible `/chat/completions` 接口。每个分块独立请求，不保留跨分块会话历史，避免长页面撑爆上下文。模型输出被截断时会提示调小 `--llm-clean-max-chars` 或提高 `KB_LLM_MAX_OUTPUT_TOKENS`。

### 3.2 已有一次清洗数据时，重建数据库

```bash
python kb_interface.py build \
  --corpus wiki_data_cleaned/btd6 \
  --second-clean-output wiki_data_second_cleaned/btd6 \
  --db search_index.db
```

如需从现有原始 HTML 重新清洗并建库：

```bash
rm -rf wiki_data_cleaned/btd6 wiki_data_second_cleaned/btd6 search_index.db search_index.db-shm search_index.db-wal
python decode_and_clean_html.py \
  --input wiki_data/btd6 \
  --output wiki_data_cleaned/btd6
python kb_interface.py build \
  --corpus wiki_data_cleaned/btd6 \
  --second-clean-output wiki_data_second_cleaned/btd6 \
  --db search_index.db
```

### 3.3 现有文件全量 LLM 清洗与建库

适用于已经有 `wiki_data/btd6` 原始 HTML，只想重新做全量 LLM 清洗、二次清洗和建库，不重新爬站。以下命令假设从仓库根目录进入知识库目录后执行：

```bash
cd plugins/btd6bot_plugin/btd6_knowledge_base
```

当前仓库数据规模的 token 估算（2026-06-26，按 `KB_LLM_MAX_CHUNK_CHARS=6000`、`KB_LLM_CHUNK_OVERLAP_CHARS=300`）：

- 原始 HTML：`3660` 个文件。
- 路径过滤和去重后实际进入 LLM 清洗：`587` 个 HTML。
- LLM 请求数：约 `839` 次 `/chat/completions`。
- LLM 正文分块字符数：约 `193.5` 万字符；含系统提示和每块元信息约 `214.3` 万字符。
- input tokens 估算：约 `129` 万到 `163` 万。该区间用 `o200k_base` / `cl100k_base` 做代理估算；DeepSeek 等 OpenAI-compatible 服务的精确 tokenizer 可能略有差异。
- 建议总预算：按 `220` 万到 `340` 万 tokens 预留，覆盖模型输出、tokenizer 差异和少量重试。

严格全量 LLM 清洗命令如下。该流程会删除已有生成物 `wiki_data_cleaned/btd6`、`wiki_data_second_cleaned/btd6` 和 `search_index.db*`，但不会删除原始 `wiki_data/btd6`。

```bash
rm -rf \
  wiki_data_cleaned/btd6 \
  wiki_data_second_cleaned/btd6 \
  search_index.db \
  search_index.db-shm \
  search_index.db-wal
```

```bash
python decode_and_clean_html.py \
  --input wiki_data/btd6 \
  --output wiki_data_cleaned/btd6 \
  --llm-clean \
  --env-file ../../../.env \
  --llm-clean-max-chars 6000 \
  --llm-clean-overlap-chars 300 \
  --llm-clean-strict \
  --workers 4
```

`--llm-clean-strict` 会在任一页面或分块 LLM 清洗失败时中断，适合需要确认“全量都经过 LLM”的场景。如果去掉该参数，失败页面会回退为确定性清洗结果；此时需要检查最终输出中的 `llm_failed_html=0` 后再建库。

如果中途停止后需要继续跑，可保留已有输出并追加 `--resume-output`，脚本会跳过已经写出的目标文件：

```bash
python decode_and_clean_html.py \
  --input wiki_data/btd6 \
  --output wiki_data_cleaned/btd6 \
  --llm-clean \
  --env-file ../../../.env \
  --llm-clean-max-chars 6000 \
  --llm-clean-overlap-chars 300 \
  --llm-clean-strict \
  --workers 4 \
  --resume-output
```

清洗成功后重建二次清洗语料和 SQLite 索引：

```bash
python kb_interface.py build \
  --corpus wiki_data_cleaned/btd6 \
  --second-clean-output wiki_data_second_cleaned/btd6 \
  --db search_index.db
```

建库后可用查询做快速验收：

```bash
python kb_interface.py search \
  --query "太阳神 献祭" \
  --top-n 10 \
  --db search_index.db \
  --corpus wiki_data_second_cleaned/btd6 \
  --alias-file aliases.json
```

### 3.4 查询

```bash
python kb_interface.py search \
  --query "太阳神 献祭" \
  --top-n 10
```

默认返回的是 `wiki_data_second_cleaned/btd6` 下的文件路径。

### 3.5 按文件提取相关文本块

```bash
python kb_interface.py extract \
  --file "MOAB消除器.html" \
  --keywords "消除器 大炮" \
  --max-chars 8000
```

返回 JSON，包含：目标文件、关键词列表、拼接后的文本和字符计数。

## 4. 常用命令

### 4.1 仅爬虫

```bash
python crawler.py \
  --url "https://wiki.biligame.com/btd6/%E9%A6%96%E9%A1%B5" \
  --output wiki_data \
  --max-pages 50 \
  --delay 0.5 \
  --overwrite-existing
```

### 4.2 仅一次清洗

```bash
python decode_and_clean_html.py \
  --input wiki_data/btd6 \
  --output wiki_data_cleaned/btd6 \
  --llm-clean \
  --env-file ../../../.env
```

LLM 清洗相关环境变量：

- `KB_LLM_API_KEY`：必填，模型 API Key。
- `KB_LLM_API_BASE_URL`：OpenAI-compatible API 根地址，默认 `https://api.openai.com/v1`。
- `KB_LLM_MODEL`：清洗模型，默认 `gpt-4o-mini`。
- `KB_LLM_MAX_CHUNK_CHARS`：每个清洗分块最大输入字符数，默认 `6000`。
- `KB_LLM_CHUNK_OVERLAP_CHARS`：分块重叠字符数，默认 `300`。
- `KB_LLM_REQUEST_TIMEOUT`：单次请求超时秒数，默认 `60`。
- `KB_LLM_MAX_RETRIES`：失败重试次数，默认 `3`。
- `KB_LLM_RETRY_DELAY`：重试基础等待秒数，默认 `0.8`。
- `KB_LLM_TEMPERATURE`：清洗请求温度，默认 `0.0`。
- `KB_LLM_MAX_OUTPUT_TOKENS`：可选，限制模型输出 token；不设置时不传该参数。

知识库清洗不会读取或回退到机器人聊天用的 `LLM_API_KEY`、`LLM_API_BASE_URL`、`LLM_MODEL`、`LLM_REQUEST_TIMEOUT`，两套配置互相独立。

### 4.3 底层建库与检索

```bash
python search_framework.py build \
  --corpus wiki_data_cleaned/btd6 \
  --second-clean-output wiki_data_second_cleaned/btd6 \
  --db search_index.db

python search_framework.py search \
  --query "回合 列表" \
  --top-k 10 \
  --db search_index.db \
  --corpus wiki_data_second_cleaned/btd6
```

## 5. 检索特性

- 多关键词组合查询：组间 AND，组内 OR
- 数字关键词降权：数字词默认作为弱约束，优先保证文本关键词召回
- 中文连写兼容：例如 `回合 列表` 可召回 `回合列表`
- 前缀兜底：例如 `太阳神` 可召回 `太阳神庙`
- 英文大小写不敏感：例如 `MOAB` 与 `moab` 结果一致
- FTS 漏召回兜底：对中英混合词可降级到子串匹配补召回

## 6. 文件内提取特性

- 输入：文件名/路径 + 多关键词
- 多关键词按顺序处理并拼接结果
- 自动去重关键词
- 输出总字符数不超过 `--max-chars`（默认 8000）

## 7. 别名配置

`aliases.json` 格式示例：

```json
{
  "etienne": ["艾蒂安", "埃蒂安"],
  "回旋镖猴": ["boomerang", "boomerang monkey"]
}
```

## 8. 结果与排错

1. 查询为空时先确认数据库是最新构建。
2. 若改动了清洗逻辑，建议重新执行 build。
3. 检查查询命令中的 `--corpus` 是否与目标语料目录一致。

## 9. 更多说明

详细参数和接口说明见 `API.md`。
