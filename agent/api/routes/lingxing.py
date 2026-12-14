# agent/api/routes/lingxing.py
# Lingxing 订单代理: Python → Node (3000) → Lingxing API
# 避免 Python 端直接接 Lingxing (用 Node 现有封装)

import httpx
from urllib.parse import quote
from fastapi import APIRouter, HTTPException
from app.config import get_settings

router = APIRouter()


@router.get('/lingxing/order/{order_id}')
async def lingxing_order(order_id: str):
    """Lingxing 订单查询 (代理到 Node :3000/api/lingxing/order/*)"""
    settings = get_settings()
    proxy = settings.lingxing_proxy_url.rstrip('/')
    url = f'{proxy}/{quote(order_id, safe="")}'

    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(url)
        if resp.status_code >= 400:
            raise HTTPException(status_code=resp.status_code,
                                detail=f'lingxing_proxy_error:{resp.text[:200]}')
        return resp.json()
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail='lingxing_proxy_timeout')
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f'lingxing_proxy_unavailable:{e}')
