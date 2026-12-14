"""Shared gate for HTTP, background and direct graph runs; no model calls."""
import json
import re
import sqlite3
import time


def _has(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def image_order_revision(db, conversation_id):
    if not _has(db, 'image_order_batch'):
        return 0
    return db.execute('SELECT coalesce(sum(version),0) FROM image_order_batch WHERE conversation_id=?',
                      (conversation_id,)).fetchone()[0]


def image_order_resolution_notice(db, conversation_id, message_id):
    if not _has(db, 'image_order_batch'):
        return {}
    target_clause = ''
    params = [conversation_id, message_id]
    if _has(db, 'image_order_resume'):
        target_clause = ''' OR EXISTS(SELECT 1 FROM image_order_resume r WHERE r.message_id=b.message_id
            AND r.batch_version=b.version AND r.target_message_id=?)'''
        params.append(message_id)
    row = db.execute('''SELECT b.status,b.reason FROM image_order_batch b WHERE b.conversation_id=?
        AND b.status IN ('body_fallback','context_fallback') AND (b.message_id=?''' + target_clause + ''')
        ORDER BY b.updated_at DESC LIMIT 1''', params).fetchone()
    if not row:
        return {}
    return {'result': '图片中未提取到订单号', 'action': 'use_body_order' if row['status']=='body_fallback' else 'use_service_context',
            'supported_order_lookup': {'by_order_number': True, 'by_email': False},
            'fault_media_reviewed': False}


def image_order_fact_revision(db, conversation_id):
    if not _has(db, 'image_order_batch'):
        return 0
    if 'fact_revision' not in {r[1] for r in db.execute('PRAGMA table_info(image_order_batch)')}:
        return image_order_revision(db, conversation_id)
    rows=db.execute("SELECT fact_revision FROM image_order_batch WHERE conversation_id=? AND status IN ('verified','needs_review')",
                    (conversation_id,)).fetchall()
    raw=image_order_revision(db, conversation_id)
    return max((r[0] or raw for r in rows),default=0)


def image_order_context(db, conversation_id, message_id, body_text, order_ids):
    """Read a consistent media revision with this message's durable order IDs."""
    if not _has(db, 'image_order_batch'):
        return list(order_ids or []), 0, None
    for _ in range(3):
        revision = image_order_revision(db, conversation_id)
        mail = db.execute('SELECT order_ids FROM emails WHERE conversation_id=? AND message_id=?',
                          (conversation_id, message_id)).fetchone()
        durable = re.split(r'[,，\s]+', mail['order_ids'] or '') if mail else []
        current = list(dict.fromkeys([*(order_ids or []), *(v for v in durable if v)]))
        held = image_order_hold(db, conversation_id, message_id, body_text, current)
        if revision == image_order_revision(db, conversation_id):
            return current, revision, held
    return current, revision, {'conversation_id': conversation_id, 'message_id': message_id,
        'deferred': True, 'error': 'image_order_context_changed', 'suggestion_id': None}


def suggestion_image_hold(db, suggestion):
    revision = image_order_revision(db, suggestion['conversation_id'])
    if not revision:
        return None
    if not db.execute("SELECT 1 FROM image_order_batch WHERE conversation_id=? AND status NOT IN ('ignored','body_fallback','context_fallback') LIMIT 1",
                      (suggestion['conversation_id'],)).fetchone():
        return None
    try:
        payload = json.loads(suggestion['payload'])
        snapshot = payload.get('service_snapshot', {}) if isinstance(payload, dict) else {}
    except (ValueError, TypeError):
        snapshot = {}
    classification = snapshot.get('service_classification') or {}
    if (snapshot.get('service_stage') == 'knowledge_reply'
            and classification.get('request_purpose') in ('purchase', 'product_question')
            and not classification.get('order_request_guard')):
        return None
    if image_order_fact_revision(db, suggestion['conversation_id']) > snapshot.get('image_order_revision', 0):
        return 'image_order_context_changed'
    pending = db.execute("SELECT 1 FROM image_order_batch WHERE conversation_id=? AND status='needs_review' LIMIT 1",
                         (suggestion['conversation_id'],)).fetchone()
    return 'image_order_needs_review' if pending else None


def image_order_hold(db, conversation_id, message_id, body_text, order_ids):
    if not _has(db, 'image_order_batch'):
        return None
    batches = db.execute("SELECT status,reason FROM image_order_batch WHERE conversation_id=? AND status IN ('pending','needs_review') ORDER BY updated_at DESC"
                         if 'updated_at' in {row[1] for row in db.execute('PRAGMA table_info(image_order_batch)')}
                         else "SELECT status,reason FROM image_order_batch WHERE conversation_id=? AND status IN ('pending','needs_review')",
                         (conversation_id,)).fetchall()
    if not batches:
        return None
    from .service_flow import current_customer_text
    text = current_customer_text(body_text or '')
    independent = bool(re.search(r'what is the difference|difference between|what does.{0,35}mean|什么是|有什么区别|是什么意思', text, re.I))
    dependent = bool(re.search(r'refund|return|replac|warranty|tracking|\bmy order\b|broken|not work|退款|退货|换货|保修|物流|坏了|不亮', text, re.I))
    if independent and not dependent:
        return None
    row = next((b for b in batches if b['status'] == 'needs_review'), batches[0])
    if order_ids and row['status'] == 'pending':
        return None
    return {'conversation_id': conversation_id, 'message_id': message_id, 'deferred': True,
            'image_order_status': row['status'], 'image_order_reason': row['reason'],
            'service_stage': 'awaiting_image_order' if row['status'] == 'pending' else 'manual_review',
            'suggestion_id': None, 'error': 'image_order_pending' if row['status'] == 'pending' else 'image_order_needs_review'}


def claim_image_resume(db, event, conversation_id, message_id):
    """At most one graph start per durable event, including ambiguous retries."""
    if not _has(db, 'image_order_run'):
        return {'ok': False, 'error': 'image_order_event_stale'}
    row = db.execute('''SELECT r.*,b.version FROM image_order_resume r
        JOIN image_order_batch b ON b.message_id=r.message_id WHERE r.id=?''', (event.get('id'),)).fetchone()
    target = (row['target_message_id'] or row['message_id']) if row else None
    if (not row or row['conversation_id'] != conversation_id or target != message_id
            or row['batch_version'] != row['version'] or event.get('batch_version') != row['version']):
        return {'ok': False, 'error': 'image_order_event_stale'}
    try:
        db.execute("INSERT INTO image_order_run(event_id,message_id,status,created_at) VALUES(?,?,'running',?)",
                   (row['id'], message_id, int(time.time() * 1000)))
        return None
    except sqlite3.IntegrityError:
        previous = db.execute('SELECT status,result_json FROM image_order_run WHERE event_id=?', (row['id'],)).fetchone()
        if previous['status'] == 'done':
            return json.loads(previous['result_json'])
        return {'ok': True, 'deferred': True, 'error': 'image_order_resume_in_progress', 'suggestion_id': None}


def finish_image_resume(db, event_id, result):
    db.execute("UPDATE image_order_run SET status='done',result_json=? WHERE event_id=?",
               (json.dumps(result, ensure_ascii=False), event_id))
