"""Manual ingestion: read-only preview by default; explicit staged publication."""

import argparse
import hashlib
import json
from pathlib import Path
import re
from contextlib import contextmanager

from .manual_chunker import CHUNKING_VERSION, assign_applicability, chunk_manual_sections, load_tokenizer
from .manual_parser import PARSER_VERSION, detect_manual_sections, extract_manual_pages
from .manual_store import ManualStore, canonical_products, manual_identity, normalize_manifest


def _json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding='utf-8')


class ManualSink:
    """Existing vector schema and writer, with document-local recovery."""
    def __init__(self, registry, *, collection_name=None, embedder=None):
        from .vector_store import MilvusStore
        from .pg_store import PgStore
        self.registry = registry
        self.vector = MilvusStore(name=collection_name)
        self.pg = PgStore(connection_factory=registry.connection_factory)
        self.embedder = embedder

    def _filter(self, doc_id):
        if not doc_id.startswith('manual:'):
            raise ValueError('manual sink only operates on manual doc_id namespace')
        return 'doc_id == ' + json.dumps(doc_id)

    def _vectors(self, doc_id, fields):
        # Older servers don't supply the iterator MVCC timestamp: its client
        # clock fallback can silently hide freshly inserted rows. Use complete,
        # explicitly bounded Strong queries for one manual instead.
        args = dict(collection_name=self.vector.name, filter=self._filter(doc_id), consistency_level='Strong')
        count = self.vector.client.query(**args, output_fields=['count(*)'])[0]['count(*)']
        if count > 16384:
            raise ValueError('manual exceeds 16384 chunks; explicit paginated migration required')
        if count:
            rows = self.vector.client.query(**args, output_fields=fields, limit=count)
            if len(rows) != count:
                raise RuntimeError('incomplete Milvus snapshot')
            yield from rows

    def write(self, chunks, receipt_path):
        from .ingest import _embed_and_write
        from .embeddings import get_embedder
        receipts = []
        self.receipt_path = Path(receipt_path)

        def receipt(ids):
            receipts.extend(ids)
            _json(Path(receipt_path), dict(doc_id=chunks[0]['doc_id'], milvus_ids=receipts))

        return _embed_and_write(chunks, skip_existing=False, embedder=self.embedder or get_embedder(),
                                store=self.vector, pg=self.pg, on_insert=receipt)

    def verify(self, doc_id, chunks):
        vectors = list(self._vectors(doc_id, ['id', 'chunk_idx', 'text']))
        with self.registry.connection_factory() as conn:
            pg = conn.execute('SELECT milvus_id,chunk_idx,text FROM rag_chunks WHERE doc_id=%s', (doc_id,)).fetchall()
        expected = {c['chunk_idx']: c['text'] for c in chunks}
        if (len(vectors) != len(chunks) or len(pg) != len(chunks) or
                {int(r['id']) for r in vectors} != {int(r[0]) for r in pg} or
                {r['chunk_idx']: r['text'] for r in vectors} != expected or
                {r[1]: r[2] for r in pg} != expected):
            raise RuntimeError(f'manual dual-store verification failed: expected={len(chunks)}, '
                               f'vectors={len(vectors)}, pg={len(pg)}, '
                               f'ids_match={set(int(r["id"]) for r in vectors) == set(int(r[0]) for r in pg)}, '
                               f'vector_text_match={dict((r["chunk_idx"], r["text"]) for r in vectors) == expected}, '
                               f'pg_text_match={dict((r[1], r[2]) for r in pg) == expected}')

    def set_active(self, doc_id):
        rows = list(self._vectors(doc_id, ['*']))
        if not rows:
            raise RuntimeError('cannot activate an empty manual')
        remaps = []
        for start in range(0, len(rows), 100):
            batch = rows[start:start + 100]
            old_ids = [int(row['id']) for row in batch]
            for row in batch:
                row['is_active'] = True
                meta = json.loads(row['metadata']) if isinstance(row['metadata'], str) else row['metadata']
                row['metadata'] = json.dumps({**meta, 'is_active': True}, ensure_ascii=False)
            result = self.vector.client.upsert(collection_name=self.vector.name, data=batch)
            # Auto-ID collections may allocate new IDs on upsert. Preserve the
            # exact physical relationship rather than assuming ID stability.
            new_ids = list(result['ids'])
            if len(new_ids) != len(old_ids):
                raise RuntimeError('activation receipt count mismatch')
            remaps.extend(zip(old_ids, map(int, new_ids)))
        with self.registry.connection_factory() as conn, conn.transaction():
            for old, new in remaps:
                cursor = conn.execute('''UPDATE rag_chunks SET milvus_id=%s,is_active=TRUE,
                    metadata=jsonb_set(metadata,'{is_active}','true'::jsonb)
                    WHERE doc_id=%s AND milvus_id=%s''', (new, doc_id, old))
                if cursor.rowcount != 1:
                    raise RuntimeError('activation lost PostgreSQL chunk mapping')
        active = list(self._vectors(doc_id, ['id', 'is_active']))
        if len(active) != len(rows) or not all(row['is_active'] for row in active):
            raise RuntimeError('manual activation did not complete')
        if getattr(self, 'receipt_path', None):
            _json(self.receipt_path, dict(doc_id=doc_id, activation_id_remaps=remaps))

    def delete_doc(self, doc_id):
        self.vector.client.delete(collection_name=self.vector.name, filter=self._filter(doc_id))
        with self.registry.connection_factory() as conn, conn.transaction():
            conn.execute('DELETE FROM rag_chunks WHERE doc_id=%s', (doc_id,))
            conn.execute('DELETE FROM manual_sections WHERE doc_id=%s', (doc_id,))


def ingest_manual(pdf_path: str, manifest: dict, *, dry_run: bool = True, output_dir: str,
                  tokenizer=None, registry=None, sink=None, ocr_engine='none', ocr_dpi=300) -> dict:
    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    pages = extract_manual_pages(pdf_path, ocr_engine=ocr_engine, ocr_dpi=ocr_dpi)
    ocr_count = sum(bool(page.get('ocr_used')) for page in pages)
    if ocr_count and not dry_run:
        raise ValueError('OCR results are preview-only until reviewed; use --dry-run')
    if not dry_run:
        registry = registry or ManualStore()
        manifest = normalize_manifest(registry.catalog_path, manifest)
    sections = assign_applicability(detect_manual_sections(pages), manifest)
    _json(output / 'raw_pages.json', pages)
    (output / 'cleaned.md').write_text('\n\n'.join(p.get('cleaned_markdown', '') for p in pages), encoding='utf-8')
    warnings = [dict(page=p['page_number'], status=p['extraction_status'])
                for p in pages if p['extraction_status'] not in ('text', 'blank', 'ocr')]
    warnings.extend(dict(section_id=s['section_id'], status='needs_review') for s in sections
                    if s.get('applicability_kind') == 'unresolved' or s.get('quality_status', 'ok') != 'ok')
    report = dict(status='needs_ocr' if any(w['status'] == 'needs_ocr' for w in warnings) else 'needs_review',
                  warnings=warnings, page_count=len(pages), chunk_count=0, output_dir=str(output),
                  ocr_page_count=ocr_count, review_required=bool(ocr_count or warnings), publishable=False)
    # OCR previews may expose valid candidate sections while clearly retaining
    # unresolved optional material for review. No partial preview can publish.
    partial_ocr_preview = bool(dry_run and ocr_count and sections)
    if (warnings or not sections) and not partial_ocr_preview:
        _json(output / 'quality_report.json', report)
        _json(output / 'sections.json', sections)
        (output / 'chunks.jsonl').write_text('', encoding='utf-8')
        _json(output / 'mapping_preview.json', manifest)
        return report
    content = Path(pdf_path).read_bytes()
    language = manifest.get('language', '')
    if not language:
        raise ValueError('explicit language is required')
    manual_id = manifest.get('manual_id') or manual_identity(content, language.lower())
    # Imported lazily so a preview needs no database or embedding model.
    from .embeddings import EMBEDDING_STRATEGY_VERSION
    fingerprint = hashlib.sha256(json.dumps(dict(
        file_hash=hashlib.sha256(content).hexdigest(), parser=PARSER_VERSION, chunker=CHUNKING_VERSION,
        embedding=EMBEDDING_STRATEGY_VERSION, manifest=manifest,
        ocr=dict(engine=ocr_engine,dpi=ocr_dpi)), sort_keys=True).encode()).hexdigest()[:20]
    manual = dict(manual_id=manual_id, doc_id=f'manual:{manual_id}:{fingerprint}',
                  title=manifest.get('title') or Path(pdf_path).stem, language=language.lower(),
                  file_name=Path(pdf_path).name, product_model=manifest.get('product_model'))
    if not dry_run:
        registry = registry or ManualStore()
        # Validate identities before modifying registry, files or vector stores.
        canonical_products(registry.catalog_path, manifest.get('product_skus'),
                           identifier_kind=manifest.get('product_identity_kind','any'))
    chunks = chunk_manual_sections(sections, manual, tokenizer or load_tokenizer())
    if not chunks:
        raise ValueError('no valid manual knowledge chunks')
    _json(output / 'sections.json', sections)
    (output / 'chunks.jsonl').write_text(''.join(json.dumps(c, ensure_ascii=False) + '\n' for c in chunks), encoding='utf-8')
    _json(output / 'mapping_preview.json', manifest)
    report.update(status='needs_review' if warnings else 'preview', manual_id=manual_id, doc_id=manual['doc_id'],
                  chunk_count=len(chunks), candidate_chunks_only=bool(ocr_count),
                  publishable=not bool(ocr_count or warnings) and bool(manifest.get('product_skus')))
    _json(output / 'quality_report.json', report)
    if dry_run:
        return report
    return _publish_manual(pdf_path, manifest, sections, manual, chunks, output, report, registry, sink)


def _publish_manual(pdf_path, manifest, sections, manual, chunks, output, report, registry, sink,
                    *, reviewed_specific_sections=False):
    """Shared staged writer for native parses and verified preview artifacts."""
    from .manual_publication_policy import is_excluded_pdf
    if is_excluded_pdf(pdf_path) and not reviewed_specific_sections:
        report.update(status='excluded', reason='excluded_from_rag', publishable=False)
        _json(output / 'quality_report.json', report)
        return report
    manual_id = manual['manual_id']
    registry.init_schema()
    with registry.ingestion_lock(manual_id):
        asset = registry.register_manual(pdf_path, manifest)
        if str(asset['manual_id']) != manual_id:
            raise ValueError('manifest manual_id differs from existing registered asset')
        sink = sink or ManualSink(registry)
        if asset['active_doc_id'] == manual['doc_id'] and asset['status'] == 'ready':
            sink.verify(manual['doc_id'], chunks)
            report['status'] = 'unchanged'
            _json(output / 'quality_report.json', report)
            return report
        registry.begin_ingestion(manual_id, manual['doc_id'], str(output), manifest=manifest)
        try:
            sink.delete_doc(manual['doc_id'])  # recovery only for this non-active parse
            registry.save_manual_sections(manual_id, manual['doc_id'], sections)
            staged = [{**c, 'metadata': {**c['metadata'], 'is_active': False}} for c in chunks]
            sink.write(staged, output / 'write_receipt.json')
            sink.verify(manual['doc_id'], staged)
            sink.set_active(manual['doc_id'])
            registry.publish(manual_id, manual['doc_id'])
        except Exception as exc:
            # A committed publication is never removed by an uncertain response.
            if registry.get_manual(manual_id)['active_doc_id'] != manual['doc_id']:
                try:
                    sink.delete_doc(manual['doc_id'])
                except Exception as cleanup:
                    exc.add_note(f'cleanup requires retry for {manual["doc_id"]}: {cleanup}')
                registry.fail_ingestion(manual_id, manual['doc_id'], exc)
            raise
    report['status'] = 'ready'
    _json(output / 'quality_report.json', report)
    return report


def publish_manual_preview(pdf_path, output_dir, review, *, registry=None, sink=None,
                           tokenizer=None, allow_partial=False, allow_reviewed_excluded=False):
    """Publish a frozen preview after explicit, hash-bound quality assessment.

    Direct OCR --commit remains disabled. A batch quality gate or user review
    must bind this source PDF and all preview artifacts before any DB access.
    Unresolved sections can only be omitted with explicit allow_partial=True.
    """
    output = Path(output_dir).resolve()
    def digest(path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    if digest(pdf_path) != review.get('file_sha256'):
        raise ValueError('source PDF changed since review')
    for filename, key in [('sections.json','sections_sha256'),('mapping_preview.json','manifest_sha256'),
                          ('raw_pages.json','raw_pages_sha256')]:
        if digest(output / filename) != review.get(key):
            raise ValueError(f'{filename} changed since review')
    if review.get('method') not in ('text_quality_gate','user_reviewed','automated_ocr_quality_gate'):
        raise ValueError('explicit quality review method required')
    pages = json.loads((output / 'raw_pages.json').read_text(encoding='utf-8'))
    sections = json.loads((output / 'sections.json').read_text(encoding='utf-8'))
    manifest = json.loads((output / 'mapping_preview.json').read_text(encoding='utf-8'))
    ocr_count = sum(bool(page.get('ocr_used')) for page in pages)
    if ocr_count and not review.get('ocr_reviewed'):
        raise ValueError('OCR review required before publishing artifacts')
    bad_pages = {p['page_number'] for p in pages if p['extraction_status'] not in ('text','blank','ocr')}
    rejected_pages = set(review.get('excluded_pages', [])) | bad_pages
    sections = [dict(section) for section in sections]
    for section in sections:
        if any(section['page_start'] <= p <= section['page_end'] for p in rejected_pages):
            section['quality_status'] = 'needs_review'
    if len({s['section_id'] for s in sections}) != len(sections):
        raise ValueError('duplicate section identities')
    excluded = [s['section_id'] for s in sections if s.get('quality_status','ok') != 'ok'
                or s.get('applicability_kind') not in ('common','specific')]
    if excluded and not allow_partial:
        raise ValueError('unresolved or low-quality sections require review')
    eligible = [s for s in sections if s['section_id'] not in excluded]
    if not eligible:
        raise ValueError('no eligible manual sections')
    if allow_reviewed_excluded and (
            review['method'] != 'user_reviewed' or
            any(s['applicability_kind'] != 'specific' or not s.get('applicable_skus') for s in eligible)):
        raise ValueError('Excluded PDFs require reviewed, explicitly SKU-scoped sections')
    registry = registry or ManualStore()
    manifest = normalize_manifest(registry.catalog_path, manifest)
    for section in sections:
        if section.get('applicability_kind')=='specific':
            scoped=canonical_products(registry.catalog_path,section.get('applicable_skus'),
                                      identifier_kind=manifest.get('product_identity_kind','any'))
            section['applicable_skus']=[p['sku'] for p in scoped]
            if not set(section['applicable_skus']).issubset(set(manifest['product_skus'])):
                raise ValueError('Section references products outside this manual')
    eligible = [s for s in sections if s['section_id'] not in excluded]
    content = Path(pdf_path).read_bytes()
    manual_id = manual_identity(content, manifest['language'].lower())
    if manifest.get('manual_id') and str(manifest['manual_id']) != manual_id:
        raise ValueError('manual_id does not match immutable source')
    from .embeddings import EMBEDDING_STRATEGY_VERSION
    fingerprint = hashlib.sha256(json.dumps(dict(
        source=review['file_sha256'], sections=sections, manifest=manifest,
        embedding=EMBEDDING_STRATEGY_VERSION, chunker=CHUNKING_VERSION,
    ), sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]
    manual = dict(manual_id=manual_id,doc_id=f'manual:{manual_id}:{fingerprint}',
                  title=manifest.get('title') or Path(pdf_path).stem,
                  language=manifest['language'].lower(),file_name=Path(pdf_path).name,
                  product_model=manifest.get('product_model'))
    chunks = chunk_manual_sections(eligible, manual, tokenizer or load_tokenizer())
    if not chunks:
        raise ValueError('no eligible manual chunks')
    _json(output / 'publication_review.json', review)
    (output / 'published_chunks.jsonl').write_text(''.join(json.dumps(c,ensure_ascii=False)+'\n' for c in chunks),encoding='utf-8')
    report = dict(status='reviewed',manual_id=manual_id,doc_id=manual['doc_id'],
                  chunk_count=len(chunks),section_count=len(eligible),partial=bool(excluded or rejected_pages),
                  excluded_section_ids=excluded,excluded_pages=sorted(rejected_pages),ocr_page_count=ocr_count,
                  review_method=review['method'],user_reviewed=review['method']=='user_reviewed',
                  output_dir=str(output),publishable=True,
                  review_required=bool(excluded),candidate_chunks_only=False)
    return _publish_manual(pdf_path,manifest,sections,manual,chunks,output,report,registry,sink,
                           reviewed_specific_sections=allow_reviewed_excluded)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Manual preview or explicitly targeted staged ingestion')
    parser.add_argument('--pdf', required=True)
    parser.add_argument('--manifest')
    parser.add_argument('--language')
    parser.add_argument('--output-dir', required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true')
    mode.add_argument('--commit', action='store_true')
    parser.add_argument('--pg-schema')
    parser.add_argument('--collection')
    parser.add_argument('--catalog-db')
    parser.add_argument('--storage-dir')
    parser.add_argument('--ocr-engine', choices=['none','rapidocr'], default='none')
    parser.add_argument('--ocr-dpi', type=int, default=300)
    args = parser.parse_args(argv)
    if args.commit and (not args.pg_schema or not args.collection):
        parser.error('--commit requires explicit --pg-schema and --collection')
    if args.commit and args.ocr_engine != 'none':
        parser.error('OCR results are preview-only; use --dry-run')
    if args.pg_schema and not re.fullmatch(r'[a-z_][a-z0-9_]*', args.pg_schema):
        parser.error('invalid PostgreSQL schema name')
    try:
        manifest = json.loads(Path(args.manifest).read_text(encoding='utf-8')) if args.manifest else {}
        if args.language:
            manifest['language'] = args.language
        if not manifest.get('language'):
            parser.error('provide language in --manifest or --language')
        registry = sink = None
        if args.commit:
            import psycopg
            from psycopg import sql
            from .pg_store import _conn_str
            canonical_products(args.catalog_db or ManualStore().catalog_path, manifest.get('product_skus'),
                               identifier_kind=manifest.get('product_identity_kind','any'))
            with psycopg.connect(_conn_str(), autocommit=True) as conn:
                conn.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sql.Identifier(args.pg_schema)))

            @contextmanager
            def connection():
                with psycopg.connect(_conn_str(), autocommit=True, options=f'-c search_path={args.pg_schema}') as conn:
                    yield conn

            registry = ManualStore(connection_factory=connection, catalog_path=args.catalog_db, storage_dir=args.storage_dir)
            # Delay vector initialization until parsing and mapping validation succeed.
            class TargetSink:
                _sink = None

                def __getattr__(self, name):
                    if self._sink is None:
                        self._sink = ManualSink(registry, collection_name=args.collection)
                    return getattr(self._sink, name)

            sink = TargetSink()
        result = ingest_manual(args.pdf, manifest, dry_run=not args.commit, output_dir=args.output_dir,
                               registry=registry, sink=sink, ocr_engine=args.ocr_engine, ocr_dpi=args.ocr_dpi)
        result['targets'] = dict(pg_schema=args.pg_schema, collection=args.collection)
        print(json.dumps(result, ensure_ascii=False, default=str))
        return 0 if result['status'] in ('preview', 'ready', 'unchanged') else 2
    except Exception as exc:
        print(json.dumps(dict(status='error', error=str(exc)), ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
