"""Authenticated local bridge to legacy after-sales data and its existing Agent.

This adapter never migrates records or mutates the business DB directly.
"""
from contextlib import closing
from pathlib import Path
import secrets
import sqlite3
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

RESOURCES={'products':'product','issues':'product_issue_reference','conversations':'conversations',
           'emails':'emails','order-items':'order_item','suggestions':'agent_suggestions'}


def create_bridge(database,token,agent_url,*,run_request=None):
    path=Path(database).resolve()
    if not path.is_file() or len(token)<20:raise ValueError('bridge_configuration_invalid')
    address=urlsplit(agent_url)
    if address.scheme!='http' or address.hostname not in ('127.0.0.1','localhost'):
        raise ValueError('local_agent_required')
    app=FastAPI(title='Legacy after-sales bridge',docs_url=None,redoc_url=None,openapi_url=None)
    bearer=HTTPBearer(auto_error=False)

    def authenticated(credentials:HTTPAuthorizationCredentials=Depends(bearer)):
        if not credentials or not secrets.compare_digest(credentials.credentials,token):
            raise HTTPException(401,'bridge_authentication_required')

    def connect():
        db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)
        db.row_factory=sqlite3.Row;db.execute('PRAGMA query_only=ON')
        return db

    @app.get('/health')
    def health():return {'ok':True,'mode':'legacy_bridge','direct_database_writes':False}

    @app.get('/v1/status',dependencies=[Depends(authenticated)])
    def status():
        with closing(connect()) as db:
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            counts={name:db.execute('SELECT count(*) FROM '+table).fetchone()[0] for name,table in RESOURCES.items() if table in tables}
        return {'ok':True,'counts':counts,'direct_database_writes':False,'agent_url':agent_url,
                'agent_requires_existing_conversation':True}

    @app.post('/v1/agent/run',dependencies=[Depends(authenticated)])
    def run(body:dict):
        cid=body.get('conversation_id')
        if body.get('confirm_run') is not True or not isinstance(cid,str) or not cid or len(cid)>300:
            raise HTTPException(400,'explicit_run_confirmation_required')
        # This forwards only an ID, not arbitrary SQL, user-controlled URL or mail.
        if run_request is not None:return run_request(cid)
        import httpx
        try:
            response=httpx.post(agent_url.rstrip('/')+'/run',json={'conversation_id':cid},timeout=90,follow_redirects=False)
            response.raise_for_status()
            return response.json()
        except Exception:
            raise HTTPException(502,'legacy_agent_unavailable') from None

    @app.get('/v1/{resource}',dependencies=[Depends(authenticated)])
    def listing(resource:str,limit:int=Query(20,ge=1,le=100),offset:int=Query(0,ge=0),
                conversation_id:str|None=Query(None,max_length=300),sku:str|None=Query(None,max_length=120)):
        table=RESOURCES.get(resource)
        if table is None:raise HTTPException(404,'resource_not_supported')
        with closing(connect()) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                return {'items':[],'total':0,'limit':limit,'offset':offset}
            columns={r[1] for r in db.execute('PRAGMA table_info('+table+')')}
            where=[];values=[]
            for name,value in [('conversation_id',conversation_id),('sku',sku)]:
                if value is not None:
                    if name not in columns:raise HTTPException(400,'unsupported_filter')
                    where.append(name+'=?');values.append(value)
            clause=' WHERE '+' AND '.join(where) if where else ''
            count=db.execute('SELECT count(*) FROM '+table+clause,values).fetchone()[0]
            rows=db.execute('SELECT * FROM '+table+clause+' LIMIT ? OFFSET ?',[*values,limit,offset]).fetchall()
            return {'items':[dict(row) for row in rows],'total':count,'limit':limit,'offset':offset}

    return app
