# agent/rag/__init__.py
# RAG module: bge-m3 + bge-reranker-v2-m3 + Milvus (向量) + PostgreSQL (metadata)
# 配置在 app.config.Settings (rag_enabled, milvus_*, bge_*, postgres_*)
# 启动: docker compose up -d (起 Milvus + PostgreSQL), 然后跑 ingest

"""RAG public API with lazy imports.

Chunking is useful without the heavyweight embedding/vector dependencies.
Keep those imports lazy so ``from agent.rag.chunker import ...`` can be used
for local document inspection even when numpy/torch/Milvus are not installed.
"""

__all__ = [
    'get_embedder', 'BGEEmbeddings',
    'get_reranker', 'BGEReranker',
    'get_store', 'MilvusStore',
    'get_pg_store', 'PgStore', 'init_schema',
    'chunk_markdown', 'chunk_faq_file', 'chunk_email', 'chunk_emails_from_db',
    'retrieve', 'format_context', 'maybe_rag_context',
    'bm25_search', 'rrf_fusion',
]

_LAZY_IMPORTS = {
    'get_embedder': ('.embeddings', 'get_embedder'),
    'BGEEmbeddings': ('.embeddings', 'BGEEmbeddings'),
    'get_reranker': ('.reranker', 'get_reranker'),
    'BGEReranker': ('.reranker', 'BGEReranker'),
    'get_store': ('.vector_store', 'get_store'),
    'MilvusStore': ('.vector_store', 'MilvusStore'),
    'get_pg_store': ('.pg_store', 'get_pg_store'),
    'PgStore': ('.pg_store', 'PgStore'),
    'init_schema': ('.pg_store', 'init_schema'),
    'chunk_markdown': ('.chunker', 'chunk_markdown'),
    'chunk_faq_file': ('.chunker', 'chunk_faq_file'),
    'chunk_email': ('.chunker', 'chunk_email'),
    'chunk_emails_from_db': ('.chunker', 'chunk_emails_from_db'),
    'retrieve': ('.retriever', 'retrieve'),
    'format_context': ('.retriever', 'format_context'),
    'maybe_rag_context': ('.retriever', 'maybe_rag_context'),
    'bm25_search': ('.bm25', 'bm25_search'),
    'rrf_fusion': ('.bm25', 'rrf_fusion'),
}


def __getattr__(name):
    """Load a public symbol only when it is actually requested."""
    import importlib

    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
    module_name, attr_name = target
    value = getattr(importlib.import_module(module_name, __name__), attr_name)
    globals()[name] = value
    return value
