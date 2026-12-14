"""Deterministic batch assessment; scores are not a claim of OCR correctness."""


def verified_user_review(directory, hashes):
    import json
    from pathlib import Path
    receipt=Path(directory)/'user_review.json'
    if not receipt.is_file():
        return False
    review=json.loads(receipt.read_text(encoding='utf-8'))
    if review.get('method')!='user_reviewed' or any(review.get(key)!=value for key,value in hashes.items()):
        raise ValueError('User-reviewed artifact changed; previous approval cannot be reused')
    return True


def assess_pages(pages, *, user_reviewed=False):
    excluded=[]
    evidence=[]
    for page in pages:
        number=page['page_number']
        reason=None
        status=page['extraction_status']
        detail=dict(page_number=number,status=status)
        if status not in ('text','blank','ocr'):
            reason='unresolved_page_extraction'
        elif status != 'blank' and 'cleaned_markdown' in page and not page['cleaned_markdown'].strip():
            reason='empty_reconstructed_body'
        elif page.get('ocr_used') and not user_reviewed:
            lines=page.get('ocr_lines',[])
            total=sum(len(line['text']) for line in lines)
            mean=sum(len(line['text'])*line['confidence'] for line in lines)/max(1,total)
            weak=sum(len(line['text']) for line in lines if line['confidence']<.85)/max(1,total)
            detail.update(weighted_confidence=mean,weak_character_fraction=weak)
            if total<40 or mean<.96 or weak>.05:
                reason='ocr_confidence_requires_review'
        if reason:
            excluded.append(number)
            detail['reason']=reason
        evidence.append(detail)
    return dict(method='user_reviewed' if user_reviewed else (
                    'automated_ocr_quality_gate' if any(p.get('ocr_used') for p in pages) else 'text_quality_gate'),
                ocr_reviewed=bool(user_reviewed or any(p.get('ocr_used') for p in pages)),
                excluded_pages=excluded,page_assessment=evidence,
                note='Automated confidence gate is not human verification; unresolved model sections remain excluded.')
