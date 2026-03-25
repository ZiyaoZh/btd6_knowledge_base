# BTD6 Knowledge Base 接口文档

## 1. 项目总览
本项目提供三段式知识库流水线：

1. 爬取：从 BTD6 Wiki 抓取原始页面到 `wiki_data`。
2. 一次清洗（解码并清洗）：将 URL 编码路径解码并进行 HTML 主体清洗，输出到 `wiki_data_cleaned`。
3. 二次清洗 + 建库：在建库时提取可检索文本，输出二次清洗语料到 `wiki_data_second_cleaned`，并写入 SQLite FTS 索引 `search_index.db`。

默认统一入口为 `kb_interface.py`。

---

## 2. 目录与产物约定

- 原始爬虫输出：`wiki_data/btd6`
- 一次清洗输出：`wiki_data_cleaned/btd6`
- 二次清洗输出（建库时生成）：`wiki_data_second_cleaned/btd6`
- 索引数据库：`search_index.db`

查询接口默认返回**二次清洗目录**下的文件路径。

---

## 3. CLI 接口

### 3.1 统一入口：`kb_interface.py`

#### 3.1.1 ingest（爬取 + 一次清洗 + 二次清洗建库）

```bash
python kb_interface.py ingest \
  --url <起始URL> \
  [--max-pages 500] \
  [--delay 0.2] \
  [--raw-output wiki_data] \
  [--clean-output wiki_data_cleaned/btd6] \
  [--second-clean-output wiki_data_second_cleaned/btd6] \
  [--db search_index.db] \
  [--resume]
```

参数说明：

- `--url`：必填，起始页面 URL。
- `--max-pages`：最大爬取页数。
- `--delay`：请求间隔秒数。
- `--raw-output`：原始爬虫输出根目录。
- `--clean-output`：一次清洗输出目录。
- `--second-clean-output`：二次清洗输出目录。
- `--db`：SQLite 索引文件路径。
- `--resume`：开启断点续爬模式。

返回：JSON，包含 `raw_output`、`clean_output`、`second_clean_output`、`db_path`、`crawled_pages`、`failed_pages`。

#### 3.1.2 build（从一次清洗语料重建索引并输出二次清洗语料）

```bash
python kb_interface.py build \
  [--corpus wiki_data_cleaned/btd6] \
  [--second-clean-output wiki_data_second_cleaned/btd6] \
  [--db search_index.db]
```

参数说明：

- `--corpus`：一次清洗语料目录。
- `--second-clean-output`：二次清洗语料输出目录（会重建）。
- `--db`：SQLite 索引路径。

#### 3.1.3 search（查询）

```bash
python kb_interface.py search \
  --query "关键词1 关键词2" \
  [--top-n 10] \
  [--db search_index.db] \
  [--corpus wiki_data_second_cleaned/btd6] \
  [--alias-file aliases.json]
```

参数说明：

- `--query`：必填，查询语句。
- `--top-n`：返回结果数量。
- `--db`：索引数据库路径。
- `--corpus`：结果路径前缀目录（默认二次清洗目录）。
- `--alias-file`：别名字典 JSON 文件。

返回：JSON 字符串数组，每项为匹配 HTML 文件路径。

#### 3.1.4 extract（按文件名 + 关键词提取相关文本块）

```bash
python kb_interface.py extract \
  --file "MOAB消除器.html" \
  --keywords "消除器 大炮" \
  [--corpus wiki_data_second_cleaned/btd6] \
  [--max-chars 8000]
```

参数说明：

- `--file`：必填，文件名或文件路径。可传绝对路径、相对语料根路径，或仅文件名（唯一匹配）。
- `--keywords`：必填，关键词串，支持多关键词（空格、逗号等分隔）。
- `--corpus`：用于解析文件名的语料根目录，默认 `wiki_data_second_cleaned/btd6`。
- `--max-chars`：输出最大字符数，默认 `8000`。

返回：JSON 对象，包含：

- `file`：解析后的文件路径
- `keywords`：关键词列表（去重后）
- `text`：按关键词顺序拼接的相关文本块
- `chars`：输出字符数
- `max_chars`：字符上限

---

### 3.2 一次清洗脚本：`decode_and_clean_html.py`

说明：该脚本是原 `clean_wiki_html.py` 的重命名版本，职责为“解码并清洗”。

```bash
python decode_and_clean_html.py \
  [--input wiki_data/btd6] \
  [--output wiki_data_cleaned/btd6]
```

行为特点：

- 对 URL 编码文件名进行解码。
- 冲突文件名不再输出 `__dup`，重复解码名会跳过。
- 输出标准化 HTML 内容。

---

### 3.3 低层搜索脚本：`search_framework.py`

#### build

```bash
python search_framework.py build \
  [--corpus wiki_data_cleaned/btd6] \
  [--second-clean-output wiki_data_second_cleaned/btd6] \
  [--db search_index.db]
```

#### search

```bash
python search_framework.py search \
  --query "太阳神 献祭" \
  [--top-k 10] \
  [--db search_index.db] \
  [--corpus wiki_data_second_cleaned/btd6] \
  [--alias-file aliases.json]
```

---

### 3.4 爬虫脚本：`crawler.py`

```bash
python crawler.py \
  [--url https://wiki.biligame.com/btd6/%E9%A6%96%E9%A1%B5] \
  [--output wiki_data] \
  [--max-pages 50] \
  [--delay 0.5] \
  [--enable-llm] \
  [--resume]
```

---

## 4. Python 接口（可直接 import）

### 4.1 `kb_interface.py`

- `interface_ingest(url, max_pages, delay, raw_output, clean_output, second_clean_output, db_path, resume) -> dict`
- `interface_search(query, top_n, db_path, corpus_dir, alias_file) -> List[str]`
- `interface_extract(file_name, keywords_query, corpus_dir, max_chars) -> dict`

### 4.2 `decode_and_clean_html.py`

- `transform_dataset(input_root: Path, output_root: Path) -> None`

### 4.3 `search_framework.py`

- `build_index(corpus_dir: Path, db_path: Path, second_clean_output: Path = DEFAULT_INDEX_CORPUS) -> None`
- `search_file_paths(db_path: Path, query: str, top_k: int, corpus_dir: Path, alias_file: Path | None) -> List[str]`

---

## 5. 查询语义说明

### 5.1 多关键词组合

输入如：`"狂潮 任务"`。

- 拆词后组间采用 `AND`。
- 每组内包含短语和前缀扩展（例如 `"太阳神" OR 太阳神*`）。
- 对中文连写词额外有紧凑词兜底（例如 `"回合 列表"` 兼容 `"回合列表"`）。

### 5.2 大小写

英文检索大小写不敏感。

### 5.3 兜底召回

当 FTS 因中文/混合词分词造成漏召回时，会启用子串匹配兜底并与 FTS 结果合并。

---

## 6. aliases.json 约定

格式：

```json
{
  "alias_key": ["term1", "term2"],
  "另一别名": ["同义词A", "同义词B"]
}
```

- key 与 value 都会做规范化处理（空白归一、小写折叠用于比对）。
- 内置默认别名会与文件配置合并去重。

---

## 7. 推荐调用流程

### 7.1 从零构建

```bash
python kb_interface.py ingest --url "https://wiki.biligame.com/btd6/%E9%A6%96%E9%A1%B5"
```

### 7.2 已有一次清洗数据，重建数据库

```bash
python kb_interface.py build \
  --corpus wiki_data_cleaned/btd6 \
  --second-clean-output wiki_data_second_cleaned/btd6 \
  --db search_index.db
```

### 7.3 查询

```bash
python kb_interface.py search --query "消除器 Bomb" --top-n 10
```

---

## 8. 常见问题

1. 查询无结果但页面里有关键词？
- 先确认使用的是最新数据库。
- 重新执行 `build`。
- 检查 `--corpus` 是否指向 `wiki_data_second_cleaned/btd6`。

2. 为什么结果路径不是原始清洗目录？
- 默认已切换为二次清洗目录，便于下游使用统一文本格式。

3. 一次清洗脚本为什么找不到 `clean_wiki_html.py`？
- 该脚本已更名为 `decode_and_clean_html.py`。
