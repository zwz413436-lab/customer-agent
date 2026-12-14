# agent/scripts/migrate.py
# 跑 migrations/*.sql (用 Node 端同一份 SQL)
# 用 staging DB 测试, 不动生产

import sqlite3
import sys
from pathlib import Path

def main():
    if len(sys.argv) < 2:
        print('用法: python migrate.py <DB_PATH>')
        print('  例: python migrate.py ./data/staging.db')
        print('  例: python migrate.py ./data/after-service.db')
        sys.exit(1)

    db_path = sys.argv[1]
    migrations_dir = Path(__file__).resolve().parents[2] / 'server' / 'migrations'

    if not migrations_dir.exists():
        print(f'ERROR: migrations dir not found: {migrations_dir}')
        sys.exit(1)

    sql_files = sorted(migrations_dir.glob('*.sql'))
    if not sql_files:
        print(f'ERROR: no .sql files in {migrations_dir}')
        sys.exit(1)

    conn = sqlite3.connect(db_path)
    conn.execute('PRAGMA journal_mode = WAL;')
    conn.execute('PRAGMA busy_timeout = 5000;')
    conn.row_factory = sqlite3.Row

    for sql_file in sql_files:
        print(f'[migrate] running {sql_file.name}...')
        sql = sql_file.read_text(encoding='utf-8')
        try:
            conn.executescript(sql)
            print(f'[migrate]   {sql_file.name} OK')
        except sqlite3.Error as e:
            print(f'[migrate]   {sql_file.name} FAILED: {e}')
            sys.exit(1)

    # 验证
    print('\n[verify] tables:')
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    for r in rows:
        print(f'  {r["name"]}')

    print('\n[verify] ai_config 7 new fields:')
    info = conn.execute('PRAGMA table_info(ai_config)').fetchall()
    new_fields = ['intent_prompt', 'refund_prompt', 'return_prompt', 'reply_prompt',
                  'feishu_webhook_url', 'agent_confidence_threshold', 'agent_enabled']
    for c in info:
        if c['name'] in new_fields:
            print(f'  ✓ {c["name"]}')

    conn.close()
    print('\n[migrate] DONE')


if __name__ == '__main__':
    main()
