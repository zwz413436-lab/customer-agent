"""Staged drafting instructions implemented from the user's saved review."""
import hashlib
import json
from pathlib import Path


def _step(identity,text,groups):
    return {'id':identity,'text_en':text,'required':True,'completion':{'kind':'all_groups','groups':groups}}


def protocol_steps(record):
    reset=['reset','factory','恢复出厂','重置']
    isolation=['removed','disconnect','移除','断开']
    single=['single light','one light','单灯','一盏灯']
    video=['video','photo','视频','照片']
    if record=='product-issue-power-013':
        return [_step('sensor_isolation','Could you please disconnect the external sensor, connect a single light, and check whether the light stays on in AUTO mode and in both 2H and 4H modes? Please let us know the result in each mode. Thank you for your help.',
            [['sensor','光感'],['disconnect','断开'],['auto','自动'],['2h'],['4h']])]
    if record in ('product-issue-power-012','product-issue-power-022'):
        return [_step('basic_isolation','I am sorry about the trouble. Could you please restore the transformer to its factory settings, disconnect the connected accessories, and connect only a single light? Please let us know whether the issue is still present.',[reset,isolation,single]),
                _step('manual_evidence','Thank you for trying those checks. Could you please disconnect the accessories again, connect a single light and test it in manual mode? A photo or video showing the test and the result would help us identify the cause.',[isolation,single,['manual','手动'],video])]
    if record in ('product-issue-power-014','product-issue-power-015','product-issue-power-017'):
        return [_step('reset_isolation','I am sorry about the trouble. Could you please restore the product to its factory settings and disconnect the connected accessories, then check whether the issue remains? Thank you for your help.',[reset,isolation]),
                _step('issue_video','Thank you for checking. Could you please share a short video showing the problem after the connected accessories have been removed? This will help us understand what is happening.',[video,isolation])]
    if record=='product-issue-power-016':
        return [_step('damage_evidence','I am sorry about the damage. Could you please share clear photos or a video of the damaged parts and tell us how you found the damage? Thank you; we will review this and help with the next steps.',[video])]
    if record=='product-issue-power-021':
        return [_step('distance_test','I am sorry about the interference. Could you please move the transformer farther away from the garage door opener and let us know whether that helps?',[['move','moved','移','远'],['garage','opener','车库']]),
                _step('single_light_test','Thank you for trying that. Could you please disconnect the connected accessories, connect just a single light, and check whether the garage door interference is still present?',[isolation,single])]
    return []


def install_feedback_protocols(db,review_path,snapshot_dir):
    marker=db.execute("SELECT value FROM sandbox_metadata WHERE key='mode'").fetchone() if db.execute("SELECT 1 FROM sqlite_master WHERE name='sandbox_metadata'").fetchone() else None
    if not marker or marker[0]!='isolated_synthetic':raise ValueError('sandbox_required')
    raw=Path(review_path).read_bytes();text=raw.decode('utf-8-sig')
    if '先引导用户恢复出厂设置' not in text or '断开sensor' not in text:raise ValueError('review_instructions_missing')
    digest=hashlib.sha256(raw).hexdigest();directory=Path(snapshot_dir);directory.mkdir(parents=True,exist_ok=True)
    snapshot=directory/('business-feedback-'+digest[:12]+'.md')
    if snapshot.exists() and snapshot.read_bytes()!=raw:raise ValueError('snapshot_conflict')
    snapshot.write_bytes(raw)
    installed=[]
    for n in range(12,23):
        record=f'product-issue-power-{n:03}';steps=protocol_steps(record)
        if not steps:continue
        ref=db.execute("SELECT * FROM product_issue_reference WHERE record_id=? AND active=1 AND scope_status='source_verified'",(record,)).fetchall()
        if len(ref)!=1:raise ValueError('ambiguous_reference:'+record)
        ref=ref[0]
        version=hashlib.sha256((digest+ref['version']+json.dumps(steps,sort_keys=True)).encode()).hexdigest()[:16]
        # New revisions do not rewrite old suggestions or step snapshots.
        db.execute('UPDATE troubleshooting_plan SET active=0 WHERE record_id=?',(record,))
        quote='\n'.join(s['text_en'] for s in steps)
        db.execute('''INSERT OR IGNORE INTO troubleshooting_plan VALUES(?,?,?,?,?,?,?,?,?,1)''',
            ('feedback-'+record,version,record,ref['version'],'complete_linear','approved',str(snapshot),quote,json.dumps(steps,ensure_ascii=False)))
        db.execute('UPDATE troubleshooting_plan SET active=1 WHERE plan_id=? AND version=?',('feedback-'+record,version))
        installed.append({'record_id':record,'version':version,'steps':len(steps)})
    return {'review_sha256':digest,'review_snapshot':str(snapshot),'protocols':installed}
