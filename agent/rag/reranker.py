# agent/rag/reranker.py
# bge-reranker-v2-m3 cross-encoder reranker (用 transformers AutoModelForSequenceClassification 直加载)
# 输入 (query, [doc1, doc2, ...]) → [(idx, score), ...] 按 score 降序

import os
import hashlib
from typing import List, Tuple
import numpy as np
import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer
from ..app.config import get_settings
from .telemetry import rag_step


def _find_local_snapshot(model_name: str, cache_dir: str) -> str:
    """BAAI/bge-reranker-v2-m3 → ./models/models--BAAI--bge-reranker-v2-m3/snapshots/<hash>/"""
    repo_dir = os.path.join(cache_dir, f"models--{model_name.replace('/', '--')}")
    snapshots_dir = os.path.join(repo_dir, 'snapshots')
    if not os.path.isdir(snapshots_dir):
        raise FileNotFoundError(f'No snapshot for {model_name} in {snapshots_dir}')
    subs = [os.path.join(snapshots_dir, d) for d in os.listdir(snapshots_dir)
            if os.path.isdir(os.path.join(snapshots_dir, d))]
    if not subs:
        raise FileNotFoundError(f'No snapshot dirs in {snapshots_dir}')
    return subs[0]


class BGEReranker:
    """bge-reranker-v2-m3 cross-encoder. 慢, 但准."""

    _instance = None

    def __init__(self):
        s = get_settings()
        os.environ['HF_HOME'] = s.bge_cache_dir
        os.environ['SENTENCE_TRANSFORMERS_HOME'] = s.bge_cache_dir
        os.environ['TRANSFORMERS_CACHE'] = s.bge_cache_dir
        os.environ['HF_HUB_CACHE'] = s.bge_cache_dir
        os.environ['HF_HUB_DISABLE_XET'] = '1'
        os.environ['HF_HUB_OFFLINE'] = '1'
        os.makedirs(s.bge_cache_dir, exist_ok=True)
        # 找本地 snapshot
        local_path = _find_local_snapshot(s.bge_reranker_name, s.bge_cache_dir)
        print(f'[reranker] Loading {s.bge_reranker_name} from {local_path}', flush=True)
        self.tokenizer = AutoTokenizer.from_pretrained(local_path)
        if os.name=='nt':
            from .local_model_loader import load_local_reranker
            print('[reranker] Reading local weights (pread, no memory mapping)',flush=True)
            self.model=load_local_reranker(local_path,AutoModelForSequenceClassification)
        else:
            self.model = AutoModelForSequenceClassification.from_pretrained(
                local_path,
                dtype=torch.float32,
            )
        self.device = torch.device(s.effective_bge_reranker_device)
        self.model = self.model.to(self.device)
        self.model.eval()
        print(f'[reranker] Ready on {self.device}',flush=True)

    @classmethod
    def instance(cls) -> 'BGEReranker':
        if cls._instance is None:
            settings = get_settings()
            with rag_step('reranker_model_load', {'reranker_model': settings.bge_reranker_name,
                          'device': settings.effective_bge_reranker_device}, timing_field='model_load_duration_ms'):
                cls._instance = BGEReranker()
        return cls._instance

    @torch.no_grad()
    def _score_batch(self, pairs: List[List[str]], max_length: int = 512) -> np.ndarray:
        """pairs: [[q, d1], [q, d2], ...] → sigmoid 后的 scores [0, 1]"""
        enc = self.tokenizer(
            [p[0] for p in pairs],
            [p[1] for p in pairs],
            padding=True,
            truncation=True,
            max_length=max_length,
            return_tensors='pt',
        )
        enc = {k: v.to(self.device) for k, v in enc.items()}
        out = self.model(**enc)
        # bge-reranker 输出单个 logit, sigmoid → [0, 1]
        logits = out.logits.squeeze(-1)  # (B,)
        scores = torch.sigmoid(logits)
        return scores.cpu().numpy()

    def rerank(self, query: str, docs: List[str], top_k: int = None, batch_size: int = 8) -> List[Tuple[int, float]]:
        """
        返回 [(原始 idx, score), ...] 按 score 降序
        """
        if not docs:
            return []
        from .request_runtime import score_cache,count
        cache=score_cache();values={};missing={}
        model_key=(id(getattr(self,'model',self)),str(getattr(self,'device','unknown')),512,batch_size)
        query_key=hashlib.sha256(query.encode()).digest()
        keys=[(model_key,query_key,hashlib.sha256(doc.encode()).digest()) for doc in docs]
        count('rerank_requested_pairs',len(keys))
        for key,doc in zip(keys,docs):
            if key in cache:values[key]=cache[key];count('rerank_cache_hits')
            elif key in missing:count('rerank_cache_hits')
            else:missing[key]=[query,doc]
        pending=list(missing)
        for i in range(0,len(pending),batch_size):
            batch_keys=pending[i:i+batch_size]
            batch_scores=self._score_batch([missing[key] for key in batch_keys]).tolist()
            count('rerank_scored_pairs',len(batch_keys))
            for key,score in zip(batch_keys,batch_scores):
                values[key]=score
                if len(cache)<2048:cache[key]=score
        scores=[values[key] for key in keys]
        ranked = sorted(enumerate(scores), key=lambda x: -x[1])
        if top_k:
            ranked = ranked[:top_k]
        return ranked


def get_reranker() -> BGEReranker:
    from .request_runtime import release_local_models
    release_local_models()
    return BGEReranker.instance()
