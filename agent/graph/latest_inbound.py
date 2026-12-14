from pathlib import Path


_QUERY = (Path(__file__).resolve().parents[2] / 'server/sql/latest_inbound_email.sql').read_text(encoding='utf-8')


def latest_inbound(db, conversation_id):
    return db.execute(_QUERY, (conversation_id,)).fetchone()
