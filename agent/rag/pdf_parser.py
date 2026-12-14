"""Layout-aware PDF extraction; no embedding or database side effects."""

from pathlib import Path
import re


PDF_PARSING_VERSION = 'pymupdf4llm-layout-no-page-furniture-v1'


def extract_layout_pages(doc) -> list[dict]:
    """Shared text-layer-only extraction with 1-based page provenance."""
    import pymupdf4llm
    pymupdf4llm.use_layout(True)
    return pymupdf4llm.to_markdown(
        doc, page_chunks=True, header=False, footer=False, use_ocr=False,
        write_images=False, embed_images=False, show_progress=False,
    )


def _paddle_ocr_callback():
    """Adapt optional PaddleOCR 2.x to the parser's OCR geometry handling."""
    engine = None

    def full_ocr(image):
        nonlocal engine
        from paddleocr import PaddleOCR
        if engine is None:
            engine = PaddleOCR(use_angle_cls=True, lang='ch')
        results = engine.ocr(image, cls=True)
        return [(box, text, score) for box, (text, score) in (results[0] or [])]

    def recognize(page, **kwargs):
        from pymupdf4llm.ocr.exec_ocr_interface import exec_ocr_full
        # Upstream masks native text, fits OCR boxes, and handles page rotation.
        return exec_ocr_full(page, full_ocr, **kwargs)

    return recognize


def _nest_headings(markdown: str) -> str:
    """Keep extracted sections below the filename root, without altering code."""
    output = []
    fence = None
    for line in markdown.replace('\r\n', '\n').replace('\r', '\n').split('\n'):
        marker = re.match(r'^\s*(`{3,}|~{3,})', line)
        if marker:
            if fence is None:
                fence = marker.group(1)[0]
            elif marker.group(1)[0] == fence:
                fence = None
            output.append(line)
            continue
        if fence is None:
            line = re.sub(r'^(#{1,6})(\s+)', lambda m: '#' * min(6, len(m[1]) + 1) + m[2], line)
            if not line.strip() and (not output or not output[-1].strip()):
                continue
        output.append(line)
    return '\n'.join(output).strip()


def convert_pdf(pdf_path: str, output_dir: str = None, ocr: bool = False,
                ocr_engine: str = 'tesseract') -> dict:
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(pdf_path)
    import pymupdf
    import pymupdf4llm

    if ocr_engine not in ('tesseract', 'paddle', 'rapidocr'):
        raise ValueError(f'Unsupported PDF OCR engine: {ocr_engine}')
    pymupdf4llm.use_layout(True)
    ocr_pages = set()
    callback = None
    if ocr:
        if ocr_engine == 'paddle':
            recognize = _paddle_ocr_callback()
        elif ocr_engine == 'rapidocr':
            def recognize(page, **kwargs):
                from pymupdf4llm.ocr.rapidocr_api import exec_ocr
                exec_ocr(page, **kwargs)
        else:
            def recognize(page, **kwargs):
                if not pymupdf.get_tessdata():
                    raise RuntimeError('Tesseract language data unavailable; install tessdata or use paddle OCR')
                from pymupdf4llm.ocr.tesseract_api import exec_ocr
                exec_ocr(page, **kwargs)

        def callback(page, **kwargs):
            recognize(page, **kwargs)
            ocr_pages.add(page.number)

    # Layout/OCR may modify pages in memory; the original file is never saved.
    with pymupdf.open(str(path)) as doc:
        total = len(doc)
        text_pages = 0
        scanned_pages = 0
        for page in doc:
            if len(page.get_text().strip()) >= 10:
                text_pages += 1
            elif page.get_images() or page.get_drawings():
                scanned_pages += 1
        markdown = pymupdf4llm.to_markdown(
            doc, header=False, footer=False, use_ocr=ocr,
            ocr_function=callback, ocr_language='eng',
            write_images=False, embed_images=False, show_progress=False,
        )
    body = _nest_headings(markdown)
    markdown = f'# {path.stem}\n\n{body}\n' if body else ''
    output_path = None
    if output_dir:
        target = Path(output_dir) / f'{path.stem}.md'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(markdown, encoding='utf-8')
        output_path = str(target)
    return {
        'markdown': markdown, 'pages': total, 'text_pages': text_pages,
        'scanned_pages': scanned_pages, 'output_path': output_path,
        'parser': 'pymupdf4llm', 'parser_version': pymupdf4llm.__version__,
        'parsing_version': PDF_PARSING_VERSION, 'ocr_used': bool(ocr_pages),
        'ocr_engine': ocr_engine if ocr_pages else None,
    }
