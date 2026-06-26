import argparse
import json
import os
import re
import sqlite3
import shutil
from pathlib import Path
from typing import Dict, Iterable, List, Set


DEFAULT_ALIASES: Dict[str, List[str]] = {
    "aidian": ["艾蒂安", "etienne", "埃蒂安"],
    "etienne": ["艾蒂安", "aidian", "埃蒂安"],
    "geraldo": ["杰拉尔多", "格拉尔多"],
    "psi": ["赛", "希"],
    "adora": ["阿多拉"],
    "quincy": ["昆西"],
    "gwen": ["格温多琳", "格温"],
    "sauda": ["萨乌达"],
    "corvus": ["科沃斯"],
    "ezili": ["艾泽里", "埃泽里"],
    "回旋镖猴": ["boomerang", "boomerang monkey"],
    "飞镖猴": ["dart monkey", "dart"],
}

DEFAULT_INDEX_CORPUS = Path("wiki_data_second_cleaned/btd6")
NUMERIC_TERM_RE = re.compile(r"^[+-]?\d+(?:[.,:/-]\d+)*$")
BLOCK_SPLIT_RE = re.compile(r"\n{2,}|(?<=[。！？!?])\s+")
MAX_PARAGRAPH_CHARS = 1200


def iter_html_files(root: Path) -> Iterable[Path]:
    for current_root, _, files in os.walk(root):
        for file_name in files:
            path = Path(current_root) / file_name
            if path.suffix.lower() == ".html":
                yield path


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def normalize_alias_key(text: str) -> str:
    return normalize_text(text).lower()


def split_query_terms(query: str) -> List[str]:
    """Split free-text query into keyword terms for combination search."""
    # Treat common separators as term delimiters: spaces, commas, Chinese punctuation, plus.
    parts = re.split(r"[\s,，、;；+|]+", query)
    terms: List[str] = []
    seen: Set[str] = set()
    for part in parts:
        term = normalize_text(part)
        if not term:
            continue
        key = term.lower()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
    return terms


def is_numeric_term(term: str) -> bool:
    return bool(NUMERIC_TERM_RE.fullmatch(term))


def load_aliases(alias_file: Path | None) -> Dict[str, List[str]]:
    aliases: Dict[str, List[str]] = {}
    for key, values in DEFAULT_ALIASES.items():
        aliases[normalize_alias_key(key)] = [normalize_text(v) for v in values if normalize_text(v)]

    if not alias_file:
        return aliases

    if not alias_file.exists():
        return aliases

    raw = alias_file.read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Alias file must be a JSON object: {\"alias\": [\"term1\", \"term2\"]}")

    for key, values in data.items():
        nkey = normalize_alias_key(str(key))
        if isinstance(values, list):
            extra = [normalize_text(str(v)) for v in values if normalize_text(str(v))]
        else:
            extra = [normalize_text(str(values))] if normalize_text(str(values)) else []
        if not extra:
            continue
        aliases.setdefault(nkey, [])
        aliases[nkey].extend(extra)

    # Deduplicate
    for key in list(aliases.keys()):
        seen: Set[str] = set()
        deduped: List[str] = []
        for v in aliases[key]:
            nv = normalize_text(v)
            if not nv:
                continue
            nlow = nv.lower()
            if nlow in seen:
                continue
            seen.add(nlow)
            deduped.append(nv)
        aliases[key] = deduped

    return aliases


def build_expanded_query(query: str, aliases: Dict[str, List[str]]) -> str:
    terms = split_query_terms(query)
    if not terms:
        return query

    groups: List[str] = []
    group_is_numeric: List[bool] = []
    for term in terms:
        expanded_terms: List[str] = [term]
        nbase = normalize_alias_key(term)

        if nbase in aliases:
            expanded_terms.extend(aliases[nbase])

        # Reverse lookup: term may be canonical term, include known alias keys.
        for akey, values in aliases.items():
            for v in values:
                if normalize_alias_key(v) == nbase:
                    expanded_terms.append(akey)
                    break

        normalized_terms: List[str] = []
        prefix_terms: List[str] = []
        seen: Set[str] = set()
        seen_prefix: Set[str] = set()
        for t in expanded_terms:
            nt = normalize_text(t)
            if not nt:
                continue
            key = nt.lower()
            if key in seen:
                continue
            seen.add(key)
            safe = nt.replace('"', "")
            normalized_terms.append(f'"{safe}"')

            # Prefix fallback helps CJK/compound-word recall in FTS5 unicode61.
            if " " in safe:
                continue
            if not re.fullmatch(r"[0-9A-Za-z_\u4e00-\u9fff]+", safe):
                continue
            pkey = safe.lower()
            if pkey in seen_prefix:
                continue
            seen_prefix.add(pkey)
            prefix_terms.append(f"{safe}*")

        term_variants = normalized_terms + prefix_terms
        if term_variants:
            groups.append("(" + " OR ".join(term_variants) + ")")
            group_is_numeric.append(is_numeric_term(term))

    if not groups:
        return query

    strong_groups = [grp for grp, is_num in zip(groups, group_is_numeric) if not is_num]
    weak_numeric_groups = [grp for grp, is_num in zip(groups, group_is_numeric) if is_num]

    if strong_groups and weak_numeric_groups:
        # Numeric terms are weak constraints: they should boost relevance, not block recall.
        strong_expr = " AND ".join(strong_groups)
        weak_expr = " OR ".join(weak_numeric_groups)
        and_expr = f"({strong_expr}) OR ({strong_expr} AND ({weak_expr}))"
    else:
        # Fallback to original behavior when all terms are same type.
        and_expr = " AND ".join(groups)

    if len(terms) == 1:
        return and_expr

    # For CJK text under unicode61 tokenizer, contiguous words may be indexed
    # as one token (e.g. "回合列表"). Add a compact fallback branch.
    compact = "".join(terms)
    compact = normalize_text(compact).replace('"', "")
    if not compact:
        return and_expr

    return f"({and_expr}) OR \"{compact}\""


def open_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            char_len INTEGER NOT NULL
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_documents_path ON documents(path);

        CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(
            doc_id UNINDEXED,
            title,
            path,
            content,
            tokenize='unicode61 remove_diacritics 2'
        );

        CREATE TABLE IF NOT EXISTS paragraphs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id INTEGER NOT NULL,
            path TEXT NOT NULL,
            title TEXT NOT NULL,
            section TEXT NOT NULL,
            block_index INTEGER NOT NULL,
            content TEXT NOT NULL,
            char_len INTEGER NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_paragraphs_path ON paragraphs(path);
        CREATE INDEX IF NOT EXISTS idx_paragraphs_doc_id ON paragraphs(doc_id);

        CREATE VIRTUAL TABLE IF NOT EXISTS paragraphs_fts USING fts5(
            paragraph_id UNINDEXED,
            doc_id UNINDEXED,
            title,
            path,
            section,
            content,
            tokenize='unicode61 remove_diacritics 2'
        );
        """
    )


def clear_index(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM documents;")
    conn.execute("DELETE FROM documents_fts;")
    conn.execute("DELETE FROM paragraphs;")
    conn.execute("DELETE FROM paragraphs_fts;")
    conn.commit()


def split_content_paragraphs(text: str) -> List[str]:
    """Split cleaned page text into indexable paragraph-sized blocks."""
    raw_blocks = [
        normalize_text(part)
        for part in BLOCK_SPLIT_RE.split(text)
        if normalize_text(part)
    ]
    if not raw_blocks:
        return []

    paragraphs: List[str] = []
    for block in raw_blocks:
        if len(block) <= MAX_PARAGRAPH_CHARS:
            paragraphs.append(block)
            continue

        start = 0
        while start < len(block):
            end = min(len(block), start + MAX_PARAGRAPH_CHARS)
            if end < len(block):
                split_at = max(
                    block.rfind("。", start, end),
                    block.rfind("；", start, end),
                    block.rfind("，", start, end),
                    block.rfind(" ", start, end),
                )
                if split_at > start + 200:
                    end = split_at + 1
            chunk = normalize_text(block[start:end])
            if chunk:
                paragraphs.append(chunk)
            start = end

    return paragraphs


def insert_document_paragraphs(
    conn: sqlite3.Connection,
    *,
    doc_id: int,
    rel_path: str,
    title: str,
    text: str,
) -> int:
    paragraphs = split_content_paragraphs(text)
    for block_index, content in enumerate(paragraphs):
        cur = conn.execute(
            """
            INSERT INTO paragraphs(doc_id, path, title, section, block_index, content, char_len)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (doc_id, rel_path, title, "", block_index, content, len(content)),
        )
        paragraph_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO paragraphs_fts(paragraph_id, doc_id, title, path, section, content)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (paragraph_id, doc_id, title, rel_path, "", content),
        )
    return len(paragraphs)


def build_index(corpus_dir: Path, db_path: Path, second_clean_output: Path = DEFAULT_INDEX_CORPUS) -> None:
    from clean_index_text import extract_index_fields, render_index_html

    if not corpus_dir.exists() or not corpus_dir.is_dir():
        raise ValueError(f"Corpus directory not found: {corpus_dir}")

    if second_clean_output.exists():
        shutil.rmtree(second_clean_output)
    second_clean_output.mkdir(parents=True, exist_ok=True)

    conn = open_db(db_path)
    init_schema(conn)
    clear_index(conn)

    total_docs = 0
    indexed_docs = 0

    for html_file in iter_html_files(corpus_dir):
        total_docs += 1

        raw = html_file.read_text(encoding="utf-8", errors="ignore")
        title, text = extract_index_fields(raw)
        if not text:
            continue

        rel_path = str(html_file.relative_to(corpus_dir))

        output_file = second_clean_output / rel_path
        output_file.parent.mkdir(parents=True, exist_ok=True)
        output_file.write_text(render_index_html(title, text), encoding="utf-8")

        cur = conn.execute(
            """
            INSERT INTO documents(path, title, content, char_len)
            VALUES (?, ?, ?, ?)
            """,
            (rel_path, title, text, len(text)),
        )
        doc_id = cur.lastrowid

        conn.execute(
            """
            INSERT INTO documents_fts(doc_id, title, path, content)
            VALUES (?, ?, ?, ?)
            """,
            (doc_id, title, rel_path, text),
        )
        insert_document_paragraphs(
            conn,
            doc_id=int(doc_id),
            rel_path=rel_path,
            title=title,
            text=text,
        )

        indexed_docs += 1
        if total_docs % 200 == 0:
            conn.commit()
            print(f"Scanned {total_docs} files, indexed {indexed_docs} files...")

    conn.commit()
    conn.close()
    print(
        f"Build completed. scanned={total_docs}, indexed={indexed_docs}, "
        f"db={db_path}, second_clean_output={second_clean_output}"
    )


def build_index_from_second_clean(corpus_dir: Path, db_path: Path) -> None:
    """Build index directly from second-pass cleaned corpus without re-cleaning."""
    from clean_index_text import extract_index_fields

    if not corpus_dir.exists() or not corpus_dir.is_dir():
        raise ValueError(f"Corpus directory not found: {corpus_dir}")

    conn = open_db(db_path)
    init_schema(conn)
    clear_index(conn)

    total_docs = 0
    indexed_docs = 0

    for html_file in iter_html_files(corpus_dir):
        total_docs += 1

        raw = html_file.read_text(encoding="utf-8", errors="ignore")
        title, text = extract_index_fields(raw)
        if not text:
            continue

        rel_path = str(html_file.relative_to(corpus_dir))

        cur = conn.execute(
            """
            INSERT INTO documents(path, title, content, char_len)
            VALUES (?, ?, ?, ?)
            """,
            (rel_path, title, text, len(text)),
        )
        doc_id = cur.lastrowid

        conn.execute(
            """
            INSERT INTO documents_fts(doc_id, title, path, content)
            VALUES (?, ?, ?, ?)
            """,
            (doc_id, title, rel_path, text),
        )
        insert_document_paragraphs(
            conn,
            doc_id=int(doc_id),
            rel_path=rel_path,
            title=title,
            text=text,
        )

        indexed_docs += 1
        if total_docs % 200 == 0:
            conn.commit()
            print(f"Scanned {total_docs} files, indexed {indexed_docs} files...")

    conn.commit()
    conn.close()
    print(
        f"Build completed. scanned={total_docs}, indexed={indexed_docs}, "
        f"db={db_path}, source_corpus={corpus_dir}"
    )


def search_documents(
    conn: sqlite3.Connection,
    query: str,
    fetch_k: int,
    exact_title_fold: str,
    title_prefix_like_fold: str,
) -> List[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    sql = """
    SELECT
        d.path,
        d.title,
        d.char_len,
        CASE
            WHEN lower(d.title) = ? THEN 0
            WHEN lower(d.title) LIKE ? THEN 1
            WHEN instr(lower(d.title), ?) > 0 THEN 2
            ELSE 3
        END AS title_rank,
        bm25(documents_fts, 3.0, 1.0, 1.0) AS score,
        snippet(documents_fts, 3, '[', ']', ' ... ', 24) AS snippet
    FROM documents_fts
    JOIN documents d ON d.id = documents_fts.doc_id
    WHERE documents_fts MATCH ?
    ORDER BY title_rank ASC, score ASC
    LIMIT ?;
    """
    return conn.execute(
        sql,
        (exact_title_fold, title_prefix_like_fold, exact_title_fold, query, fetch_k),
    ).fetchall()


def search_documents_fallback(
    conn: sqlite3.Connection,
    terms: List[str],
    top_k: int,
    exact_title_fold: str,
    title_prefix_like_fold: str,
) -> List[sqlite3.Row]:
    """Fallback search using substring matching when FTS misses CJK/mixed tokens."""
    conn.row_factory = sqlite3.Row
    cleaned_terms = [normalize_alias_key(t) for t in terms if normalize_text(t)]
    if not cleaned_terms:
        return []

    strong_terms = [t for t in cleaned_terms if not is_numeric_term(t)]
    weak_numeric_terms = [t for t in cleaned_terms if is_numeric_term(t)]
    if not strong_terms:
        # Numeric-only query keeps numeric terms as required conditions.
        strong_terms = weak_numeric_terms
        weak_numeric_terms = []

    where_clauses: List[str] = []
    params: List[object] = [exact_title_fold, title_prefix_like_fold, exact_title_fold]

    title_hits_expr_parts: List[str] = []
    content_hits_expr_parts: List[str] = []
    weak_hits_expr_parts: List[str] = []

    for term in strong_terms:
        where_clauses.append("(instr(lower(d.title), ?) > 0 OR instr(lower(d.content), ?) > 0)")
        params.extend([term, term])

        title_hits_expr_parts.append("CASE WHEN instr(lower(d.title), ?) > 0 THEN 1 ELSE 0 END")
        params.append(term)

        content_hits_expr_parts.append("CASE WHEN instr(lower(d.content), ?) > 0 THEN 1 ELSE 0 END")
        params.append(term)

    for term in weak_numeric_terms:
        weak_hits_expr_parts.append(
            "CASE WHEN instr(lower(d.title), ?) > 0 OR instr(lower(d.content), ?) > 0 THEN 1 ELSE 0 END"
        )
        params.extend([term, term])

    title_hits_expr = " + ".join(title_hits_expr_parts) if title_hits_expr_parts else "0"
    content_hits_expr = " + ".join(content_hits_expr_parts) if content_hits_expr_parts else "0"
    weak_hits_expr = " + ".join(weak_hits_expr_parts) if weak_hits_expr_parts else "0"
    where_expr = " AND ".join(where_clauses)

    sql = f"""
    SELECT
        d.path,
        d.title,
        d.char_len,
        CASE
            WHEN lower(d.title) = ? THEN 0
            WHEN lower(d.title) LIKE ? THEN 1
            WHEN instr(lower(d.title), ?) > 0 THEN 2
            ELSE 3
        END AS title_rank,
        ({title_hits_expr}) AS title_term_hits,
        ({content_hits_expr}) AS content_term_hits,
        ({weak_hits_expr}) AS weak_numeric_hits,
        0.0 AS score,
        '' AS snippet
    FROM documents d
    WHERE {where_expr}
    ORDER BY title_rank ASC, title_term_hits DESC, content_term_hits DESC, weak_numeric_hits DESC, d.char_len ASC
    LIMIT ?;
    """
    params.append(top_k)
    return conn.execute(sql, params).fetchall()


def search_documents_with_fallback(
    conn: sqlite3.Connection,
    query: str,
    terms: List[str],
    top_k: int,
    exact_title_fold: str,
    title_prefix_like_fold: str,
) -> List[sqlite3.Row]:
    fetch_k = max(top_k * 8, 80)
    rows = search_documents(conn, query, fetch_k, exact_title_fold, title_prefix_like_fold)

    # Backfill with substring-based candidates to recover mixed-token misses.
    fallback_rows = search_documents_fallback(
        conn,
        terms,
        fetch_k,
        exact_title_fold,
        title_prefix_like_fold,
    )

    seen_paths = {row["path"] for row in rows}
    merged = [dict(row) for row in rows]
    for row in fallback_rows:
        if row["path"] in seen_paths:
            continue
        merged.append(dict(row))
        seen_paths.add(row["path"])

    lowered_terms = [normalize_alias_key(t) for t in terms if normalize_text(t)]
    strong_terms = [t for t in lowered_terms if not is_numeric_term(t)]
    if not strong_terms:
        strong_terms = lowered_terms

    def path_title_keyword_score(item: Dict[str, object]) -> tuple[int, int]:
        path_text = str(item.get("path", "")).lower()
        title_text = str(item.get("title", "")).lower()

        path_hits = 0
        title_hits = 0
        for term in strong_terms:
            if term and term in path_text:
                path_hits += 1
            if term and term in title_text:
                title_hits += 1

        # Title hits are strongest, then path hits.
        weighted = title_hits * 10 + path_hits * 6
        return weighted, title_hits + path_hits

    def bm25_value(item: Dict[str, object]) -> float:
        score = item.get("score", 0.0)
        try:
            return float(score)
        except (TypeError, ValueError):
            return 0.0

    def exact_identity_rank(item: Dict[str, object]) -> int:
        title_text = normalize_alias_key(str(item.get("title", "") or ""))
        path_stem = normalize_alias_key(Path(str(item.get("path", "") or "")).stem)
        if title_text == exact_title_fold:
            return 0
        if path_stem == exact_title_fold:
            return 1
        return 2

    merged.sort(
        key=lambda item: (
            exact_identity_rank(item),
            -path_title_keyword_score(item)[0],
            -path_title_keyword_score(item)[1],
            int(item.get("title_rank", 3)),
            bm25_value(item),
            int(item.get("char_len", 10**9)),
        )
    )

    return merged[:top_k]


def search_file_paths(
    db_path: Path,
    query: str,
    top_k: int,
    corpus_dir: Path,
    alias_file: Path | None,
) -> List[str]:
    aliases = load_aliases(alias_file)
    terms = split_query_terms(query)
    expanded_query = build_expanded_query(query, aliases)
    exact_title_fold = normalize_alias_key(query)
    title_prefix_like_fold = f"{exact_title_fold}%"

    conn = open_db(db_path)
    try:
        rows = search_documents_with_fallback(
            conn=conn,
            query=expanded_query,
            terms=terms,
            top_k=top_k,
            exact_title_fold=exact_title_fold,
            title_prefix_like_fold=title_prefix_like_fold,
        )
    finally:
        conn.close()

    return [str((corpus_dir / row["path"]).as_posix()) for row in rows]


def resolve_relative_index_path(file_name: str, corpus_dir: Path) -> str:
    candidate = Path(file_name)
    try:
        if candidate.is_absolute():
            return str(candidate.resolve(strict=False).relative_to(corpus_dir.resolve(strict=False)))
    except ValueError:
        pass

    try:
        return str(candidate.relative_to(corpus_dir))
    except ValueError:
        return candidate.name


def ensure_paragraph_index(conn: sqlite3.Connection) -> bool:
    """Create/backfill paragraph index for databases built before Phase 3."""
    try:
        init_schema(conn)
        paragraph_count = int(conn.execute("SELECT count(*) FROM paragraphs").fetchone()[0])
        if paragraph_count > 0:
            return True

        documents = conn.execute(
            "SELECT id, path, title, content FROM documents ORDER BY id ASC"
        ).fetchall()
        if not documents:
            return False

        inserted = 0
        for doc_id, rel_path, title, content in documents:
            inserted += insert_document_paragraphs(
                conn,
                doc_id=int(doc_id),
                rel_path=str(rel_path),
                title=str(title),
                text=str(content or ""),
            )
        conn.commit()
        return inserted > 0
    except sqlite3.Error:
        return False


def search_paragraphs(
    conn: sqlite3.Connection,
    *,
    rel_path: str,
    query: str,
    top_k: int,
    alias_file: Path | None,
) -> List[sqlite3.Row]:
    if not ensure_paragraph_index(conn):
        return []

    conn.row_factory = sqlite3.Row
    aliases = load_aliases(alias_file)
    terms = split_query_terms(query)
    expanded_query = build_expanded_query(query, aliases)
    fetch_k = max(top_k * 4, 20)
    try:
        rows = conn.execute(
            """
            SELECT
                p.id,
                p.path,
                p.title,
                p.section,
                p.block_index,
                p.content,
                p.char_len,
                bm25(paragraphs_fts, 4.0, 1.0, 1.0, 1.5, 1.0) AS score,
                snippet(paragraphs_fts, 5, '[', ']', ' ... ', 36) AS snippet
            FROM paragraphs_fts
            JOIN paragraphs p ON p.id = paragraphs_fts.paragraph_id
            WHERE p.path = ? AND paragraphs_fts MATCH ?
            ORDER BY score ASC, p.block_index ASC
            LIMIT ?;
            """,
            (rel_path, expanded_query, fetch_k),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []

    fallback_rows = search_paragraphs_fallback(
        conn,
        rel_path=rel_path,
        terms=terms,
        fetch_k=fetch_k,
    )
    seen_ids = {int(row["id"]) for row in rows}
    merged = [dict(row) for row in rows]
    for row in fallback_rows:
        row_id = int(row["id"])
        if row_id in seen_ids:
            continue
        merged.append(dict(row))
        seen_ids.add(row_id)

    lowered_terms = [normalize_alias_key(term) for term in terms if normalize_text(term)]
    strong_terms = [term for term in lowered_terms if not is_numeric_term(term)]
    if not strong_terms:
        strong_terms = lowered_terms
    doc_title_term = normalize_alias_key(Path(rel_path).stem)

    def term_hit_score(item: Dict[str, object]) -> int:
        section_content = " ".join(
            [
                str(item.get("section", "")),
                str(item.get("content", "")),
            ]
        ).lower()
        title = str(item.get("title", "")).lower()
        score = 0
        for term in strong_terms:
            if not term:
                continue
            weight = paragraph_term_weight(term, doc_title_term=doc_title_term)
            if term in section_content:
                score += weight
            elif term in title:
                score += 1
        return score

    def score_value(item: Dict[str, object]) -> float:
        try:
            return float(item.get("score", 0.0))
        except (TypeError, ValueError):
            return 0.0

    scored_items = [(term_hit_score(item), item) for item in merged]
    max_term_score = max((score for score, _ in scored_items), default=0)
    if max_term_score >= 8:
        merged = [item for score, item in scored_items if score >= 8]

    merged.sort(
        key=lambda item: (
            -term_hit_score(item),
            score_value(item),
            int(item.get("block_index", 10**9)),
        )
    )
    return merged[:top_k]


def paragraph_term_weight(term: str, *, doc_title_term: str) -> int:
    if term == doc_title_term:
        return 1
    if is_numeric_term(term):
        return 1
    if term in {"ddt", "moab", "bad", "zomg", "bfb"}:
        return 12
    if term in {"上路", "中路", "下路", "逆戟鲸", "巨齿鲨", "霸王龙"}:
        return 12
    return 8


def search_paragraphs_fallback(
    conn: sqlite3.Connection,
    *,
    rel_path: str,
    terms: List[str],
    fetch_k: int,
) -> List[sqlite3.Row]:
    cleaned_terms = [normalize_alias_key(term) for term in terms if normalize_text(term)]
    if not cleaned_terms:
        return []

    strong_terms = [term for term in cleaned_terms if not is_numeric_term(term)]
    weak_numeric_terms = [term for term in cleaned_terms if is_numeric_term(term)]
    if not strong_terms:
        strong_terms = weak_numeric_terms
        weak_numeric_terms = []
    doc_title_term = normalize_alias_key(Path(rel_path).stem)

    where_term_clauses: List[str] = []
    where_params: List[object] = [rel_path]
    score_expr_parts: List[str] = []
    score_params: List[object] = []
    weak_hit_expr_parts: List[str] = []
    weak_score_params: List[object] = []
    for term in strong_terms:
        where_term_clauses.append(
            "(instr(lower(p.title), ?) > 0 OR instr(lower(p.section), ?) > 0 OR instr(lower(p.content), ?) > 0)"
        )
        where_params.extend([term, term, term])
        weight = paragraph_term_weight(term, doc_title_term=doc_title_term)
        score_expr_parts.append(
            """
            CASE
                WHEN instr(lower(p.section), ?) > 0 OR instr(lower(p.content), ?) > 0 THEN ?
                WHEN instr(lower(p.title), ?) > 0 THEN 1
                ELSE 0
            END
            """
        )
        score_params.extend([term, term, weight, term])

    for term in weak_numeric_terms:
        weak_hit_expr_parts.append("CASE WHEN instr(lower(p.content), ?) > 0 THEN 1 ELSE 0 END")
        weak_score_params.append(term)

    score_expr = " + ".join(score_expr_parts) if score_expr_parts else "0"
    weak_hit_expr = " + ".join(weak_hit_expr_parts) if weak_hit_expr_parts else "0"
    where_expr = "p.path = ?"
    if where_term_clauses:
        where_expr = f"{where_expr} AND ({' OR '.join(where_term_clauses)})"
    sql = f"""
    SELECT
        p.id,
        p.path,
        p.title,
        p.section,
        p.block_index,
        p.content,
        p.char_len,
        0.0 AS score,
        '' AS snippet,
        ({score_expr}) AS term_hits,
        ({weak_hit_expr}) AS weak_hits
    FROM paragraphs p
    WHERE {where_expr}
    ORDER BY term_hits DESC, weak_hits DESC, p.block_index ASC
    LIMIT ?;
    """
    params: List[object] = []
    params.extend(score_params)
    params.extend(weak_score_params)
    params.extend(where_params)
    params.append(fetch_k)
    return conn.execute(sql, params).fetchall()


def extract_paragraphs_for_file(
    db_path: Path,
    file_name: str,
    query: str,
    corpus_dir: Path,
    alias_file: Path | None,
    max_chars: int,
    top_k: int = 8,
) -> Dict[str, object]:
    rel_path = resolve_relative_index_path(file_name, corpus_dir)
    conn = open_db(db_path)
    try:
        rows = search_paragraphs(
            conn,
            rel_path=rel_path,
            query=query,
            top_k=top_k,
            alias_file=alias_file,
        )
    finally:
        conn.close()

    selected = list(rows[:top_k])
    parts: List[str] = []
    current_chars = 0
    for row in selected:
        content = normalize_text(str(row["content"]))
        if not content:
            continue
        sep_len = 2 if parts else 0
        remaining = max_chars - current_chars - sep_len
        if remaining <= 0:
            break
        if len(content) > remaining:
            if remaining < 200:
                break
            content = content[:remaining].rstrip()
        parts.append(content)
        current_chars += sep_len + len(content)

    text = "\n\n".join(parts)
    return {
        "file": str((corpus_dir / rel_path).as_posix()),
        "path": rel_path,
        "query": query,
        "paragraphs": [
            {
                "block_index": int(row["block_index"]),
                "section": str(row["section"] or ""),
                "content": str(row["content"] or ""),
                "score": float(row["score"] or 0.0),
            }
            for row in selected
        ],
        "text": text,
        "chars": len(text),
        "max_chars": max_chars,
    }


def run_search(db_path: Path, query: str, top_k: int, corpus_dir: Path, alias_file: Path | None) -> None:
    aliases = load_aliases(alias_file)
    terms = split_query_terms(query)
    expanded_query = build_expanded_query(query, aliases)
    exact_title_fold = normalize_alias_key(query)
    title_prefix_like_fold = f"{exact_title_fold}%"

    conn = open_db(db_path)
    try:
        rows = search_documents_with_fallback(
            conn=conn,
            query=expanded_query,
            terms=terms,
            top_k=top_k,
            exact_title_fold=exact_title_fold,
            title_prefix_like_fold=title_prefix_like_fold,
        )
    finally:
        conn.close()

    if not rows:
        print(f"No results. query={query} expanded={expanded_query}")
        return

    print(f"query={query}")
    print(f"expanded_query={expanded_query}")

    for idx, row in enumerate(rows, start=1):
        original_path = corpus_dir / row["path"]
        print(f"[{idx}] score={row['score']:.4f}")
        print(f"    original_path: {original_path}")
        print(f"    title: {row['title']}")
        print(f"    length: {row['char_len']}")
        print(f"    snippet: {row['snippet']}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="File-level full-content search. Return original matched HTML file paths."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="Build or rebuild file-level FTS index")
    p_build.add_argument("--corpus", default="wiki_data_cleaned/btd6", help="First-pass cleaned corpus root")
    p_build.add_argument(
        "--second-clean-output",
        default=str(DEFAULT_INDEX_CORPUS),
        help="Second-pass cleaned corpus output root",
    )
    p_build.add_argument("--db", default="search_index.db", help="SQLite index path")

    p_search = sub.add_parser("search", help="Search and return original file paths")
    p_search.add_argument("--db", default="search_index.db", help="SQLite index path")
    p_search.add_argument("--corpus", default=str(DEFAULT_INDEX_CORPUS), help="Indexed corpus root directory")
    p_search.add_argument("--query", required=True, help="FTS query string")
    p_search.add_argument("--top-k", type=int, default=10, help="Result count")
    p_search.add_argument(
        "--alias-file",
        default="aliases.json",
        help="Optional alias JSON file. Format: {\"alias\": [\"term1\", \"term2\"]}",
    )

    return parser.parse_args()


def main() -> None:
    args = parse_args()

    if args.command == "build":
        build_index(
            corpus_dir=Path(args.corpus),
            db_path=Path(args.db),
            second_clean_output=Path(args.second_clean_output),
        )
    elif args.command == "search":
        run_search(
            db_path=Path(args.db),
            corpus_dir=Path(args.corpus),
            query=args.query,
            top_k=args.top_k,
            alias_file=Path(args.alias_file) if args.alias_file else None,
        )


if __name__ == "__main__":
    main()
