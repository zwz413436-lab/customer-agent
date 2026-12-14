"""Bound template model context to its first turn; full evidence stays internal."""
import re


def execution_evidence(result, body=''):
    """Copy the selected template's current turn without changing its archive.

    Evidence IDs, locators and citation numbers continue to identify the full
    source in knowledge_result. Only the consumer's supported_quote is narrowed.
    """
    selected = (result.get('template_result') or {}).get('selected') or {}
    evidence = result.get('evidence') or []
    if 'applicable_excerpt' not in selected:
        return evidence
    excerpt = selected.get('applicable_excerpt')
    fragment = first_turn_fragment(excerpt, body) if isinstance(excerpt, str) and excerpt.strip() else None
    conditions = selected.get('required_conditions') or []
    if fragment and conditions:
        fragment = 'Required applicability conditions (not verified): ' + '; '.join(conditions) + '\n' + fragment
    return [{**row, 'source_reply': row.get('source_reply') or row.get('supported_quote') or '',
             'applicable_excerpt': fragment or '', 'supported_quote': fragment or ''}
            if (row.get('source_type') == 'customer_template' and selected.get('record_id')
                and (row.get('locator') or {}).get('record_id') == selected['record_id'])
            else row for row in evidence]


def first_turn_fragment(reply,body):
    text=reply.strip()
    # Strip references to attachments that this drafting service cannot attach.
    text=re.sub(r'(?i)Please (?:refer to|see) the attached (?:image|picture|photo)\.\s*','',text)
    markers=list(re.finditer(r'(?m)^\s*\(?\d+[.)]\s*',text))
    if len(markers)>1:text=text[:markers[1].start()].strip()
    else:
        # A future branch belongs to a later round, not the current instruction.
        text=re.split(r'(?i)\bif (?:the )?(?:problem|issue) (?:persists|remains)'
            r'|\bif\b[^.!?\n]{0,140}\b(?:problem persists|problem remains|still has the problem)'
            r'|如果.{0,10}(?:仍|还是)',text,maxsplit=1)[0].strip()
    from agent.rag.content_processing import separate_content
    text=separate_content(text)['technical_text']
    if not text:return None
    reset=r'(?i)reset|restor\w*.{0,20}factory|恢复出厂|重置'
    done=r'(?i)already.{0,25}(?:reset|restor)|(?:I|we)\s+(?:have\s+)?(?:reset|restored)|已经.{0,8}(?:恢复|重置)'
    if re.search(reset,text) and re.search(done,body):return None
    if re.search(reset,text):
        from .diagnostic_followup import _reported_actions
        if any(a['kind'] in ('factory_reset','reset_unspecified') for a in _reported_actions(body)):
            return None
    return text
