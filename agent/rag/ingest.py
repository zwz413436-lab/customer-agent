# agent/rag/ingest.py
# 入库: chunk → embed → Milvus (向量) + PostgreSQL (metadata) 双写
# CLI: python -m agent.rag.ingest --faq-dir <dir> --db <path> --limit 1000
#
# v0.6 改造:
#   - 写 chunk 时, metadata dict 注入 is_active / quality_flag / problem_category_code
#   - 这三个字段在 Milvus 走 metadata JSON 路径过滤
#     (e.g. metadata["is_active"] == true)
#   - 实际能否用 JSON 路径过滤取决于 Milvus metadata 字段类型:
#     当前是 VARCHAR(2048) + enable_dynamic_field=False, 走 JSON 路径可能不工作
#     阶段 1 灌完一批后实际跑一次 filter 验证; 不行就把 is_active / quality_flag 拆到顶层

import argparse
import datetime
import json
import sys
from pathlib import Path
from typing import List, Dict, Any, Optional
from .manual_publication_policy import is_excluded_pdf

from .chunker import (
    EMAIL_MARKDOWN_CHUNKING_VERSION,
    chunk_faq_file,
    chunk_emails_from_db,
    chunk_email_markdown_file,
    chunk_xlsx_file,
    chunk_xlsx_qa_matrix,
    chunk_xlsx_product_table,
    chunk_xlsx_product_table_parent_child,
    chunk_pdf_file,
)
from .embeddings import get_embedder
from .vector_store import get_store
from .pg_store import get_pg_store
from .product_issues import is_product_issue_sheet


# v0.6: 写入 Milvus metadata JSON 的默认字段
DEFAULT_METADATA_FIELDS = {
    'is_active': True,           # 阶段 1 默认全 true
    'quality_flag': 'ok',         # 'ok' / 'suspect' / 'bad'
}


def _now() -> str:
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _enrich_metadata(meta: Dict[str, Any], defaults: Dict[str, Any]) -> Dict[str, Any]:
    """merge defaults into metadata (defaults only set if key 不存在)"""
    out = dict(meta)
    for k, v in defaults.items():
        out.setdefault(k, v)
    return out


def _meta_to_json(meta: Any) -> str:
    """metadata dict → JSON 字符串 (Milvus VARCHAR 字段要求)"""
    if isinstance(meta, str):
        return meta
    return json.dumps(meta, ensure_ascii=False)


def _embed_and_write(chunks: List[Dict[str, Any]], batch_size: int = 50,
                    skip_existing: bool = True, *, embedder=None, store=None, pg=None, on_insert=None) -> int:
    """chunks → embed → Milvus + PostgreSQL 双写. 返回条数

    v0.6: 写 Milvus 时, metadata dict 注入 is_active / quality_flag 默认值;
          透传 chunk 自带的 problem_category_code (chunker 阶段已填).
    v0.9 阶段 4.5: 用 embed_grouped (按长度分组, 短文本用小 max_length) — CPU 上快 4-5x
    v0.9 阶段 4.5: skip_existing=True 时跳过已存在的 (doc_id, chunk_idx), 实现幂等 ingest
    """
    if not chunks:
        return 0
    for chunk in chunks:
        if chunk.get('metadata', {}).get('doc_type') == 'manual':
            enriched = _enrich_metadata(chunk['metadata'], DEFAULT_METADATA_FIELDS)
            for value, maximum, name in [(chunk['text'], 8192, 'text'), (chunk['doc_id'], 128, 'doc_id'),
                                          (_meta_to_json(enriched), 2048, 'metadata')]:
                if len(value.encode('utf-8')) > maximum:
                    raise ValueError(f'manual {name} exceeds Milvus byte limit')
    embedder = embedder or get_embedder()
    store = store or get_store()
    pg = pg or get_pg_store()

    # v0.9 阶段 4.5: 幂等 — 跳过已存在的 (doc_id, chunk_idx)
    if skip_existing:
        keys = [(c['doc_id'][:128], int(c['chunk_idx'])) for c in chunks]
        existing = pg.find_existing_ids(keys)
        if existing:
            before = len(chunks)
            chunks = [c for c in chunks
                      if (c['doc_id'][:128], int(c['chunk_idx'])) not in existing]
            skipped = before - len(chunks)
            if skipped:
                print(f'[ingest] skip {skipped} existing chunks (idempotent)', file=sys.stderr, flush=True)
            if not chunks:
                return 0

    total = 0
    for i in range(0, len(chunks), batch_size):
        batch = chunks[i:i + batch_size]
        texts = [c['text'] for c in batch]
        # v0.9: 分组 embed (短/长分开, 避免 padding 浪费)
        try:
            vecs = embedder.embed_grouped(texts, batch_size=32)
        except Exception:
            vecs = embedder.embed(texts, batch_size=12)
        if len(vecs) != len(batch):
            raise ValueError('embedding count mismatch')
        # 先写 Milvus 拿 auto_id
        # v0.6.1: is_active / quality_flag / problem_category_code 拆到顶层 (Milvus VARCHAR 不支持 JSON 路径过滤)
        milvus_rows = []
        for c, v in zip(batch, vecs):
            meta = _enrich_metadata(c.get('metadata', {}), DEFAULT_METADATA_FIELDS)
            milvus_rows.append({
                'vector': v,
                'text': c['text'] if c.get('metadata', {}).get('doc_type') == 'manual' else c['text'][:8000],
                'source': c['source'],
                'doc_id': c['doc_id'][:128],
                'chunk_idx': c['chunk_idx'],
                'metadata': _meta_to_json(meta),  # JSON 字符串, 保留用于调试
                'created_at': _now(),
                'is_active': meta.get('is_active', True),               # 顶层字段
                'quality_flag': meta.get('quality_flag', 'ok'),          # 顶层字段
                'problem_category_code': meta.get('problem_category_code') or '',  # 顶层字段
            })
        # Milvus insert 后 auto_id 在返回里
        res = store.client.insert(collection_name=store.name, data=milvus_rows)
        milvus_ids = res['ids'] if isinstance(res, dict) and 'ids' in res else res
        if len(milvus_ids) != len(batch):
            raise ValueError('Milvus insert receipt count mismatch')
        if on_insert:
            on_insert(list(milvus_ids))
        # 写 PostgreSQL (pg.upsert 自己转 dict→JSON)
        # v0.6: is_active / quality_flag / problem_category_code 写顶层列 (SQL 友好)
        pg_rows = []
        for c, mid in zip(batch, milvus_ids):
            meta = _enrich_metadata(c.get('metadata', {}), DEFAULT_METADATA_FIELDS)
            pg_rows.append({
                'milvus_id': int(mid),
                'doc_id': c['doc_id'][:128],
                'chunk_idx': c['chunk_idx'],
                'source': c['source'],
                'text': c['text'] if c.get('metadata', {}).get('doc_type') == 'manual' else c['text'][:8000],
                'metadata': meta,
                'created_at': _now(),
                'is_active': meta.get('is_active', True),
                'quality_flag': meta.get('quality_flag', 'ok'),
                'problem_category_code': meta.get('problem_category_code') or None,
            })
        pg.upsert(pg_rows)
        total += len(pg_rows)
        print(f'[ingest] {total}/{len(chunks)} written (milvus+pg)', file=sys.stderr, flush=True)
    return total


def ingest_chunks(chunks: List[Dict[str, Any]], batch_size: int = 50) -> int:
    if not chunks:
        return 0
    return _embed_and_write(chunks, batch_size)


_EMAIL_DIRECTORY_NAMES = frozenset({
    'email', 'emails', 'mail', 'mails', '邮件',
    'conversation_md', 'conversations_md',
})


def is_email_material_path(path: Path) -> bool:
    """Return True when a file lives under a directory reserved for email data.

    ``ingest_faq`` accepts a recursive product-document root.  Without this
    guard, passing the shared RAG root also sends cleaned email Markdown through
    ``chunk_faq_file`` and permanently labels it as ``source=faq``.
    """
    return any(part.casefold() in _EMAIL_DIRECTORY_NAMES for part in path.parts[:-1])


def discover_faq_files(faq_dir: str) -> tuple[List[Path], List[Path]]:
    """Return (accepted product/FAQ files, rejected email-material files)."""
    root = Path(faq_dir)
    files: List[Path] = []
    for ext in ('*.md', '*.markdown', '*.txt'):
        files.extend(root.rglob(ext))
    unique = sorted(set(files))
    rejected = [path for path in unique if is_email_material_path(path)]
    rejected_set = set(rejected)
    return [path for path in unique if path not in rejected_set], rejected


def ingest_faq(faq_dir: str) -> int:
    p = Path(faq_dir)
    if not p.exists():
        print(f'[faq] dir not found: {faq_dir}', file=sys.stderr)
        return 0
    # 产品档案通常按产品类别嵌套多层目录，必须递归扫描。
    files, rejected = discover_faq_files(faq_dir)
    if rejected:
        examples = ', '.join(str(path) for path in rejected[:3])
        print(
            f'[faq] skipped {len(rejected)} files under email directories; '
            f'use --email-dir for those files. Examples: {examples}',
            file=sys.stderr,
        )
    if not files:
        print(f'[faq] no eligible md/txt files in {faq_dir}', file=sys.stderr)
        return 0
    chunks = []
    for f in files:
        chunks.extend(chunk_faq_file(str(f)))
    print(f'[faq] {len(files)} files → {len(chunks)} chunks', file=sys.stderr)
    return ingest_chunks(chunks)


def ingest_xlsx(xlsx_dir: str, default_strategy: str = 'row') -> int:
    """xlsx 入库. 自动按 sheet 结构选 strategy:
       - 文件名含 '产品信息' / '产品资料' / 'Product' → product_table (1 产品 = 1 chunk)
       - 文件名含 '问题汇总' / 'FAQ' / 'template' / '模版' → qa_matrix (客服模板)
       - 其他: 按 sheet 结构 max_column > 3 && max_row > 5 → qa_matrix
                 否则 row
    """
    p = Path(xlsx_dir)
    if not p.exists():
        print(f'[xlsx] dir not found: {xlsx_dir}', file=sys.stderr)
        return 0
    files = list(p.glob('*.xlsx')) + list(p.glob('*.xls'))
    if not files:
        print(f'[xlsx] no xlsx files in {xlsx_dir}', file=sys.stderr)
        return 0
    chunks = []
    import openpyxl
    for f in files:
        try:
            # 不开 read_only=True — openpyxl 的 read_only 模式在某些文件上会把宽表误读成 1×1
            wb = openpyxl.load_workbook(str(f), data_only=True)
            file_chunks = []
            fname = f.name
            try:
                issue_sheets = [ws.title for ws in wb if is_product_issue_sheet(
                    [cell.value for cell in ws[1]])]
                if issue_sheets:
                    # The legacy writer truncates content and cannot retire an older
                    # issue version atomically. Require offline review before shadow import.
                    raise ValueError(
                        'product issue workbook requires reviewed shadow ingestion; '
                        'run python -m agent.rag.product_issues --xlsx <file> --output <preview.json> first'
                    )
                # Each chunker below already iterates all worksheets. Call it once.
                # 产品信息表按“每个产品一行”入库，不使用父子切块。
                # 父子切块会把一个产品拆成几十个属性块，不适合当前产品主表。
                if any(kw in fname for kw in ['产品信息', '产品资料', 'Product', 'product']):
                    sheet_chunks = chunk_xlsx_product_table(str(f))
                elif any(kw in fname for kw in ['模版', '模板', 'template', 'FAQ', '问题汇总', 'Question']):
                    sheet_chunks = chunk_xlsx_qa_matrix(str(f))
                elif any(ws.max_column > 3 and ws.max_row > 5 for ws in wb):
                    sheet_chunks = chunk_xlsx_qa_matrix(str(f))
                else:
                    sheet_chunks = chunk_xlsx_file(str(f), strategy=default_strategy)
                file_chunks.extend(sheet_chunks)
            finally:
                wb.close()
            chunks.extend(file_chunks)
            strategy_used = 'product_table' if any(kw in fname for kw in ['产品信息', '产品资料', 'Product', 'product']) else \
                           'qa_matrix' if any(kw in fname for kw in ['模版', '模板', 'template', 'FAQ', '问题汇总', 'Question']) else \
                           'auto'
            print(f'[xlsx] {f.name} → {len(file_chunks)} chunks ({strategy_used})', file=sys.stderr)
        except Exception as e:
            print(f'[xlsx] {f.name} failed: {e}', file=sys.stderr)
    print(f'[xlsx] total {len(chunks)} chunks from {len(files)} files', file=sys.stderr)
    return ingest_chunks(chunks)


def ingest_pdf(pdf_dir: str, ocr_engine: str = 'rapidocr') -> int:
    """PDF → PyMuPDF4LLM Layout → chunks → Milvus + PostgreSQL.

    OCR, when requested, also handles image pages inside mixed PDFs.
    Parser/OCR errors are reported per file; no raw-text fallback is used.
    """
    if ocr_engine not in ('rapidocr', 'paddle', 'tesseract', 'none'):
        raise ValueError(f'Unsupported PDF OCR engine: {ocr_engine}')
    p = Path(pdf_dir)
    if not p.exists():
        print(f'[pdf] dir not found: {pdf_dir}', file=sys.stderr)
        return 0
    files = sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() == '.pdf')
    if not files:
        print(f'[pdf] no pdf files in {pdf_dir}', file=sys.stderr)
        return 0
    chunks = []
    for f in files:
        try:
            if is_excluded_pdf(f):
                print(f'[pdf] {f.name} excluded from RAG', file=sys.stderr)
                continue
            file_chunks = chunk_pdf_file(
                str(f), ocr=ocr_engine != 'none',
                ocr_engine=ocr_engine if ocr_engine != 'none' else 'tesseract',
            )
            chunks.extend(file_chunks)
            print(f'[pdf] {f.name} → {len(file_chunks)} chunks', file=sys.stderr)
        except Exception as e:
            print(f'[pdf] {f.name} failed: {e}', file=sys.stderr)
    print(f'[pdf] total {len(chunks)} chunks from {len(files)} files', file=sys.stderr)
    return ingest_chunks(chunks)


def _ocr_pdf_paddle(pdf_path: str) -> List[Dict[str, Any]]:
    """Compatibility entry point; OCR text now also passes through Layout."""
    return chunk_pdf_file(pdf_path, ocr=True, ocr_engine='paddle')


def ingest_emails(db_path: str, limit: int = None) -> int:
    chunks = chunk_emails_from_db(db_path, limit=limit)
    print(f'[emails] {len(chunks)} chunks from {db_path}', file=sys.stderr)
    return ingest_chunks(chunks)


def ingest_email_markdown(email_dir: str, limit: int = None) -> int:
    p = Path(email_dir)
    if not p.exists():
        print(f'[emails-md] dir not found: {email_dir}', file=sys.stderr)
        return 0
    files = sorted(list(p.rglob('*.md')) + list(p.rglob('*.markdown')))
    if limit:
        files = files[:limit]
    chunks = []
    for f in files:
        try:
            chunks.extend(chunk_email_markdown_file(str(f)))
        except Exception as exc:
            print(f'[emails-md] {f.name} failed: {exc}', file=sys.stderr)
    # (doc_id, chunk_idx) was the old idempotency key. Role-aware output changes
    # that sequence, so silently skipping collisions would create a mixed old/new
    # document. Require a source replacement or a shadow rebuild instead.
    doc_ids = sorted({str(chunk['doc_id'])[:128] for chunk in chunks})
    existing_strategies = get_pg_store().get_chunking_strategies(doc_ids)
    incompatible = {
        doc_id: sorted(strategies)
        for doc_id, strategies in existing_strategies.items()
        if strategies != {EMAIL_MARKDOWN_CHUNKING_VERSION}
    }
    if incompatible:
        preview = dict(list(incompatible.items())[:5])
        raise RuntimeError(
            'existing email documents use an incompatible chunking strategy; '
            'use a shadow collection or explicitly --replace-source email before re-ingestion. '
            f'Examples: {preview}'
        )
    print(f'[emails-md] {len(files)} files -> {len(chunks)} chunks', file=sys.stderr)
    return ingest_chunks(chunks)


def main():
    ap = argparse.ArgumentParser(description='RAG dual-write into Milvus + PostgreSQL')
    ap.add_argument('--faq-dir', default='', help='FAQ markdown 目录 (./data/faqs)')
    ap.add_argument('--xlsx-dir', default='', help='xlsx 目录 (产品问题汇总 / 客服模板等)')
    ap.add_argument('--pdf-dir', default='', help='PDF 目录 (产品说明书 / 退换货政策等)')
    ap.add_argument('--ocr-engine', choices=['rapidocr', 'paddle', 'tesseract', 'none'], default='rapidocr', help='扫描件 PDF OCR 引擎 (默认 rapidocr；支持 paddle / tesseract / none)')
    ap.add_argument('--db', default='./data/after-service.db', help='SQLite path')
    ap.add_argument('--replace-source', choices=['email'], default='',
                    help='delete existing rows for this source before ingesting')
    ap.add_argument('--email-dir', default='', help='cleaned email Markdown directory; replaces DB email input')
    ap.add_argument('--limit', type=int, default=0, help='邮件最大数 (0=全部)')
    ap.add_argument('--drop', action='store_true', help='先 drop collection 再灌 (Milvus only, PostgreSQL truncate)')
    ap.add_argument('--clear-only', action='store_true',
                    help='只清空 Milvus 和 PostgreSQL RAG 数据，不执行任何重新入库')
    args = ap.parse_args()

    if args.drop:
        from .vector_store import get_store as get_mv
        from .pg_store import get_pg_store as get_pg, get_conn
        store = get_mv()
        print(f'[ingest] dropping Milvus {store.name}', file=sys.stderr)
        store.drop()
        store._ensure_collection()
        # 先初始化 PG schema，再清空数据；get_conn 同时兼容 psycopg3/2。
        get_pg()
        with get_conn() as conn:
            conn.cursor().execute('TRUNCATE rag_chunks')
        print('[ingest] truncated rag_chunks', file=sys.stderr)

        if args.clear_only:
            print('[ingest] CLEAR ONLY DONE: all RAG data removed', file=sys.stderr)
            return

    if args.replace_source:
        from .vector_store import get_store as get_mv
        from .pg_store import get_pg_store as get_pg
        store = get_mv()
        print(f'[ingest] deleting Milvus source={args.replace_source}', file=sys.stderr)
        store.delete_source(args.replace_source)
        deleted = get_pg().delete_source(args.replace_source)
        print(f'[ingest] deleted {deleted} PostgreSQL rows for source={args.replace_source}', file=sys.stderr)

    total = 0
    if args.faq_dir:
        total += ingest_faq(args.faq_dir)
    if args.xlsx_dir:
        total += ingest_xlsx(args.xlsx_dir)
    if args.pdf_dir:
        total += ingest_pdf(args.pdf_dir, ocr_engine=args.ocr_engine)
    if args.email_dir:
        total += ingest_email_markdown(args.email_dir, limit=args.limit or None)
    else:
        total += ingest_emails(args.db, limit=args.limit or None)
    print(f'[ingest] DONE: {total} chunks written (milvus+pg)', file=sys.stderr)


if __name__ == '__main__':
    main()
