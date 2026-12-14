"""Text-layer-first manual extraction, conservative cleaning and sections."""

from pathlib import Path
import re
import html

PARSER_VERSION = 'manual-layout-v3-ocr-preview'


def has_corrupt_text(text):
    return bool(re.search(r'[\x00-\x08\x0b\x0e-\x1f]', text))


SECTION_TITLES = {
    'specifications': 'specifications', 'technical specifications': 'specifications',
    'specification': 'specifications', 'parameter': 'parameters', 'parameters': 'parameters',
    'installation': 'installation', 'installation instructions': 'installation',
    'installation guide': 'installation', 'how to install': 'installation',
    'trouble shooting': 'troubleshooting', 'troubleshooting': 'troubleshooting',
    'warranty': 'warranty', 'warranty and support': 'warranty', 'warranty support': 'warranty',
    'lifetime warranty': 'warranty', 'safety guidelines': 'safety', 'applicable products': 'applicability',
    'route planning': 'installation', 'determine the load': 'installation',
    'determine wire gauge': 'parameters', 'connect light fixtures to main wire': 'installation',
    'connect to power': 'installation', 'power on and check light fixtures': 'installation',
}


def plain(value: str) -> str:
    return html.unescape(re.sub(r'[*_`#~]', '', re.sub(r'<[^>]*>', '', value))).strip()


def section_type(title: str) -> str:
    key = re.sub(r'[^a-z0-9]+', ' ', plain(title).lower().replace('&', ' and ')).strip()
    return SECTION_TITLES.get(key, 'other')


def clean_markdown(text: str) -> str:
    # Layout can join adjacent labelled lines into a paragraph.
    text = re.sub(r'(?i)(?<=\S)[ \t]+(?=(?:problem|symptom|issue|solution|remedy)\s*:)', '\n', text)
    lines = text.replace('\r\n', '\n').replace('\r', '\n').replace('\xa0', ' ').splitlines()
    output = []
    fence = False
    structural = re.compile(r'^(?:#{1,6}\s|\||[-*+]\s|\d+[.)]\s|step\s*\d|problem\s*:|solution\s*:|```|~~~)', re.I)
    for raw in lines:
        if re.match(r'^\s*(```|~~~)', raw):
            fence = not fence
            output.append(raw)
            continue
        if fence:
            output.append(raw)
            continue
        line = re.sub(r'[\t \u2000-\u200a]+', ' ', raw).strip()
        if not line:
            if output and output[-1] != '':
                output.append('')
            continue
        normalized = plain(line)
        is_heading = section_type(line) != 'other' or bool(re.match(r'^#{1,6}\s', line))
        previous = output[-1] if output else ''
        if (previous and not structural.match(plain(previous)) and not structural.match(normalized)
                and not is_heading and section_type(previous) == 'other'
                and not previous.startswith('#') and ':' not in previous and ':' not in line
                and not re.search(r'[.!?:;|]$', previous)
                and not previous.startswith('**') and not line.startswith('**')):
            output[-1] += ' ' + line
        else:
            output.append(line)
    return '\n'.join(output).strip()


def extract_manual_pages(pdf_path: str, *, ocr_engine='none', ocr_dpi=300) -> list[dict]:
    import pymupdf
    from .pdf_parser import extract_layout_pages

    if ocr_engine not in ('none', 'rapidocr'):
        raise ValueError('manual OCR engine must be none or rapidocr')
    if not isinstance(ocr_dpi, int) or not 72 <= ocr_dpi <= 400:
        raise ValueError('OCR DPI must be between 72 and 400')

    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(pdf_path)
    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            raise ValueError('encrypted_pdf')
        originals = []
        for page in doc:
            raw = page.get_text()
            blocks = [b for b in page.get_text('dict',flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)['blocks'] if b['type'] == 0]
            # get_image_rects() hashes/decodes entire source images. An otherwise
            # valid text PDF may embed a >350MP image; geometry needs no pixels.
            image_area = sum((pymupdf.Rect(image['bbox']) & page.rect).get_area()
                             for image in page.get_image_info(hashes=False))
            ratio = image_area / max(1, page.rect.get_area())
            body_chars = sum(len(span['text'].strip()) for b in blocks for line in b['lines']
                             for span in line['spans'] if line['bbox'][1] > page.rect.height * .08
                             and line['bbox'][3] < page.rect.height * .92)
            bad = sum(c == '\ufffd' or (ord(c) < 32 and c not in '\n\t\r') for c in raw)
            status = 'text'
            if not raw.strip():
                status = 'needs_ocr' if ratio > .15 else ('needs_review' if page.get_drawings() else 'blank')
            elif ratio > .1 and body_chars < 80:
                status = 'needs_ocr'
            elif has_corrupt_text(raw) or bad / max(1, len(raw)) > .02 or (ratio > .6 and len(raw.strip()) < 250):
                status = 'needs_review'
            originals.append(dict(page_number=page.number + 1, raw_text=raw, raw_blocks=blocks,
                                  raw_body_characters=body_chars, image_area_ratio=ratio,
                                  page_rect=list(page.rect),
                                  ocr_used=False, ocr_lines=[],
                                  extraction_status=status, warnings=[] if status in ('text', 'blank') else [status]))
        if ocr_engine == 'rapidocr':
            from .manual_ocr import recover_page
            for page, original in zip(doc, originals, strict=True):
                if original['extraction_status'] not in ('needs_ocr', 'needs_review'):
                    continue
                try:
                    corrupted_layer = has_corrupt_text(original['raw_text'])
                    recovered = recover_page(page, dpi=ocr_dpi, whole_page=True) if corrupted_layer else recover_page(page, dpi=ocr_dpi)
                    original['ocr_replaced_native_layer'] = corrupted_layer
                    original.update(recovered, ocr_used=True)
                    original['ocr_heading_boxes'] = [list(d['rect']) for d in page.get_drawings()
                        if d.get('fill') and len(d['fill'])==3 and max(d['fill'])-min(d['fill'])>.15
                        and d['rect'].width>page.rect.width*.08 and d['rect'].height<page.rect.height*.12]
                    if recovered['ocr_lines'] and len(recovered['ocr_text'].strip()) >= 20:
                        original.update(extraction_status='ocr', warnings=['ocr_requires_review'])
                    else:
                        original.update(extraction_status='needs_ocr', warnings=['ocr_no_valid_text'])
                except Exception as exc:
                    original.update(extraction_status='needs_ocr', ocr_error=str(exc), warnings=['ocr_failed'])
        parsed = extract_layout_pages(doc)
    for original, page in zip(originals, parsed, strict=True):
        original['layout_markdown'] = page['text']
        original['markdown'] = page['text']
        if original.get('ocr_used') and original.get('ocr_lines'):
            from .manual_ocr_layout import reconstruct_ocr_page
            native = [] if original.get('ocr_replaced_native_layer') else [
                dict(text=''.join(s['text'] for s in line['spans']),bbox=line['bbox'],confidence=None,origin='native')
                for block in original['raw_blocks'] for line in block['lines']]
            original['markdown'],original['ocr_structure'] = reconstruct_ocr_page(
                original['ocr_lines']+native,original['page_rect'],original.get('ocr_heading_boxes',[]))
        original['page_boxes'] = page.get('page_boxes', [])
        original['cleaned_markdown'] = clean_markdown(original['markdown'])
        if original['image_area_ratio'] > .05 and not original['cleaned_markdown'].strip():
            original['extraction_status'] = 'needs_ocr'
            original['warnings'] = ['needs_ocr']
    return originals


def detect_manual_sections(pages: list[dict]) -> list[dict]:
    sections = []
    current = None
    business_parent = None

    def start(title, kind, page, level=1):
        return dict(section_title=title, section_type=kind, problem_title=None,
                    page_start=page, page_end=page, full_text='', source_spans=[],
                    quality_status='ok', applicability_kind='common', applicable_skus=[], heading_level=level)

    def flush():
        nonlocal current
        if current and current['full_text'].strip():
            current['full_text'] = current['full_text'].strip()
            if has_corrupt_text(current['full_text']):
                current['quality_status'] = 'needs_review'
            current['section_id'] = f"{current['section_type']}_{len(sections) + 1:03d}"
            sections.append(current)
        current = None

    for page in pages:
        number = page['page_number']
        lines = page.get('cleaned_markdown', page.get('markdown', '')).splitlines()
        index = 0
        while index < len(lines):
            line = lines[index]
            normalized = plain(line)
            kind = section_type(normalized)
            heading = re.match(r'^#{1,6}\s+', line)
            level = len(heading[0].strip()) if heading else 1
            is_subheading = bool(heading and kind == 'other' and business_parent and level > business_parent[1])
            if is_subheading and business_parent[0] == 'installation' and current:
                current['full_text'] += line + '\n'
                current['page_end'] = number
                current['source_spans'].append(dict(page_number=number,line_start=index+1,line_end=index+1))
                index += 1
                continue
            if kind != 'other':
                business_parent = (kind, level)
            elif heading and not is_subheading:
                business_parent = None
            if is_subheading:
                kind = business_parent[0]
            if kind != 'other' or heading:
                flush()
                current = start(normalized, kind, number, level)
                if is_subheading and kind == 'troubleshooting':
                    current['problem_title'] = normalized
                index += 1
                continue
            # Explicit troubleshooting table: preserve a complete row/solution.
            if ('|' in line and index + 1 < len(lines) and
                    re.search(r'\|\s*:?-{3,}', lines[index + 1]) and
                    re.search(r'problem|symptom|issue', line, re.I) and
                    re.search(r'solution|troubleshoot|cause|remed', line, re.I)):
                flush()
                header, separator = line, lines[index + 1]
                index += 2
                while index < len(lines) and '|' in lines[index]:
                    row = lines[index]
                    current = start('Troubleshooting', 'troubleshooting', number)
                    current['problem_title'] = row.strip('| ').split('|')[0].strip()
                    current['full_text'] = '\n'.join((header, separator, row))
                    current['source_spans'] = [dict(page_number=number, line_start=index + 1, line_end=index + 1)]
                    if len([c for c in row.strip('|').split('|') if c.strip()]) < 2:
                        current['quality_status'] = 'needs_review'
                    flush()
                    index += 1
                continue
            problem = re.match(r'^(?:problem|symptom|issue)\s*:\s*(.+)', normalized, re.I)
            if problem and current and current['section_type'] == 'troubleshooting':
                title = current['section_title']
                flush()
                current = start(title, 'troubleshooting', number)
                current['problem_title'] = problem[1]
            if line.strip():
                if current is None:
                    current = start('Other', 'other', number)
                current['page_end'] = number
                current['source_spans'].append(dict(page_number=number, line_start=index + 1, line_end=index + 1))
            if current:
                current['full_text'] += line + '\n'
            index += 1
    flush()
    return sections
