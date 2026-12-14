# agent/app/config.py
# pydantic-settings 读 .env, 提供全局 Settings 单例
# KD-9: 默认 OpenAI embedding, bge-m3 通过 .env 切换

from pathlib import Path
from typing import Literal
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# .env 查找顺序: agent/.env (本地优先) → 仓库根 .env (../.env)
# 仓库根的 .env 是当前项目实际在用的那个 (含 LANGFUSE_* / OPENAI_* 等).
_AGENT_DIR = Path(__file__).resolve().parent.parent          # .../agent
_REPO_ROOT = _AGENT_DIR.parent                               # .../  (repo root)
_ENV_FILES = [str(_AGENT_DIR / '.env'), str(_REPO_ROOT / '.env')]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILES,
        env_file_encoding='utf-8',
        case_sensitive=False,
        extra='ignore'
    )

    # 基础
    agent_host: str = '0.0.0.0'
    agent_port: int = 8000
    log_level: str = 'INFO'

    # DB
    db_path: str = '../Agent/after-service.db'
    checkpoint_db_path: str = '../Agent/agent_checkpoints.db'

    # Multi-agent conversation memory
    memory_enabled: bool = True
    # Durable summaries/events live in PostgreSQL.  SQLite is retained as a
    # test/development fallback; LangGraph checkpoints have their own SQLite DB.
    mail_context_mode: Literal['off', 'observe', 'enforce'] = 'off'
    # Client request ceiling for scoped replies; the endpoint may enforce a smaller window.
    reply_request_budget: int = Field(default=16384, ge=1024)
    memory_store: Literal['postgres', 'sqlite'] = 'postgres'
    memory_sqlite_path: str = ''

    @field_validator('memory_sqlite_path')
    @classmethod
    def resolve_memory_sqlite_path(cls, value: str) -> str:
        if not value or value == ':memory:':
            return value
        p = Path(value).expanduser()
        return str(p if p.is_absolute() else (_REPO_ROOT / p).resolve())
    memory_recent_turns: int = 6
    memory_summary_trigger_turns: int = 8
    memory_summary_token_threshold: int = 6000
    memory_summary_max_tokens: int = 1200
    memory_retention_days: int = 180

    # LLM
    openai_api_key: str = 'sk-placeholder'
    openai_base_url: str = 'https://api.openai.com/v1'
    openai_model: str = 'gpt-4.1-mini'
    openai_embedding_model: str = 'text-embedding-3-small'
    # Classification only. Query rewriting and reply models keep ai_config.
    intent_local_enabled: bool = False
    intent_local_base_url: str = 'http://127.0.0.1:11434'
    intent_local_model: str = 'qwen3.5:9b-q4_K_M'
    intent_local_compact_model: str = ''
    intent_local_num_ctx: int = Field(default=8192, ge=2048, le=32768)
    intent_local_timeout_seconds: float = Field(default=60, gt=0, le=180)
    intent_local_keep_alive: int = 0  # Unload after classification to share GPU with BGE.

    # Lingxing 代理
    lingxing_proxy_url: str = 'http://localhost:3000/api/lingxing/order'
    order_item_sync_enabled: bool = True
    order_item_sync_base_url: str = 'http://127.0.0.1:3000/api/conversations'
    order_item_sync_timeout_seconds: float = 25.0

    # 飞书
    feishu_webhook_url: str = ''
    admin_email: str = 'contact-01@example.invalid'
    agent_smtp_mailbox: str = ''

    # RAG
    # Shadow records stage proposals and retains legacy routing by default.
    service_flow_mode: Literal['legacy', 'shadow', 'enforce'] = 'shadow'
    service_business_rules_enabled: bool = False  # Opt-in P0/P1; does not switch service or RAG mode.
    service_fault_rag_enabled: bool = False  # Technical fault replies use RAG, never SQL/hardcoded steps.
    service_fault_slot_pilot_enabled: bool = False
    service_run_budget_seconds: float = 20.0
    rag_enabled: bool = False
    rag_product_archive_enabled: bool = True
    rag_query_rewrite_enabled: bool = True  # Grounded bilingual query rewrites; failure keeps original query.
    rag_max_retrieval_rounds: int = Field(default=6, ge=1, le=12)
    rag_source_thresholds: dict[str, float] = Field(default_factory=lambda: {
        'templates': .5, 'issues': .5, 'products': .5, 'general': .5, 'manuals': .5})

    @field_validator('rag_source_thresholds')
    @classmethod
    def validate_rag_source_thresholds(cls,value):
        if any(not .5<=score<=1.0 for score in value.values()):
            raise ValueError('Source thresholds require calibration before lowering below the current .5 baseline')
        return value
    service_scope_manifest_path: str = ''  # Explicit opt-in; sandbox sets it without changing .env.
    service_template_manifest_path: str = ''  # Pending-template preview; explicit opt-in only.
    service_approved_light_template_manifest_path: str = ''  # Isolated approved-template test index.
    service_product_policy_manifest_path: str = ''  # Isolated approved product-handling retrieval test.
    service_product_policy_mode: Literal['sql','rag_test'] = 'sql'
    single_zone_template_manifest_path: str = ''  # Reference-only lookup for the single-zone fault route.
    service_manual_catalog_path: str = ''  # Optional read-only catalog for isolated draft runs.
    # Product documentation/catalog first; historical email is fallback only.
    # Kept opt-in until mixed-source evaluation is expanded beyond the current set.
    rag_authoritative_source_pool_enabled: bool = False
    rag_embedding_provider: Literal['openai', 'bge-m3'] = 'bge-m3'
    rag_vectorstore: Literal['milvus', 'chroma', 'pgvector', 'faiss'] = 'milvus'
    rag_persist_directory: str = '../Agent/milvus_data'
    bge_model_name: str = 'BAAI/bge-m3'
    bge_reranker_name: str = 'BAAI/bge-reranker-v2-m3'
    bge_device: str = 'cpu'  # Windows 没 mps, 强制 cpu; Mac 可改 'mps'
    bge_reranker_device: str | None = None

    @property
    def effective_bge_reranker_device(self) -> str:
        return self.bge_reranker_device or self.bge_device
    bge_endpoint: str = ''
    bge_cache_dir: str = '../Agent/models'  # 模型权重本地缓存, 避免每次重下
    @field_validator('db_path', 'checkpoint_db_path', 'bge_cache_dir', 'rag_persist_directory')
    @classmethod
    def resolve_project_path(cls, value: str) -> str:
        # Relative paths always start at the repository root, even from agent/.
        p = Path(value).expanduser()
        return str(p if p.is_absolute() else (_REPO_ROOT / p).resolve())

    # Milvus
    milvus_host: str = '127.0.0.1'
    milvus_port: int = 19530
    milvus_collection: str = 'after_service_kb'
    milvus_dim: int = 1024  # bge-m3 dense 向量维度
    milvus_top_k: int = 20  # 召回 top-K, rerank 前
    milvus_nprobe: int = 32  # IVF_FLAT 搜索簇数；由离线召回/延迟评测校准
    rag_rerank_top_k: int = 5  # rerank 后取 top-K

    # PostgreSQL (RAG metadata)
    postgres_host: str = '127.0.0.1'
    postgres_port: int = 5432
    postgres_db: str = 'rag'
    postgres_user: str = 'rag'
    postgres_password: str = 'ragpass'

    # Scheduler
    scheduler_enabled: bool = True
    scheduler_interval_hours: int = 6

    # Langfuse (demo observability)
    langfuse_enabled: bool = False
    langfuse_host: str = 'http://localhost:3001'
    langfuse_public_key: str = 'pk-lf-23557231-8371-4915-96df-2446fef79f19'
    langfuse_secret_key: str = ''


_settings: Settings | None = None


def get_settings() -> Settings:
    """单例"""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
