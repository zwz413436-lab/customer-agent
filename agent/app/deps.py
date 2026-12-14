# agent/app/deps.py
# FastAPI Depends 注入 (db, settings)
# RAG + LLM 工厂函数预留 (KD-9)

from fastapi import Depends
from .config import Settings, get_settings
from .db import get_db
import sqlite3


def get_db_dep() -> sqlite3.Connection:
    """FastAPI route dep: 每请求拿一个 db 连接 (实际是线程单例)"""
    return get_db()


def get_settings_dep() -> Settings:
    return get_settings()


# LLM factory (未来扩展, 现在先 None 避免 import 错)
def get_llm_provider(kind: str):
    """读 .env 选 LLM provider (现在只 OpenAI)"""
    from langchain_openai import ChatOpenAI
    from .db import get_ai_config

    cfg = get_ai_config()
    field_map = {
        'intent': 'intent_prompt',
        'refund': 'refund_prompt',
        'return': 'return_prompt',
        'reply':  'reply_prompt'
    }
    system_prompt = cfg.get(field_map[kind]) or cfg.get('system_prompt', '') or ''
    if not system_prompt:
        raise ValueError(f'empty_prompt:{field_map[kind]}')
    return ChatOpenAI(
        model=cfg.get('model', 'gpt-4.1-mini'),
        temperature=0.2,
        api_key=cfg.get('api_key', ''),
        base_url=cfg.get('base_url', 'https://api.openai.com/v1')
    ).with_config({'system_message': system_prompt})


# RAG factory (KD-9: 预留, 现阶段 stub)
def get_embeddings():
    """读 .env 选 embedding provider"""
    from .config import get_settings
    settings = get_settings()
    if settings.rag_embedding_provider == 'bge-m3':
        from rag.embeddings import BGEM3EmbeddingsImpl
        return BGEM3EmbeddingsImpl(
            model_name=settings.bge_model_name,
            device=settings.bge_device,
            endpoint=settings.bge_endpoint or None
        )
    from langchain_openai import OpenAIEmbeddings
    return OpenAIEmbeddings(
        model=settings.openai_embedding_model,
        api_key=settings.openai_api_key,
        base_url=settings.openai_base_url
    )
