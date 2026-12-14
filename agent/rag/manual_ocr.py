"""CPU OCR text-layer recovery for manual previews; no file/database writes."""

from functools import lru_cache
import time

OCR_VERSION = 'rapidocr-manual-v1'


@lru_cache(maxsize=1)
def _engine():
    from rapidocr import RapidOCR
    return RapidOCR(params={
        # Wide fold-out manuals otherwise get reduced to 2000 pixels before
        # detection, destroying small text. Bound rendering separately.
        'Global.max_side_len': 6000,
        'Global.log_level': 'warning',
        'EngineConfig.onnxruntime.intra_op_num_threads': 4,
        'EngineConfig.onnxruntime.inter_op_num_threads': 1,
    })


def recover_page(page, *, dpi=300, whole_page=False) -> dict:
    from pymupdf4llm.ocr.exec_ocr_interface import exec_ocr_full
    from pymupdf4llm.ocr.get_culled_pixmap import MAX_PIXELS, max_dpi_for_page

    started = time.perf_counter()
    lines = []
    render = {}

    def recognize(image):
        height, width = image.shape[:2]
        render.update(width=width, height=height)
        output = _engine()(image)
        if output.boxes is None or output.txts is None or output.scores is None:
            return []
        result = []
        sx, sy = page.rect.width / width, page.rect.height / height
        for box, text, score in zip(output.boxes, output.txts, output.scores, strict=True):
            if not text.strip():
                continue
            points = box.tolist()
            bbox = [min(p[0] for p in points)*sx + page.rect.x0,
                    min(p[1] for p in points)*sy + page.rect.y0,
                    max(p[0] for p in points)*sx + page.rect.x0,
                    max(p[1] for p in points)*sy + page.rect.y0]
            lines.append(dict(text=text, confidence=float(score), bbox=bbox))
            result.append((box, text, float(score)))
        return result

    # Pinned upstream adapter masks existing native text and maps boxes back
    # to the original PDF page coordinates before Layout analysis.
    effective_dpi=min(dpi, max_dpi_for_page(page.rect, MAX_PIXELS))
    if whole_page:
        import numpy as np
        import pymupdf
        pix = page.get_pixmap(dpi=effective_dpi, colorspace=pymupdf.csRGB, alpha=False)
        recognize(np.frombuffer(pix.samples,dtype=np.uint8).reshape(pix.height,pix.width,3))
    else:
        exec_ocr_full(page, recognize, dpi=dpi, language='eng', keep_ocr_text=False)
    return dict(ocr_engine='rapidocr', ocr_version=OCR_VERSION, requested_dpi=dpi,
                effective_dpi=effective_dpi,
                render_pixels=render, ocr_lines=lines, ocr_text='\n'.join(line['text'] for line in lines) if whole_page else page.get_text(),
                elapsed_seconds=round(time.perf_counter()-started, 3))
