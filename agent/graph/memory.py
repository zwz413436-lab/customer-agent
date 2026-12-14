"""Durable, role-isolated conversation memory.

Business records remain the source of truth. This module materializes those
records into a shared event stream plus per-expert summaries in PostgreSQL.
The business SQLite outbox bridges the two databases, while LangGraph runtime
checkpoints remain in their separate SQLite database.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from uuid import uuid4
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional

try:  # Installed package layout (agent/ is on sys.path)
    from app.config import get_settings
except ModuleNotFoundError:  # Repository-root imports used by unit tests/tools
    from agent.app.config import get_settings

logger = logging.getLogger(__name__)

SHARED_NAMESPACE = "shared"
SHARED_SUMMARY_NAMESPACE = "shared_facts"
EXPERT_NAMESPACES = (
    "intent_classifier",
    "support_reply",
    "refund_advisor",
    "return_advisor",
)

MEMORY_INSTRUCTIONS = """[Conversation Memory]
以下内容来自已持久化的会话记忆：
- 当前来信永远优先于旧记忆。
- negative_constraint 表示人工拒绝过的方案，不是对客户的承诺。
- inferred 是模型历史判断，必须结合当前来信重新验证。
- 不得把摘要中没有明确来源的内容提升为事实。
"""

SHARED_SUMMARY_DEFAULT: Dict[str, Any] = {
    "customer": {},
    "orders": [],
    "products": [],
    "issue_timeline": [],
    "troubleshooting_done": [],
    "approved_commitments": [],
    "evidence_status": [],
    "unresolved_items": [],
    "last_customer_goal": "",
    "source_event_ids": [],
}

ROLE_SUMMARY_DEFAULT: Dict[str, Any] = {
    "decisions": [],
    "rejected_actions": [],
    "open_questions": [],
    "role_notes": [],
    "source_event_ids": [],
}

# Durable claims coordinate workers without holding a database lock over HTTP.
SUMMARY_LEASE_SECONDS = 300
SUMMARY_RETRY_SECONDS = 900
SUMMARY_MAX_ATTEMPTS = 3
SUMMARY_TASK_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_summary_tasks (
    thread_id TEXT NOT NULL,
    namespace TEXT NOT NULL,
    summary_version INTEGER NOT NULL,
    through_event_id BIGINT NOT NULL,
    owner TEXT NOT NULL,
    lease_until DOUBLE PRECISION NOT NULL DEFAULT 0,
    retry_after DOUBLE PRECISION NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(thread_id, namespace)
);
"""

_BUSINESS_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    event_key TEXT NOT NULL UNIQUE,
    namespace TEXT NOT NULL,
    event_kind TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    metadata TEXT NOT NULL DEFAULT '{}',
    occurred_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    processed_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_memory_outbox_status
ON memory_outbox(status, id);
"""

_MEMORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_threads (
    thread_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL UNIQUE,
    normalized_email TEXT NOT NULL,
    bootstrap_status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_active_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id TEXT NOT NULL,
    namespace TEXT NOT NULL,
    event_key TEXT NOT NULL,
    event_kind TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    metadata TEXT NOT NULL DEFAULT '{}',
    occurred_at TEXT NOT NULL,
    token_estimate INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE(thread_id, event_key)
);
CREATE INDEX IF NOT EXISTS idx_memory_events_thread
ON memory_events(thread_id, id);
CREATE INDEX IF NOT EXISTS idx_memory_events_namespace
ON memory_events(thread_id, namespace, id);

CREATE TABLE IF NOT EXISTS memory_summaries (
    thread_id TEXT NOT NULL,
    namespace TEXT NOT NULL,
    summary_json TEXT NOT NULL DEFAULT '{}',
    summarized_through_event_id INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 0,
    token_estimate INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(thread_id, namespace)
);
"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normalize_email(email: str) -> str:
    return (email or "").strip().lower() or "unknown"


def build_thread_id(email: str, conversation_id: str) -> str:
    return f"{normalize_email(email)}::{conversation_id}"


def estimate_tokens(text: str) -> int:
    """Conservative tokenizer-free estimate for mixed Chinese/English text."""
    if not text:
        return 0
    cjk = sum(1 for char in text if "\u3400" <= char <= "\u9fff")
    return cjk + max(1, (len(text) - cjk + 3) // 4)


def _json_dict(value: Any, default: Dict[str, Any]) -> Dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    return dict(default)


def ensure_business_schema(db: sqlite3.Connection) -> None:
    db.executescript(_BUSINESS_SCHEMA)


def enqueue_outbox(
    db: sqlite3.Connection,
    *,
    conversation_id: str,
    event_key: str,
    namespace: str,
    event_kind: str,
    role: str,
    content: str,
    metadata: Optional[Dict[str, Any]] = None,
    occurred_at: str = "",
) -> bool:
    """Append an idempotent event to the business outbox."""
    cur = db.execute(
        """
        INSERT OR IGNORE INTO memory_outbox
          (conversation_id, event_key, namespace, event_kind, role, content,
           metadata, occurred_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            conversation_id,
            event_key,
            namespace,
            event_kind,
            role,
            content or "",
            json.dumps(metadata or {}, ensure_ascii=False),
            occurred_at or _now(),
        ),
    )
    return bool(cur.rowcount)


class MemoryManager:
    def __init__(
        self,
        checkpoint_path: Optional[str] = None,
        *,
        settings: Any = None,
        summarizer: Optional[Callable[[Dict[str, Any], int], Optional[Dict[str, Any]]]] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.path = checkpoint_path or getattr(self.settings, "memory_sqlite_path", "") or self.settings.checkpoint_db_path
        self.checkpoint_path = checkpoint_path or getattr(self.settings, "checkpoint_db_path", self.path)
        self.enabled = bool(getattr(self.settings, "memory_enabled", True))
        self.memory_store = str(getattr(self.settings, "memory_store", "postgres")).lower()
        if self.memory_store not in {"postgres", "sqlite"}:
            raise ValueError("memory_store must be 'postgres' or 'sqlite'")
        self.recent_turns = int(getattr(self.settings, "memory_recent_turns", 6))
        self.trigger_turns = int(getattr(self.settings, "memory_summary_trigger_turns", 8))
        self.token_threshold = int(getattr(self.settings, "memory_summary_token_threshold", 6000))
        self.summary_max_tokens = int(getattr(self.settings, "memory_summary_max_tokens", 1200))
        self.retention_days = int(getattr(self.settings, "memory_retention_days", 180))
        self._summarizer = summarizer or self._llm_summarize
        self._lock = threading.RLock()
        if self.enabled:
            self._ensure_schema()

    def _connect(self):
        if self.memory_store == "postgres":
            from .memory_pg import pg_memory_connection

            return pg_memory_connection()
        path = Path(self.path)
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            if self.memory_store == "postgres":
                from .memory_pg import MEMORY_PG_SCHEMA

                conn.executescript(MEMORY_PG_SCHEMA)
            else:
                conn.executescript(_MEMORY_SCHEMA)
            conn.executescript(SUMMARY_TASK_SCHEMA)

    def _begin_write(self, conn, lock_key: str) -> None:
        """Serialize summary/bootstrap writes on both supported stores."""
        if self.memory_store == "postgres":
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (lock_key,))
        else:
            conn.execute("BEGIN IMMEDIATE")

    def resolve_thread(self, conversation_id: str, email: str) -> str:
        """Return the frozen thread id for a conversation."""
        if not self.enabled:
            return build_thread_id(email, conversation_id)
        normalized = normalize_email(email)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT thread_id FROM memory_threads WHERE conversation_id=?",
                (conversation_id,),
            ).fetchone()
            if row:
                return str(row["thread_id"])
            thread_id = build_thread_id(normalized, conversation_id)
            now = _now()
            conn.execute(
                """
                INSERT INTO memory_threads
                  (thread_id, conversation_id, normalized_email, bootstrap_status,
                   created_at, updated_at, last_active_at)
                VALUES (?, ?, ?, 'pending', ?, ?, ?)
                ON CONFLICT(conversation_id) DO NOTHING
                """,
                (thread_id, conversation_id, normalized, now, now, now),
            )
            # A concurrent first request may have frozen a different normalized
            # email milliseconds earlier; always return the database winner.
            frozen = conn.execute(
                "SELECT thread_id FROM memory_threads WHERE conversation_id=?",
                (conversation_id,),
            ).fetchone()
            return str(frozen["thread_id"])

    def _insert_event(self, conn: sqlite3.Connection, thread_id: str, event: Dict[str, Any]) -> bool:
        content = (event.get("content") or "").strip()
        raw_metadata = event.get("metadata") or {}
        encoded_metadata = (
            raw_metadata if isinstance(raw_metadata, str)
            else json.dumps(raw_metadata, ensure_ascii=False)
        )
        cur = conn.execute(
            """
            INSERT INTO memory_events
              (thread_id, namespace, event_key, event_kind, role, content,
               metadata, occurred_at, token_estimate, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(thread_id, event_key) DO NOTHING
            """,
            (
                thread_id,
                event.get("namespace") or SHARED_NAMESPACE,
                event["event_key"],
                event["event_kind"],
                event.get("role") or "system",
                content,
                encoded_metadata,
                event.get("occurred_at") or _now(),
                estimate_tokens(content),
                _now(),
            ),
        )
        if cur.rowcount and event.get("event_kind") != "inferred":
            conn.execute(
                "UPDATE memory_threads SET updated_at=?, last_active_at=? WHERE thread_id=?",
                (_now(), event.get("occurred_at") or _now(), thread_id),
            )
        return bool(cur.rowcount)

    @staticmethod
    def _suggestion_text(row: sqlite3.Row) -> str:
        editor = (row["editor_text"] or "").strip()
        if editor:
            return editor
        payload = row["payload"] or ""
        parsed = _json_dict(payload, {})
        return str(parsed.get("draft") or payload)

    def bootstrap_if_needed(self, business_db: sqlite3.Connection, conversation_id: str, email: str) -> str:
        thread_id = self.resolve_thread(conversation_id, email)
        if not self.enabled:
            return thread_id
        with self._lock, self._connect() as memory_db:
            # Even after bootstrap, rescan this one conversation. INSERT OR
            # IGNORE makes it cheap and captures outbound emails written by
            # systems that do not participate in our memory outbox.

            events: list[Dict[str, Any]] = []
            emails = business_db.execute(
                """
                SELECT message_id, direction, subject, body_text, email_time
                FROM emails WHERE conversation_id=?
                ORDER BY email_time, message_id
                """,
                (conversation_id,),
            ).fetchall()
            seen_outbound: set[str] = set()
            for mail in emails:
                direction = mail["direction"] or ""
                role = "customer" if direction == "收" else "agent"
                kind = "customer_message" if role == "customer" else "sent_message"
                content = f"主题: {mail['subject'] or ''}\n{mail['body_text'] or ''}".strip()
                if role == "agent":
                    seen_outbound.add(" ".join(content.split()).lower())
                    seen_outbound.add(" ".join((mail["body_text"] or "").split()).lower())
                events.append({
                    "event_key": f"email:{mail['message_id']}:{kind}",
                    "namespace": SHARED_NAMESPACE,
                    "event_kind": kind,
                    "role": role,
                    "content": content,
                    "metadata": {"source": "emails", "message_id": mail["message_id"]},
                    "occurred_at": mail["email_time"] or _now(),
                })

            suggestions = business_db.execute(
                """
                SELECT id, suggestion_type, payload, editor_text, status, reviewed_at, reject_reason
                FROM agent_suggestions
                WHERE conversation_id=? AND status IN ('accepted','rejected')
                ORDER BY COALESCE(NULLIF(reviewed_at,''), created_at), id
                """,
                (conversation_id,),
            ).fetchall()
            superseded_keys: list[str] = []
            for item in suggestions:
                text = self._suggestion_text(item)
                if item["status"] == "accepted" and item["suggestion_type"] in ("reply", "status_answer"):
                    normalized_text = " ".join(text.split()).lower()
                    if normalized_text and normalized_text in seen_outbound:
                        superseded_keys.append(f"suggestion:{item['id']}:accepted")
                        continue
                    events.append({
                        "event_key": f"suggestion:{item['id']}:accepted",
                        "namespace": SHARED_NAMESPACE,
                        "event_kind": "approved_reply",
                        "role": "agent",
                        "content": text,
                        "metadata": {"suggestion_type": item["suggestion_type"]},
                        "occurred_at": item["reviewed_at"] or _now(),
                    })
                elif item["status"] == "rejected":
                    namespace = self._namespace_for_suggestion(item["suggestion_type"])
                    events.append({
                        "event_key": f"suggestion:{item['id']}:rejected",
                        "namespace": namespace,
                        "event_kind": "negative_constraint",
                        "role": "system",
                        "content": f"被拒绝方案: {text}\n原因: {item['reject_reason'] or ''}",
                        "metadata": {"suggestion_type": item["suggestion_type"]},
                        "occurred_at": item["reviewed_at"] or _now(),
                    })

            events.extend(self._bootstrap_plans(business_db, conversation_id, "refunds", "refund_advisor"))
            events.extend(self._bootstrap_plans(business_db, conversation_id, "returns", "return_advisor"))
            events.sort(key=lambda event: (event.get("occurred_at") or "", event["event_key"]))
            self._begin_write(memory_db, f"bootstrap::{thread_id}")
            try:
                for event_key in superseded_keys:
                    memory_db.execute(
                        "DELETE FROM memory_events WHERE thread_id=? AND event_key=?",
                        (thread_id, event_key),
                    )
                for event in events:
                    self._insert_event(memory_db, thread_id, event)
                memory_db.execute(
                    """
                    UPDATE memory_threads
                    SET bootstrap_status='complete', updated_at=?
                    WHERE thread_id=?
                    """,
                    (_now(), thread_id),
                )
                memory_db.commit()
            except Exception:
                memory_db.rollback()
                raise
        self.compact_if_needed(thread_id)
        return thread_id

    @staticmethod
    def _bootstrap_plans(
        db: sqlite3.Connection, conversation_id: str, table: str, namespace: str
    ) -> list[Dict[str, Any]]:
        rows = db.execute(
            f"""
            SELECT * FROM {table}
            WHERE conversation_id=? AND status IN ('approved','rejected')
            ORDER BY created_at, id
            """,
            (conversation_id,),
        ).fetchall()
        events = []
        for row in rows:
            data = dict(row)
            status = data.get("status")
            events.append({
                "event_key": f"{table}:{data['id']}:{status}",
                "namespace": SHARED_NAMESPACE if status == "approved" else namespace,
                "event_kind": "approved_action" if status == "approved" else "negative_constraint",
                "role": "agent" if status == "approved" else "system",
                "content": json.dumps(data, ensure_ascii=False, default=str),
                "metadata": {"source_table": table, "record_id": data["id"]},
                "occurred_at": data.get("created_at") or _now(),
            })
        return events

    @staticmethod
    def _namespace_for_suggestion(suggestion_type: str) -> str:
        if suggestion_type == "refund_plan":
            return "refund_advisor"
        if suggestion_type == "return_plan":
            return "return_advisor"
        return "support_reply"

    def process_outbox(self, business_db: sqlite3.Connection, conversation_id: str = "") -> int:
        if not self.enabled:
            return 0
        ensure_business_schema(business_db)
        query = "SELECT * FROM memory_outbox WHERE status='pending'"
        args: tuple[Any, ...] = ()
        if conversation_id:
            query += " AND conversation_id=?"
            args = (conversation_id,)
        query += " ORDER BY id LIMIT 100"
        rows = business_db.execute(query, args).fetchall()
        processed = 0
        touched: set[str] = set()
        for row in rows:
            try:
                conv = business_db.execute(
                    "SELECT email FROM conversations WHERE conversation_id=?",
                    (row["conversation_id"],),
                ).fetchone()
                email = conv["email"] if conv else ""
                thread_id = self.resolve_thread(row["conversation_id"], email or "")
                with self._lock, self._connect() as memory_db:
                    self._insert_event(memory_db, thread_id, dict(row))
                business_db.execute(
                    """
                    UPDATE memory_outbox
                    SET status='processed', attempts=attempts+1, processed_at=?, last_error=''
                    WHERE id=?
                    """,
                    (_now(), row["id"]),
                )
                processed += 1
                touched.add(thread_id)
            except Exception as exc:
                business_db.execute(
                    "UPDATE memory_outbox SET attempts=attempts+1, last_error=? WHERE id=?",
                    (f"{type(exc).__name__}:{exc}"[:500], row["id"]),
                )
                logger.warning("memory outbox %s failed: %s", row["id"], exc)
        business_db.commit()
        for thread_id in touched:
            self.compact_if_needed(thread_id)
        return processed

    def record_inference(self, thread_id: str, message_id: str, data: Dict[str, Any]) -> None:
        if not self.enabled or not thread_id or not message_id:
            return
        event = {
            "event_key": f"classification:{message_id}",
            "namespace": "intent_classifier",
            "event_kind": "inferred",
            "role": "assistant",
            "content": json.dumps(data, ensure_ascii=False),
            "metadata": {"confidence": data.get("confidence")},
            "occurred_at": _now(),
        }
        with self._lock, self._connect() as conn:
            self._insert_event(conn, thread_id, event)

    def _summary_row(self, conn: sqlite3.Connection, thread_id: str, namespace: str) -> Dict[str, Any]:
        row = conn.execute(
            """
            SELECT summary_json, summarized_through_event_id, version, token_estimate
            FROM memory_summaries WHERE thread_id=? AND namespace=?
            """,
            (thread_id, namespace),
        ).fetchone()
        default = SHARED_SUMMARY_DEFAULT if namespace == SHARED_SUMMARY_NAMESPACE else ROLE_SUMMARY_DEFAULT
        if not row:
            return {
                "summary": dict(default),
                "through": 0,
                "version": 0,
                "tokens": 0,
            }
        return {
            "summary": _json_dict(row["summary_json"], default),
            "through": int(row["summarized_through_event_id"] or 0),
            "version": int(row["version"] or 0),
            "tokens": int(row["token_estimate"] or 0),
        }

    @staticmethod
    def _visible_clause(namespace: str) -> tuple[str, tuple[str, ...]]:
        if namespace == SHARED_SUMMARY_NAMESPACE:
            return "namespace=?", (SHARED_NAMESPACE,)
        return "namespace=?", (namespace,)

    def compact_if_needed(self, thread_id: str, namespaces: Optional[Iterable[str]] = None) -> int:
        if not self.enabled:
            return 0
        target_namespaces = tuple(namespaces) if namespaces is not None else (SHARED_SUMMARY_NAMESPACE,)
        count = 0
        for namespace in target_namespaces:
            if self._compact_one(thread_id, namespace):
                count += 1
        return count

    def _compact_one(self, thread_id: str, namespace: str) -> bool:
        owner = uuid4().hex
        with self._lock, self._connect() as conn:
            self._begin_write(conn, f"summary::{thread_id}::{namespace}")
            current = self._summary_row(conn, thread_id, namespace)
            clause, clause_args = self._visible_clause(namespace)
            events = conn.execute(
                f"""
                SELECT * FROM memory_events
                WHERE thread_id=? AND id>? AND {clause}
                ORDER BY id
                """,
                (thread_id, current["through"], *clause_args),
            ).fetchall()
            customer_events = (
                [event for event in events if event["event_kind"] == "customer_message"]
                if namespace == SHARED_SUMMARY_NAMESPACE else events
            )
            token_total = sum(int(event["token_estimate"] or 0) for event in events)
            if len(customer_events) <= self.trigger_turns and token_total <= self.token_threshold:
                return False
            if len(customer_events) > self.recent_turns:
                keep_from = customer_events[-self.recent_turns]["id"]
                to_summarize = [event for event in events if event["id"] < keep_from]
            else:
                # A few very large turns: retain the newest customer message verbatim.
                newest_customer = customer_events[-1]["id"] if customer_events else events[-1]["id"]
                to_summarize = [event for event in events if event["id"] < newest_customer]
            if not to_summarize:
                return False
            payload = {
                "namespace": namespace,
                "previous_summary": current["summary"],
                "events": [self._event_for_prompt(event) for event in to_summarize],
            }
            last_event_id = int(to_summarize[-1]["id"])
            task = conn.execute(
                "SELECT * FROM memory_summary_tasks WHERE thread_id=? AND namespace=?",
                (thread_id, namespace),
            ).fetchone()
            now = time.time()
            same_batch = bool(task and task['summary_version'] == current['version']
                              and task['through_event_id'] == last_event_id)
            if task and (task['lease_until'] > now or task['retry_after'] > now):
                return False
            attempts = int(task['attempts']) if same_batch else 0
            if attempts >= SUMMARY_MAX_ATTEMPTS:
                return False
            conn.execute(
                """INSERT INTO memory_summary_tasks
                   (thread_id, namespace, summary_version, through_event_id, owner,
                    lease_until, retry_after, attempts)
                   VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                   ON CONFLICT(thread_id, namespace) DO UPDATE SET
                     summary_version=excluded.summary_version,
                     through_event_id=excluded.through_event_id, owner=excluded.owner,
                     lease_until=excluded.lease_until, retry_after=0, attempts=excluded.attempts""",
                (thread_id, namespace, current['version'], last_event_id, owner,
                 now + SUMMARY_LEASE_SECONDS, attempts + 1),
            )
            conn.commit()

        # Never hold a SQLite write lock during a network model call.
        summary = None
        try:
            summary = self._summarizer(payload, self.summary_max_tokens)
        except Exception as exc:
            logger.warning("memory summary failed for %s/%s: %s", thread_id, namespace, exc)
        template = (
            SHARED_SUMMARY_DEFAULT
            if namespace == SHARED_SUMMARY_NAMESPACE
            else ROLE_SUMMARY_DEFAULT
        )
        # Keep a stable public shape even when an OpenAI-compatible backend
        # returns extra keys or omits an empty field.
        valid = isinstance(summary, dict) and bool(summary) and any(key in summary for key in template)
        if valid:
            summary = {key: summary.get(key, default) for key, default in template.items()}
            encoded = json.dumps(summary, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            self._begin_write(conn, f"summary::{thread_id}::{namespace}")
            try:
                task = conn.execute(
                    "SELECT owner, lease_until FROM memory_summary_tasks WHERE thread_id=? AND namespace=?",
                    (thread_id, namespace),
                ).fetchone()
                if not task or task['owner'] != owner or task['lease_until'] <= time.time():
                    return False
                if not valid:
                    conn.execute(
                        "UPDATE memory_summary_tasks SET lease_until=0, retry_after=? "
                        "WHERE thread_id=? AND namespace=? AND owner=?",
                        (time.time() + SUMMARY_RETRY_SECONDS, thread_id, namespace, owner),
                    )
                    return False
                latest = self._summary_row(conn, thread_id, namespace)
                if latest["version"] != current["version"]:
                    conn.execute("DELETE FROM memory_summary_tasks WHERE thread_id=? AND namespace=? AND owner=?",
                                 (thread_id, namespace, owner))
                    return False
                conn.execute(
                    """
                    INSERT INTO memory_summaries
                      (thread_id, namespace, summary_json, summarized_through_event_id,
                       version, token_estimate, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(thread_id, namespace) DO UPDATE SET
                      summary_json=excluded.summary_json,
                      summarized_through_event_id=excluded.summarized_through_event_id,
                      version=excluded.version,
                      token_estimate=excluded.token_estimate,
                      updated_at=excluded.updated_at
                    """,
                    (
                        thread_id,
                        namespace,
                        encoded,
                        last_event_id,
                        current["version"] + 1,
                        estimate_tokens(encoded),
                        _now(),
                    ),
                )
                conn.execute("DELETE FROM memory_summary_tasks WHERE thread_id=? AND namespace=? AND owner=?",
                             (thread_id, namespace, owner))
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return True

    @staticmethod
    def _event_for_prompt(event: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": event["id"],
            "kind": event["event_kind"],
            "role": event["role"],
            "content": (event["content"] or "")[:4000],
            "occurred_at": event["occurred_at"],
        }

    @staticmethod
    def _llm_summarize(payload: Dict[str, Any], max_tokens: int) -> Optional[Dict[str, Any]]:
        from .nodes._llm import invoke_memory_summary

        result = invoke_memory_summary(payload, max_tokens=max_tokens)
        if not result.get("ok"):
            return None
        data = result.get("data")
        return data if isinstance(data, dict) else None

    def render_context(self, thread_id: str, namespace: str) -> tuple[str, str]:
        """Return prompt memory and bounded entity hints for RAG."""
        if not self.enabled or not thread_id:
            return "", ""
        if namespace in EXPERT_NAMESPACES:
            self.compact_if_needed(thread_id, namespaces=(namespace,))
        with self._connect() as conn:
            shared = self._summary_row(conn, thread_id, SHARED_SUMMARY_NAMESPACE)
            role = self._summary_row(conn, thread_id, namespace)
            # Each stream has its own cursor. Failed compaction must retain
            # unsummarized facts and constraints even outside the normal window.
            events = conn.execute(
                """
                SELECT * FROM memory_events
                WHERE thread_id=? AND
                  ((namespace=? AND id>?) OR (namespace=? AND id>?))
                ORDER BY id
                """,
                (thread_id, SHARED_NAMESPACE, shared['through'], namespace, role['through']),
            ).fetchall()

        lines = [MEMORY_INSTRUCTIONS]
        if shared["summary"] != SHARED_SUMMARY_DEFAULT:
            lines.append("共享事实摘要:\n" + json.dumps(shared["summary"], ensure_ascii=False))
        if role["summary"] != ROLE_SUMMARY_DEFAULT:
            lines.append(f"{namespace} 角色摘要:\n" + json.dumps(role["summary"], ensure_ascii=False))
        if events:
            lines.append("最近会话窗口:")
            for event in events:
                lines.append(
                    f"[{event['id']}] {event['occurred_at']} {event['event_kind']} "
                    f"({event['role']}):\n{(event['content'] or '')[:4000]}"
                )
        context = "\n\n".join(lines) if len(lines) > 1 else ""
        hints = self._rag_hints(shared["summary"])
        return context, hints

    @staticmethod
    def _rag_hints(summary: Dict[str, Any]) -> str:
        if not summary:
            return ""
        picked = {
            "orders": summary.get("orders") or [],
            "products": summary.get("products") or [],
            "unresolved_items": summary.get("unresolved_items") or [],
            "last_customer_goal": summary.get("last_customer_goal") or "",
        }
        if not any(picked.values()):
            return ""
        return json.dumps(picked, ensure_ascii=False)[:1500]

    def purge_inactive(self) -> int:
        if not self.enabled:
            return 0
        cutoff = (datetime.now() - timedelta(days=self.retention_days)).strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT thread_id FROM memory_threads WHERE last_active_at < ?",
                (cutoff,),
            ).fetchall()
            thread_ids = [str(row["thread_id"]) for row in rows]
            for thread_id in thread_ids:
                conn.execute("DELETE FROM memory_summary_tasks WHERE thread_id=?", (thread_id,))
                conn.execute("DELETE FROM memory_summaries WHERE thread_id=?", (thread_id,))
                conn.execute("DELETE FROM memory_events WHERE thread_id=?", (thread_id,))
                conn.execute("DELETE FROM memory_threads WHERE thread_id=?", (thread_id,))
        self._purge_checkpoints(thread_ids)
        return len(thread_ids)

    def _purge_checkpoints(self, thread_ids: list[str]) -> None:
        """Remove expired LangGraph runtime state from its SQLite database."""
        if not thread_ids:
            return
        checkpoint_path = Path(self.checkpoint_path)
        if str(checkpoint_path) == ":memory:" or not checkpoint_path.exists():
            return
        with sqlite3.connect(str(checkpoint_path), timeout=30.0) as conn:
            for table in ("checkpoint_writes", "checkpoints"):
                exists = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone()
                if not exists:
                    continue
                for thread_id in thread_ids:
                    conn.execute(f"DELETE FROM {table} WHERE thread_id=?", (thread_id,))


_manager: Optional[MemoryManager] = None
_manager_lock = threading.Lock()


def get_memory_manager() -> MemoryManager:
    global _manager
    if _manager is None:
        with _manager_lock:
            if _manager is None:
                _manager = MemoryManager()
    return _manager


def prepare_for_run(
    business_db: sqlite3.Connection,
    *,
    conversation_id: str,
    email: str,
    message_id: str,
    subject: str,
    body_text: str,
) -> str:
    manager = get_memory_manager()
    ensure_business_schema(business_db)
    thread_id = manager.bootstrap_if_needed(business_db, conversation_id, email)
    if manager.enabled:
        enqueue_outbox(
            business_db,
            conversation_id=conversation_id,
            event_key=f"email:{message_id}:customer_message",
            namespace=SHARED_NAMESPACE,
            event_kind="customer_message",
            role="customer",
            content=f"主题: {subject or ''}\n{body_text or ''}".strip(),
            metadata={"source": "run", "message_id": message_id},
        )
        business_db.commit()
        manager.process_outbox(business_db, conversation_id)
    return thread_id

