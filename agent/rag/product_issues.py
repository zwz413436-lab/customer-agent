"""Schema-based product issue loading and an offline, read-only preview CLI."""

import argparse
import hashlib
import json
import re
from pathlib import Path


STRATEGY = 'product_issue_v1'
REQUIRED_HEADERS = ('记录ID', '适用SKU列表', '问题类型', '问题详情', '处理措施（完整原文）')


def is_product_issue_sheet(headers):
    return set(REQUIRED_HEADERS).issubset({str(v or '').strip() for v in headers})


def load_product_issues(path):
    """One complete row per record. Never infer SKU scope or truncate measures."""
    import openpyxl

    path = Path(path)
    records = []
    seen = set()
    with path.open('rb') as stream:
        workbook = openpyxl.load_workbook(stream, read_only=True, data_only=True)
        try:
            for sheet in workbook:
                rows = sheet.iter_rows(values_only=True)
                headers = [str(v or '').strip() for v in next(rows, ())]
                if not is_product_issue_sheet(headers):
                    continue
                for row_number, values in enumerate(rows, 2):
                    fields = {key: str(value).strip() if value is not None else ''
                              for key, value in zip(headers, values) if key}
                    if not any(fields.values()):
                        continue
                    record_id = fields.get('记录ID', '')
                    if not record_id or record_id in seen:
                        raise ValueError(f'{sheet.title}:{row_number}: missing/duplicate record ID {record_id!r}')
                    seen.add(record_id)
                    raw_skus = fields.get('适用SKU列表', '')
                    skus = list(dict.fromkeys(s.strip() for s in re.split(r'[\r\n,，;；]+', raw_skus) if s.strip()))
                    # Do not promote names, ranges or prefixes to verified identifiers.
                    invalid_skus = [s for s in skus if not re.fullmatch(r'[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*', s)]
                    review_reasons = []
                    if not fields.get('问题详情'):
                        review_reasons.append('missing_issue')
                    if not fields.get('处理措施（完整原文）'):
                        review_reasons.append('missing_measures')
                    if not skus:
                        review_reasons.append('missing_sku')
                    if invalid_skus:
                        review_reasons.append('invalid_sku')
                    if fields.get('待确认事项'):
                        review_reasons.append('source_requires_review')
                    content = json.dumps(fields, ensure_ascii=False, sort_keys=True)
                    version = hashlib.sha256(content.encode('utf-8')).hexdigest()[:16]
                    text = '\n'.join(f'{key}: {value}' for key, value in fields.items()
                                     if value and key != '字段来源追踪')
                    records.append({
                        'text': text,
                        'source': 'xlsx',
                        # A new content version cannot be skipped as an old row.
                        'doc_id': 'issue:' + hashlib.sha256(record_id.encode('utf-8')).hexdigest()[:24] + ':' + version,
                        'chunk_idx': 0,
                        'metadata': {
                            'strategy': STRATEGY,
                            'record_id': record_id,
                            'content_version': version,
                            'row_label': record_id,
                            'sku_list': skus,
                            'issue_type': fields.get('问题类型', ''),
                            'series': fields.get('所属系列', ''),
                            'knowledge_type': 'product_issue_reference',
                            'review_status': 'pending' if review_reasons else 'unreviewed',
                            'review_reasons': review_reasons,
                            'file': str(path),
                            'sheet': sheet.title,
                            'row': row_number,
                            'original_sheet': fields.get('原sheet', ''),
                            'original_row': fields.get('原行号', ''),
                        },
                        # Kept in the offline manifest, outside bounded vector metadata.
                        'source_trace': fields.get('字段来源追踪', ''),
                    })
        finally:
            workbook.close()
    return records


def validate_storage(records):
    """Fail before embedding/writes rather than silently lose source content."""
    errors = []
    for record in records:
        meta = record['metadata']
        if len(record['text'].encode('utf-8')) > 8192:
            errors.append(f"{meta['record_id']}: text exceeds 8192 UTF-8 bytes; needs semantic splitting")
        # Include the defaults added by ingest._enrich_metadata.
        enriched = {'is_active': True, 'quality_flag': 'ok', **meta}
        if len(json.dumps(enriched, ensure_ascii=False).encode('utf-8')) > 2048:
            errors.append(f"{meta['record_id']}: metadata exceeds 2048 UTF-8 bytes")
    return errors


def preview(path):
    records = load_product_issues(path)
    return {
        'strategy': STRATEGY,
        'record_count': len(records),
        'sku_relation_count': sum(len(r['metadata']['sku_list']) for r in records),
        'review_required_count': sum(bool(r['metadata']['review_reasons']) for r in records),
        'max_text_chars': max((len(r['text']) for r in records), default=0),
        'storage_errors': validate_storage(records),
        'records': records,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--xlsx', required=True)
    parser.add_argument('--output', required=True, help='Offline JSON manifest; no database writes')
    args = parser.parse_args()
    if Path(args.output).suffix.lower() != '.json':
        parser.error('--output must be a JSON file')
    manifest = preview(args.xlsx)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in manifest.items() if k != 'records'}, ensure_ascii=False))


if __name__ == '__main__':
    main()
