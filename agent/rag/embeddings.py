# agent/rag/embeddings.py
# bge-m3 dense embedding 客户端 (用 transformers AutoModel 直加载, 绕过 FlagEmbedding 的 snapshot_download)
# FlagEmbedding 内部要拉 imgs/.DS_Store 等, 国内 mirror 不支持. 这里手写 encode.
# 输入: 文本列表 → 输出: 1024 维 dense 向量列表
# CPU 跑, Mac 可改 device='mps'

import os
from typing import Dict, List, Union
import numpy as np
import torch
from transformers import AutoModel, AutoTokenizer
from ..app.config import get_settings
from .telemetry import rag_step


# Persisted in retrieval-evaluation reports. Bump this whenever grouping,
# truncation, pooling, or normalization changes require a vector rebuild.
EMBEDDING_STRATEGY_VERSION = 'bge-m3-cls-normalized-token-buckets-v2'


# 找本地 snapshot 路径
def _find_local_snapshot(model_name: str, cache_dir: str) -> str:
    """BAAI/bge-m3 → ./models/models--BAAI--bge-m3/snapshots/<hash>/"""
    repo_dir = os.path.join(cache_dir, f"models--{model_name.replace('/', '--')}")
    snapshots_dir = os.path.join(repo_dir, 'snapshots')
    if not os.path.isdir(snapshots_dir):
        raise FileNotFoundError(f'No snapshot for {model_name} in {snapshots_dir}')
    subs = [os.path.join(snapshots_dir, d) for d in os.listdir(snapshots_dir)
            if os.path.isdir(os.path.join(snapshots_dir, d))]
    if not subs:
        raise FileNotFoundError(f'No snapshot dirs in {snapshots_dir}')
    return subs[0]


class BGEEmbeddings:
    """bge-m3 dense embedding, 1024 维. CLS + 归一化"""

    _instance = None

    def __init__(self):
        s = get_settings()
        # 强制设置 HF 缓存
        os.environ['HF_HOME'] = s.bge_cache_dir
        os.environ['SENTENCE_TRANSFORMERS_HOME'] = s.bge_cache_dir
        os.environ['TRANSFORMERS_CACHE'] = s.bge_cache_dir
        os.environ['HF_HUB_CACHE'] = s.bge_cache_dir
        os.environ['HF_HUB_DISABLE_XET'] = '1'
        os.environ['HF_HUB_OFFLINE'] = '1'  # 强制 offline, 不再尝试 snapshot_download
        os.makedirs(s.bge_cache_dir, exist_ok=True)
        # 找本地 snapshot 路径
        local_path = _find_local_snapshot(s.bge_model_name, s.bge_cache_dir)
        print(f'[embeddings] Loading {s.bge_model_name} from {local_path}', flush=True)
        self.tokenizer = AutoTokenizer.from_pretrained(local_path)
        self.model = AutoModel.from_pretrained(
            local_path,
            dtype=torch.float32,  # CPU fp16 慢
        )
        self.device = torch.device(s.bge_device)  # 'cpu' / 'cuda' / 'mps'
        self.model = self.model.to(self.device)
        self.model.eval()
        self.dim = s.milvus_dim  # 1024

    @classmethod
    def instance(cls) -> 'BGEEmbeddings':
        if cls._instance is None:
            settings = get_settings()
            with rag_step('embedding_model_load', {'embedding_model': settings.bge_model_name,
                          'device': settings.bge_device}, timing_field='model_load_duration_ms'):
                cls._instance = BGEEmbeddings()
        return cls._instance

    @torch.no_grad()
    def _encode_batch(self, texts: List[str], max_length: int = 512) -> np.ndarray:
        """bge-m3 官方: CLS token 嵌入 + 归一化"""
        enc = self.tokenizer(
            texts,
            padding=True,
            truncation=True,
            max_length=max_length,
            return_tensors='pt',
        )
        enc = {k: v.to(self.device) for k, v in enc.items()}
        out = self.model(**enc)
        # bge-m3 dense: 取 [CLS] hidden state
        cls_emb = out.last_hidden_state[:, 0]  # (B, 1024)
        # 归一化 (cosine sim 用)
        cls_emb = torch.nn.functional.normalize(cls_emb, p=2, dim=1)
        return cls_emb.cpu().numpy()

    def embed(self, texts: Union[str, List[str]], batch_size: int = 12,
              max_length: int = 512) -> List[List[float]]:
        """单条或多条 → dense 向量列表. bge-m3 输入 ≤ 8192 tokens

        v0.9 阶段 4.5: 加 max_length 参数 (子块很短, 用 64 能快 4x)
        """
        if isinstance(texts, str):
            texts = [texts]
        vecs = []
        for i in range(0, len(texts), batch_size):
            batch = texts[i:i + batch_size]
            arr = self._encode_batch(batch, max_length=max_length)
            vecs.append(arr)
        return np.concatenate(vecs, axis=0).tolist()

    def embed_grouped(self, texts: List[str], batch_size: int = 32,
                      child_max_length: int = 64, parent_max_length: int = 512) -> List[List[float]]:
        """按真实 token 数分组，且绝不把长文本误送进短文本编码。

        旧实现用字符长度相对批次中位数判断“短文本”，导致一批邮件中的
        500-1000 字 chunk 也常被截到 64 tokens。这里先用 tokenizer 计算长度；
        只有本来就能完整放入 ``child_max_length`` 的文本才走短批次。
        """
        if not texts:
            return []
        encoded = self.tokenizer(
            texts,
            add_special_tokens=True,
            truncation=False,
            padding=False,
            return_length=True,
        )
        token_lengths = encoded['length']
        # Bucket by an upper bound that can hold the complete text. This avoids
        # padding 65-token emails to the same batch width as 500-token emails,
        # while preserving the exact no-truncation guarantee up to 512 tokens.
        limits = sorted({
            child_max_length,
            min(parent_max_length, 128),
            min(parent_max_length, 256),
            parent_max_length,
        })
        buckets: Dict[int, List[int]] = {limit: [] for limit in limits}
        for index, length in enumerate(token_lengths):
            limit = next((value for value in limits if length <= value), parent_max_length)
            buckets[limit].append(index)

        result: List[List[float]] = [None] * len(texts)  # type: ignore
        for limit in limits:
            indices = buckets[limit]
            if not indices:
                continue
            sub = [texts[i] for i in indices]
            if limit <= 128:
                current_batch_size = batch_size
            elif limit <= 256:
                current_batch_size = max(8, batch_size // 2)
            else:
                current_batch_size = max(4, batch_size // 4)
            vecs = self.embed(sub, batch_size=current_batch_size, max_length=limit)
            for i, v in zip(indices, vecs):
                result[i] = v
        return result  # type: ignore

    def dim_check(self) -> int:
        return self.dim


def get_embedder() -> BGEEmbeddings:
    if str(get_settings().bge_device).startswith('cuda'):
        from .request_runtime import release_local_models
        release_local_models()
    return BGEEmbeddings.instance()
