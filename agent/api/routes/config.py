# agent/api/routes/config.py
# POST /config: 改 ai_config (webhook / 阈值 / 4 prompt 等)
# PATCH 语义: 只改传入的字段, 其它保留

from fastapi import APIRouter, HTTPException
from app.db import get_ai_config, get_db
from api.schemas import ConfigUpdateRequest, SimpleOk

router = APIRouter()


@router.post('/config', response_model=SimpleOk)
async def update_config(body: ConfigUpdateRequest):
    """部分更新 ai_config 表"""
    db = get_db()
    cur = get_ai_config()
    if not cur:
        raise HTTPException(status_code=404, detail='ai_config row not found (id=1)')

    fields_to_update = {}
    for field, value in body.model_dump(exclude_unset=True).items():
        if value is None:
            continue
        fields_to_update[field] = value

    if not fields_to_update:
        return SimpleOk(ok=True, updated=0)

    # 拼 SQL (白名单字段, 防止 SQL 注入)
    allowed = {
        'api_key', 'base_url', 'model', 'system_prompt',
        'intent_prompt', 'refund_prompt', 'return_prompt', 'reply_prompt',
        'feishu_webhook_url', 'agent_confidence_threshold', 'agent_enabled'
    }
    safe_fields = {k: v for k, v in fields_to_update.items() if k in allowed}
    if not safe_fields:
        raise HTTPException(status_code=400, detail='no valid fields to update')

    set_clause = ', '.join(f'{k}=?' for k in safe_fields.keys())
    values = list(safe_fields.values()) + [1]  # WHERE id=1
    db.execute(f'UPDATE ai_config SET {set_clause} WHERE id=?', values)
    db.commit()
    return SimpleOk(ok=True, updated=len(safe_fields))
