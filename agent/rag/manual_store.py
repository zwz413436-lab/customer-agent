"""Manual assets in PostgreSQL; exact product identities in the existing catalog."""

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import uuid


_ELIGIBLE_MANUAL_SECTION = """FROM rag_chunks r JOIN manual_sections s
    ON r.doc_id=s.doc_id AND r.metadata->>'section_id'=s.section_id
    WHERE r.doc_id=%s AND r.source='pdf' AND r.is_active=TRUE AND r.metadata->>'doc_type'='manual'
      AND translate(s.full_text, chr(9)||chr(10)||chr(12)||chr(13), '') !~ '[[:cntrl:]]'
      AND s.quality_status='ok' AND (s.applicability_kind='common'
          OR (s.applicability_kind='specific' AND %s=ANY(s.applicable_skus)))"""


def manual_identity(content: bytes, language: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'manual:' + hashlib.sha256(content).hexdigest() + ':' + language))


def canonical_products(catalog_path, identifiers: list[str], *, identifier_kind='any') -> list[dict]:
    if identifier_kind not in ('any','internal_sku'):
        raise ValueError('invalid product identity kind')
    if not identifiers or not isinstance(identifiers, list):
        raise ValueError('product_skus must be a non-empty list')
    with sqlite3.connect(Path(catalog_path).resolve().as_uri() + '?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        result = {}
        for identity in identifiers:
            if not isinstance(identity, str) or not identity.strip():
                raise ValueError('unknown product identity')
            if identifier_kind=='internal_sku':
                rows=db.execute('''SELECT sku,name_en,name_zh,source_version FROM product WHERE active=1
                    AND sku=? COLLATE NOCASE''',(identity,)).fetchall()
            else:
                rows = db.execute('''SELECT sku,name_en,name_zh,source_version FROM product WHERE active=1
                    AND (sku=? COLLATE NOCASE OR seller_sku=? COLLATE NOCASE OR asin=? COLLATE NOCASE)''',
                                  (identity, identity, identity)).fetchall()
            if len(rows) != 1:
                raise ValueError(f'unknown or ambiguous product identity: {identity}')
            result[rows[0]['sku']] = dict(rows[0])
    return list(result.values())


def normalize_manifest(catalog_path, manifest):
    result = {**manifest}
    kind=manifest.get('product_identity_kind','any')
    products = canonical_products(catalog_path, manifest.get('product_skus'),identifier_kind=kind)
    result['product_skus'] = [p['sku'] for p in products]
    for field in ('model_skus', 'section_applicability'):
        result[field] = {key: [p['sku'] for p in canonical_products(catalog_path, values,identifier_kind=kind)]
                         for key, values in manifest.get(field, {}).items()}
        if any(not set(values).issubset(set(result['product_skus'])) for values in result[field].values()):
            raise ValueError(f'{field} references products outside this manual')
    return result


def _mapping_snapshot(products, manifest):
    return [dict(product_sku=p['sku'], product_source_version=p['source_version'],
                 product_model=manifest.get('product_model')) for p in products]


def _rows(cursor):
    names = [c.name for c in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


class ManualStore:
    def __init__(self, *, connection_factory=None, catalog_path=None, storage_dir=None):
        from ..app.config import get_settings
        from .pg_store import get_conn
        settings = get_settings()
        self.connection_factory = connection_factory or get_conn
        self.catalog_path = catalog_path or settings.db_path
        self.storage_dir = Path(storage_dir or Path(settings.db_path).parent / 'knowledge/manuals').resolve()

    def init_schema(self):
        migration = Path(__file__).resolve().parents[2] / 'migrations/0006_manual_registry.sql'
        with self.connection_factory() as conn, conn.transaction():
            conn.execute(migration.read_text(encoding='utf-8'))

    def get_manual(self, manual_id):
        with self.connection_factory() as conn:
            rows = _rows(conn.execute('SELECT * FROM manuals WHERE manual_id=%s', (manual_id,)))
        return rows[0] if rows else None

    def register_manual(self, pdf_path: str, manifest: dict) -> dict:
        products = canonical_products(self.catalog_path, manifest.get('product_skus'),
                                      identifier_kind=manifest.get('product_identity_kind','any'))
        language = manifest.get('language', '').lower()
        if not re.fullmatch(r'[a-z]{2,3}(?:-[a-z0-9]{2,8})*', language):
            raise ValueError('language must be a valid explicit language code')
        path = Path(pdf_path)
        content = path.read_bytes()
        if not content.startswith(b'%PDF'):
            raise ValueError('invalid PDF asset')
        digest = hashlib.sha256(content).hexdigest()
        mid = str(uuid.UUID(manifest['manual_id'])) if manifest.get('manual_id') else manual_identity(content, language)
        target = self.storage_dir / digest / 'original.pdf'
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                raise ValueError('immutable manual file hash mismatch')
        else:
            temporary = target.with_name(uuid.uuid4().hex + '.tmp')
            try:
                temporary.write_bytes(content)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        with self.connection_factory() as conn, conn.transaction():
            existing = _rows(conn.execute('SELECT * FROM manuals WHERE file_sha256=%s AND language=%s', (digest, language)))
            if existing:
                mid = str(existing[0]['manual_id'])
                if manifest.get('manual_id') and mid != str(uuid.UUID(manifest['manual_id'])):
                    raise ValueError('manual_id conflicts with immutable asset')
            else:
                conn.execute('''INSERT INTO manuals(manual_id,title,language,version,file_name,file_path,file_sha256,byte_size,replaces_manual_id)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                             (mid, manifest.get('title') or products[0]['name_en'], language,
                              manifest.get('version', ''), path.name, str(target), digest, len(content), manifest.get('replaces_manual_id')))
            # Draft registration is not a published product binding. In
            # particular, never add a product to an already-ready old parse.
            if not existing or existing[0]['status'] == 'draft':
                if existing and existing[0]['ingestion_status'] == 'indexing':
                    raise ValueError('manual ingestion already running')
                conn.execute('UPDATE manuals SET pending_mappings=%s::jsonb WHERE manual_id=%s',
                             (json.dumps(_mapping_snapshot(products, manifest)), mid))
        return self.get_manual(mid)

    @contextmanager
    def ingestion_lock(self, manual_id):
        key = int(hashlib.sha256(str(manual_id).encode()).hexdigest()[:15], 16)
        with self.connection_factory() as conn:
            if not conn.execute('SELECT pg_try_advisory_lock(%s)', (key,)).fetchone()[0]:
                raise ValueError('manual ingestion already running')
            try:
                yield
            finally:
                conn.execute('SELECT pg_advisory_unlock(%s)', (key,))

    def begin_ingestion(self, manual_id, doc_id, artifact_path=None, manifest=None):
        snapshot = None if manifest is None else _mapping_snapshot(
            canonical_products(self.catalog_path, manifest.get('product_skus'),
                               identifier_kind=manifest.get('product_identity_kind','any')), manifest)
        with self.connection_factory() as conn, conn.transaction():
            row = _rows(conn.execute('SELECT * FROM manuals WHERE manual_id=%s FOR UPDATE', (manual_id,)))[0]
            if row['status'] == 'retired':
                raise ValueError('retired asset cannot be reindexed')
            if row['pending_doc_id'] and row['pending_doc_id'] != doc_id:
                raise ValueError('different pending parse requires recovery before starting another version')
            if snapshot is None:
                snapshot = row['pending_mappings'] or _rows(conn.execute(
                    'SELECT product_sku,product_source_version,product_model FROM manual_product_mapping WHERE manual_id=%s', (manual_id,)))
            conn.execute('''UPDATE manuals SET pending_doc_id=%s,ingestion_status='indexing',
                last_ingestion_error=NULL,artifact_path=%s,pending_mappings=%s::jsonb,updated_at=now() WHERE manual_id=%s''',
                         (doc_id, artifact_path, json.dumps(snapshot), manual_id))

    def fail_ingestion(self, manual_id, doc_id, error):
        with self.connection_factory() as conn:
            conn.execute('''UPDATE manuals SET ingestion_status='failed',last_ingestion_error=%s,
                updated_at=now() WHERE manual_id=%s AND pending_doc_id=%s''', (str(error), manual_id, doc_id))

    def save_manual_sections(self, manual_id, doc_id, sections):
        with self.connection_factory() as conn, conn.transaction():
            conn.execute('DELETE FROM manual_sections WHERE doc_id=%s AND manual_id=%s', (doc_id, manual_id))
            for section in sections:
                conn.execute('''INSERT INTO manual_sections(manual_id,doc_id,section_id,section_type,section_title,
                    problem_title,full_text,page_start,page_end,source_spans,quality_status,applicability_kind,applicable_skus)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s)''',
                             (manual_id, doc_id, section['section_id'], section['section_type'], section['section_title'],
                              section.get('problem_title'), section['full_text'], section['page_start'], section['page_end'],
                              json.dumps(section.get('source_spans', [])), section.get('quality_status', 'ok'),
                              section.get('applicability_kind', 'unresolved'), section.get('applicable_skus', [])))

    def publish(self, manual_id, doc_id):
        with self.connection_factory() as conn, conn.transaction():
            rows = _rows(conn.execute('SELECT * FROM manuals WHERE manual_id=%s FOR UPDATE', (manual_id,)))
            if not rows or rows[0]['pending_doc_id'] != doc_id:
                raise ValueError('publish does not own pending parse')
            if not rows[0]['pending_mappings']:
                raise ValueError('cannot publish without confirmed product mapping')
            conn.execute('DELETE FROM manual_product_mapping WHERE manual_id=%s', (manual_id,))
            for product in rows[0]['pending_mappings']:
                conn.execute('''INSERT INTO manual_product_mapping(manual_id,product_sku,product_model,product_source_version)
                    VALUES(%s,%s,%s,%s)''', (manual_id, product['product_sku'], product.get('product_model'), product['product_source_version']))
            conn.execute('''UPDATE manuals SET active_doc_id=%s,status='ready',pending_doc_id=NULL,
                pending_mappings='[]'::jsonb,ingestion_status='succeeded',last_ingestion_error=NULL,updated_at=now() WHERE manual_id=%s''', (doc_id, manual_id))
            if rows[0]['replaces_manual_id']:
                conn.execute("UPDATE manuals SET status='retired',updated_at=now() WHERE manual_id=%s", (rows[0]['replaces_manual_id'],))

    def resolve_manual(self, product_sku, language, *, manual_id=None, identifier_kind='any', include_all=False):
        product = canonical_products(self.catalog_path, [product_sku],identifier_kind=identifier_kind)[0]
        if manual_id is not None:
            manual_id=str(uuid.UUID(str(manual_id)))
        selection=' AND m.manual_id=%s' if manual_id else ''
        parameters=[product['sku'],language.lower()]+([manual_id] if manual_id else [])
        with self.connection_factory() as conn:
            rows = _rows(conn.execute('''SELECT m.* FROM manuals m JOIN manual_product_mapping p USING(manual_id)
                WHERE p.product_sku=%s AND p.mapping_status='confirmed' AND m.language=%s AND m.status='ready'
                AND m.active_doc_id IS NOT NULL'''+selection, parameters))
        if not rows:
            return dict(status='not_found', product_sku=product['sku'])
        if len(rows) > 1 and not include_all:
            return dict(status='ambiguous', product_sku=product['sku'], manual_ids=[str(r['manual_id']) for r in rows])
        for row in rows:
            path = Path(row['file_path'])
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != row['file_sha256']:
                return dict(status='asset_unavailable', product_sku=product['sku'])
        if include_all:
            return dict(status='found', product_sku=product['sku'], manuals=rows)
        return dict(status='found', product_sku=product['sku'], manual=rows[0])

    def load_manual_section(self, doc_id, section_id):
        with self.connection_factory() as conn:
            rows = _rows(conn.execute('SELECT * FROM manual_sections WHERE doc_id=%s AND section_id=%s', (doc_id, section_id)))
        return rows[0] if rows else None

    def eligible_ids(self, doc_id, sku):
        with self.connection_factory() as conn:
            rows = conn.execute('SELECT r.milvus_id '+_ELIGIBLE_MANUAL_SECTION, (doc_id, sku)).fetchall()
        return [int(row[0]) for row in rows]

    def eligible_sections(self, doc_id, sku):
        with self.connection_factory() as conn:
            return _rows(conn.execute('SELECT DISTINCT s.section_title,s.full_text,s.page_start,s.page_end,s.source_spans '
                                      +_ELIGIBLE_MANUAL_SECTION, (doc_id, sku)))


def resolve_manual(product_sku, language):
    return ManualStore().resolve_manual(product_sku, language)
