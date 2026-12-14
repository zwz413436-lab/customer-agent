# agent/rag/vector_store.py
# Milvus 客户端 (pymilvus 3.x)
# 单 collection: after_service_kb
# fields: id (auto), vector (1024d), text, source, doc_id, chunk_idx, metadata (JSON)
# 检索: vector ANN search, top_k=20

import json
import os
from time import monotonic
from typing import List, Dict, Any, Optional
from pymilvus import (
    MilvusClient, DataType, connections, FieldSchema, CollectionSchema, Collection, utility
)
from ..app.config import get_settings
from .telemetry import rag_step


# ============ Schema 常量 ============
# v0.6.1: 3 扩展字段拆到顶层 (因为 metadata VARCHAR 字段不支持 JSON 路径过滤)
# spec v0.6 原计划放 metadata JSON 失败, 改用顶层字段
FIELDS = ['id', 'vector', 'text', 'source', 'doc_id', 'chunk_idx', 'metadata', 'created_at',
          'is_active', 'quality_flag', 'problem_category_code']
PRIMARY = 'id'
VECTOR_FIELD = 'vector'
TEXT_FIELD = 'text'
_index_types = {}


def probe_index_type(host, port, collection):
    """Warm the telemetry cache before the service accepts business requests."""
    key = (host, port, collection)
    deadline = monotonic() + 1.0
    client = MilvusClient(uri=f'tcp://{host}:{port}', timeout=1, dedicated=True)
    try:
        for name in client.list_indexes(collection, timeout=max(.001, deadline - monotonic())):
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            index = client.describe_index(collection, name, timeout=remaining)
            if index.get('field_name') == VECTOR_FIELD:
                _index_types[key] = index.get('index_type') or 'unknown'
                break
    finally:
        client.close()


def _build_schema(dim: int) -> CollectionSchema:
    """schema: id auto, vector FLOAT[dim], text VARCHAR(65535), source VARCHAR(64),
    doc_id VARCHAR(128), chunk_idx INT, metadata VARCHAR(2048) JSON 字符串, created_at VARCHAR(32),
    is_active BOOL, quality_flag VARCHAR(16), problem_category_code VARCHAR(64)"""
    fields = [
        FieldSchema(name='id', dtype=DataType.INT64, is_primary=True, auto_id=True),
        FieldSchema(name='vector', dtype=DataType.FLOAT_VECTOR, dim=dim),
        FieldSchema(name='text', dtype=DataType.VARCHAR, max_length=8192),
        FieldSchema(name='source', dtype=DataType.VARCHAR, max_length=64),  # 'faq' / 'email'
        FieldSchema(name='doc_id', dtype=DataType.VARCHAR, max_length=128),
        FieldSchema(name='chunk_idx', dtype=DataType.INT64),
        FieldSchema(name='metadata', dtype=DataType.VARCHAR, max_length=2048),  # JSON 字符串 (保留, 调试用)
        FieldSchema(name='created_at', dtype=DataType.VARCHAR, max_length=32),
        FieldSchema(name='is_active', dtype=DataType.BOOL, default_value=True),             # v0.6.1 新增顶层字段
        FieldSchema(name='quality_flag', dtype=DataType.VARCHAR, max_length=16, default_value='ok'),
        FieldSchema(name='problem_category_code', dtype=DataType.VARCHAR, max_length=64),
    ]
    return CollectionSchema(fields=fields, description='after-service KB', enable_dynamic_field=False)


class MilvusStore:
    """Milvus 客户端 wrapper"""

    _index_key = None
    _collection_load_status = 'unknown'

    def __init__(self, host: str = None, port: int = None, name: str = None, dim: int = None,
                 nprobe: int = None):
        s = get_settings()
        self.host = host or s.milvus_host
        self.port = port or s.milvus_port
        self.name = name or s.milvus_collection
        self._index_key = (self.host, self.port, self.name)
        self.dim = dim or s.milvus_dim
        self.nprobe = nprobe or s.milvus_nprobe
        with rag_step('milvus_setup', {'collection_name': self.name}) as metrics:
            self.client = MilvusClient(uri=f'tcp://{self.host}:{self.port}')
            self._ensure_collection()
            self._collection_load_status = 'loaded'
            metrics['collection_load_status'] = self._collection_load_status

    def _ensure_collection(self):
        if self.client.has_collection(self.name):
            self.client.load_collection(self.name)  # v0.6.1: 重建/重启后确保 load 到内存
            return
        # pymilvus 3.x 用 client.create_collection(schema=...)
        schema = _build_schema(self.dim)
        self.client.create_collection(
            collection_name=self.name,
            schema=schema,
        )
        # 建索引 (IVF_FLAT 适合 < 100万, HNSW 更准但慢)
        index_params = self.client.prepare_index_params()
        index_params.add_index(
            field_name='vector',
            index_type='IVF_FLAT',
            metric_type='IP',  # inner product, bge-m3 训练目标就是 IP
            params={'nlist': 128},
        )
        self.client.create_index(self.name, index_params)
        self.client.load_collection(self.name)  # v0.6.1: 新建后立即 load

    def health(self) -> bool:
        try:
            return self.client.has_collection(self.name)
        except Exception:
            return False

    def upsert(self, rows: List[Dict[str, Any]]):
        """
        rows: 每行 {vector, text, source, doc_id, chunk_idx, metadata (dict), created_at}
        """
        if not rows:
            return
        # metadata dict → JSON 字符串
        for r in rows:
            if isinstance(r.get('metadata'), dict):
                r['metadata'] = json.dumps(r['metadata'], ensure_ascii=False)
        self.client.insert(collection_name=self.name, data=rows)

    def search(self, vector: List[float], top_k: int = 20, filter: Optional[str] = None, *, consistency_level=None) -> List[Dict[str, Any]]:
        """单向量检索 → [{id, text, source, doc_id, chunk_idx, metadata, is_active, quality_flag, problem_category_code, distance}]

        Args:
            vector: 查询向量
            top_k: 召回数量
            filter: Milvus 过滤表达式 (顶层字段, 不是 JSON 路径)。
                    v0.6.1: 字段已拆到顶层, 写法:
                        'is_active == true'
                        'problem_category_code == "high_voltage.material"'
                        'is_active == true and quality_flag == "ok"'
                    None 表示不过滤
        """
        with rag_step('milvus_search', {'collection_name': self.name, 'top_k': top_k,
                      'index_type': _index_types.get(self._index_key, 'unknown'),
                      'collection_load_status': self._collection_load_status,
                      'has_filter': bool(filter)}, timing_field='search_duration_ms') as metrics:
            res = self.client.search(
                collection_name=self.name,
                data=[vector],
                limit=top_k,
                filter=filter,
                search_params={'metric_type': 'IP', 'params': {'nprobe': self.nprobe}},
                output_fields=['text', 'source', 'doc_id', 'chunk_idx', 'metadata',
                               'is_active', 'quality_flag', 'problem_category_code'],
                **({'consistency_level': consistency_level} if consistency_level else {}),
            )
            metrics['actual_candidate_count'] = len(res[0]) if res else 0
        if not res:
            return []
        hits = []
        for hit in res[0]:
            row = {
                'id': hit['id'],
                'distance': hit['distance'],
                'text': hit['entity'].get('text', ''),
                'source': hit['entity'].get('source', ''),
                'doc_id': hit['entity'].get('doc_id', ''),
                'chunk_idx': hit['entity'].get('chunk_idx', 0),
                'metadata': hit['entity'].get('metadata', '{}'),
                'is_active': hit['entity'].get('is_active', True),
                'quality_flag': hit['entity'].get('quality_flag', 'ok'),
                'problem_category_code': hit['entity'].get('problem_category_code', '') or '',
            }
            hits.append(row)
        return hits

    def drop(self):
        if self.client.has_collection(self.name):
            self.client.drop_collection(self.name)

    def delete_source(self, source: str):
        """Delete all vectors belonging to one source without touching others."""
        if self.client.has_collection(self.name):
            self.client.delete(collection_name=self.name, filter=f'source == "{source}"')

    def count(self) -> int:
        if not self.client.has_collection(self.name):
            return 0
        return self.client.get_collection_stats(self.name)['row_count']


# ============ 单例 ============
_store: Optional[MilvusStore] = None


def get_store() -> MilvusStore:
    global _store
    if _store is None:
        _store = MilvusStore()
    return _store
