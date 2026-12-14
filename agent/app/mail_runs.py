"""Track one run per inbound message, independently of LangGraph checkpoints."""

from contextvars import ContextVar
from pathlib import Path
import re
import time
from uuid import uuid4

_active = ContextVar('active_mail_run', default=None)
STALE_SECONDS = 900


_SCHEMA = (Path(__file__).resolve().parents[2] / 'server/sql/agent_mail_runs.sql').read_text(encoding='utf-8')


def _schema(db):
    for statement in _SCHEMA.strip().split(';'):
        if statement.strip():
            db.execute(statement)


def claim(db, conversation_id, message_id, *, retry=False, resume=False):
    _schema(db)
    token = uuid4().hex
    now = int(time.time())
    changed = db.execute('''INSERT INTO agent_mail_runs
        (message_id, conversation_id, token, attempt, status, stage, updated_at)
        VALUES (?, ?, ?, 1, 'running', 'preparing', ?)
        ON CONFLICT(message_id) DO UPDATE SET token=excluded.token,
        attempt=agent_mail_runs.attempt+1, status='running', stage='preparing',
        error_code=NULL, updated_at=excluded.updated_at
        WHERE agent_mail_runs.conversation_id=excluded.conversation_id AND (
            (agent_mail_runs.status='running' AND agent_mail_runs.updated_at <= ? AND (? OR ?))
            OR agent_mail_runs.status='queued'
            OR (agent_mail_runs.status<>'running' AND (? OR ?))
        )''', (message_id, conversation_id, token, now, now - STALE_SECONDS,
               retry, resume, retry, resume)).rowcount
    if changed:
        return token, None
    row = db.execute('SELECT status, suggestion_id FROM agent_mail_runs WHERE message_id=?',
                     (message_id,)).fetchone()
    return None, dict(row)


def progress(db, token, stage):
    db.execute("UPDATE agent_mail_runs SET stage=?, updated_at=? WHERE token=? AND status='running'",
               (stage, int(time.time()), token))


def finish(db, token, result, error_stage=None, diagnostic_error=None):
    error = result.get('error')
    if result.get('service_review_reason') == 'deadline_exceeded':
        error = 'deadline_exceeded'
    if result.get('service_stage') in ('marketing_closed', 'marketing_no_action'):
        db.execute("""UPDATE agent_mail_runs SET status='skipped', stage=?,
            error_code=NULL, suggestion_id=NULL, updated_at=? WHERE token=? AND status='running'""",
            (result['service_stage'], int(time.time()), token))
        return
    elif result.get('service_stage') == 'marketing_review':
        db.execute("""UPDATE agent_mail_runs SET status='manual_review', stage='marketing_review',
            error_code=NULL, suggestion_id=NULL, updated_at=? WHERE token=? AND status='running'""",
            (int(time.time()), token))
        return
    elif result.get('deferred'):
        status = 'waiting'
    elif result.get('handoff_id') or result.get('service_stage') == 'manual_review' or error == 'warranty_unverified':
        status = 'manual_review'
    elif result.get('suggestion_id'):
        status = 'draft_ready'
    elif result.get('skipped'):
        status = 'skipped'
    else:
        status, error = 'failed', error or 'no_result'
    error_code = str(diagnostic_error or error or '')
    if error_code and not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', error_code):
        error_code = 'agent_error'
    stage = error_stage if error_code and error_stage else None
    db.execute('''UPDATE agent_mail_runs SET status=?, stage=coalesce(?,stage),
        error_code=?, suggestion_id=coalesce(?,suggestion_id), updated_at=?
        WHERE token=? AND status='running' ''',
        (status, stage, error_code or None, result.get('suggestion_id'), int(time.time()), token))


def list_runs(db, conversation_id):
    _schema(db)
    rows = db.execute('''SELECT message_id, attempt, status, stage, error_code, suggestion_id, updated_at
        FROM agent_mail_runs WHERE conversation_id=?''', (conversation_id,))
    cutoff = int(time.time()) - STALE_SECONDS
    result = []
    for row in rows:
        item = dict(row)
        if item['status'] in ('running', 'queued') and item['updated_at'] <= cutoff:
            item.update(status='failed', error_code='run_interrupted')
        result.append(item)
    return result


def set_stage(stage):
    tracker = _active.get()
    if tracker:
        tracker['write'](stage)
        tracker['stage'] = stage


def note_error(stage, error_code=None):
    tracker = _active.get()
    if tracker and tracker['error_stage'] is None:
        tracker['error_stage'] = stage
        tracker['error_code'] = error_code
