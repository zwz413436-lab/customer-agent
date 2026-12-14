"""Manual semantic units, deterministic IDs and explicit embedding budgets."""

import hashlib
import json
import re

CHUNKING_VERSION = 'manual-semantic-v1'
MAX_TOKENS = 384  # leave room for the rerank query; pair length is checked separately


def assign_applicability(sections, manifest):
    """Resolve model columns before making any single/shared-SKU assumption."""
    products = manifest.get('product_skus', [])
    aliases = manifest.get('model_skus', {})
    if any(not isinstance(skus, list) or not skus or not set(skus).issubset(set(products))
           for skus in aliases.values()):
        raise ValueError('model_skus must reference confirmed product_skus')
    def key(value):
        return re.sub(r'[*_`]', '', value).strip().casefold()
    by_key = {key(alias): (alias, skus) for alias, skus in aliases.items()}
    generic_columns = {'field', 'parameter', 'parameters', 'specification', 'specifications', 'item', 'value', 'unit', 'units', 'notes', 'description', 'feature', 'property', 'model', 'size'}
    def distance_axes(headers):
        return len(headers)>1 and all(re.fullmatch(r'\d+(?:\s*[-–]\s*\d+)?\s*(?:feet|foot|ft|meters?|metres?|m)',key(h)) for h in headers[1:])
    common = set(manifest.get('common_sections', []))
    result = []
    for original in sections:
        section = {**original}
        lines = [line for line in section['full_text'].splitlines() if line.strip()]
        # A variant table embedded in prose must not fall through to the
        # single-SKU/common path; annotations may be model-specific too.
        if not all('|' in line for line in lines):
            mixed_variant_table = False
            for i in range(len(lines) - 1):
                if '|' not in lines[i] or not re.search(r'\|\s*:?-{3,}', lines[i + 1]):
                    continue
                headers = [key(cell) for cell in lines[i].strip('| ').split('|')]
                if any(h in by_key or re.match(r'^\d+(?:\.\d+)?\s*(?:w|inch|inches|mm|cm)\b', h) for h in headers[1:]) or (
                        len(headers) > 2 and not distance_axes(headers) and any(h not in generic_columns for h in headers[1:])):
                    mixed_variant_table = True
            if mixed_variant_table:
                result.append({**section,'applicability_kind':'unresolved','applicable_skus':[]})
                continue
        if len(lines) >= 3 and all('|' in line for line in lines) and re.search(r'\|\s*:?-{3,}', lines[1]):
            rows = [[cell.strip() for cell in line.strip().strip('|').split('|')] for line in lines]
            headers = rows[0]
            model_columns = [i for i, name in enumerate(headers[1:], 1)
                             if key(name) in by_key or re.match(r'(?i)^\d+(?:\.\d+)?\s*(?:w|inch|inches|mm|cm)\b', key(name))]
            known = [i for i in model_columns if key(headers[i]) in by_key]
            if not model_columns and len(headers) > 2 and not distance_axes(headers) and any(key(h) not in generic_columns for h in headers[1:]):
                result.append({**section,'applicability_kind':'unresolved','applicable_skus':[]})
                continue
            if model_columns:
                if not known or key(headers[0]) not in generic_columns or not all(len(row) == len(headers) for row in rows):
                    result.append({**section, 'applicability_kind':'unresolved', 'applicable_skus':[]})
                    continue
                additional = [i for i in range(1,len(headers)) if i not in model_columns]
                if any(key(headers[i]) not in generic_columns for i in additional):
                    result.append({**section, 'applicability_kind':'unresolved', 'applicable_skus':[]})
                    continue
                for column in known:
                    alias, skus = by_key[key(headers[column])]
                    indices = [0, column] + additional
                    projected = '\n'.join('| ' + ' | '.join(row[i] for i in indices) + ' |' for row in rows)
                    result.append({**section, 'section_id': section['section_id'] + '_' + hashlib.sha256(alias.encode()).hexdigest()[:8],
                                   'section_title': section['section_title'] + ' — ' + alias, 'product_model':alias,
                                   'full_text':projected, 'applicability_kind':'specific','applicable_skus':skus})
                continue
        explicit = manifest.get('section_applicability', {}).get(section['section_id'])
        if explicit is not None:
            if not isinstance(explicit,list) or not explicit or not set(explicit).issubset(set(products)):
                raise ValueError('invalid section applicability')
            section.update(applicability_kind='specific',applicable_skus=explicit)
        elif key(section['section_title']) in by_key:
            section.update(applicability_kind='specific',applicable_skus=by_key[key(section['section_title'])][1])
        elif len(products)<=1 or section['section_id'] in common or section['section_type'] in common:
            section.update(applicability_kind='common',applicable_skus=[])
        else:
            section.update(applicability_kind='unresolved',applicable_skus=[])
        result.append(section)
    return result


def load_tokenizer():
    from transformers import AutoTokenizer
    from .embeddings import _find_local_snapshot
    from ..app.config import get_settings
    settings = get_settings()
    return AutoTokenizer.from_pretrained(
        _find_local_snapshot(settings.bge_model_name, settings.bge_cache_dir), local_files_only=True)


def fits(text, tokenizer):
    return len(tokenizer.encode(text, add_special_tokens=True)) <= MAX_TOKENS and len(text.encode('utf-8')) <= 8192


def _parts(body, prefix, tokenizer):
    if not fits(prefix, tokenizer):
        raise ValueError('manual context exceeds token budget')
    if fits(prefix + body, tokenizer):
        return [body]
    lines = body.splitlines(keepends=True)
    parts, current = [], ''
    table_header = ''
    for index, line in enumerate(lines):
        if index + 1 < len(lines) and '|' in line and re.search(r'\|\s*:?-{3,}', lines[index + 1]):
            table_header = line + lines[index + 1]
        if fits(prefix + current + line, tokenizer):
            current += line
            continue
        if current.strip():
            parts.append(current.strip())
        current = table_header if '|' in line and table_header and line not in table_header.splitlines(keepends=True) else ''
        if '|' in line and not fits(prefix + current + line, tokenizer):
            raise ValueError('table row exceeds embedding budget; needs_review')
        remaining = line
        while not fits(prefix + current + remaining, tokenizer):
            low, high = 1, len(remaining)
            while low < high:
                middle = (low + high + 1) // 2
                if fits(prefix + current + remaining[:middle], tokenizer):
                    low = middle
                else:
                    high = middle - 1
            if not fits(prefix + current + remaining[:low], tokenizer):
                raise ValueError('cannot fit content into embedding budget')
            boundary = remaining.rfind(' ', 0, low)
            cut = boundary + 1 if boundary > low // 2 else low
            parts.append((current + remaining[:cut]).strip())
            remaining, current = remaining[cut:], ''
        current += remaining
    if current.strip():
        parts.append(current.strip())
    return parts


def chunk_manual_sections(sections: list[dict], manual: dict, tokenizer) -> list[dict]:
    result = []
    for section in sections:
        if section.get('quality_status', 'ok') != 'ok' or section.get('applicability_kind') == 'unresolved':
            continue
        metadata = dict(
            doc_type='manual', manual_id=manual['manual_id'], section_id=section['section_id'],
            product_model=section.get('product_model') or manual.get('product_model'), product_name=manual.get('title', ''),
            section_type=section['section_type'], section_title=section['section_title'],
            page_start=section['page_start'], page_end=section['page_end'],
            language=manual['language'], source_file=manual['file_name'], parse_version=CHUNKING_VERSION,
        )
        if len(json.dumps(metadata, ensure_ascii=False).encode('utf-8')) > 1800:
            raise ValueError('manual metadata exceeds byte budget')
        problem = section.get('problem_title')
        prefix = f"{manual.get('title', '')}\n{section['section_title']}\n"
        if problem:
            prefix += f'Problem: {problem}\n'
        parts = _parts(section['full_text'], prefix, tokenizer)
        for index, part in enumerate(parts, 1):
            chunk_id = hashlib.sha256(f"{manual['doc_id']}:{section['section_id']}:{index}:{part}".encode()).hexdigest()[:32]
            meta = {**metadata, 'chunk_id': chunk_id, 'part_index': index, 'part_count': len(parts)}
            if len(json.dumps(meta, ensure_ascii=False).encode('utf-8')) > 2048:
                raise ValueError('manual metadata exceeds byte budget')
            result.append(dict(doc_id=manual['doc_id'], source='pdf', chunk_idx=len(result),
                               text=prefix + part, metadata=meta))
    return result
