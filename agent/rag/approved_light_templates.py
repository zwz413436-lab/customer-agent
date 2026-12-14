"""Retrieve approved reply text from the opt-in customer-template vector index."""
from .customer_templates import IndexBackend


def retrieve(body, history, stage, manifest, backend=None):
    backend = backend or IndexBackend(manifest)
    descriptions = {
        'order':'Request the missing purchase order number for the reported fault.',
        'replacement':'Warranty replacement confirmed. Request recipient name shipping address phone number.',
        'direct':'A light does not turn on. Test each light directly at the transformer.',
        'all_dark':'Transformer lights do not turn on. Check load reset circuit breaker and single light.',
        'swap':'Only one transformer zone works. Swap the two zone wires.',
        'zone_test':'The same transformer output is faulty after swapping zone wires. Reset and test that output.',
        'night':'Manual mode works but automatic photocell night operation fails. Warranty full refund.',
        'resolved':'The customer confirms the lights are working again. Close troubleshooting.',
        'await_test':'The customer will change halogen bulbs to LED and report the test result.',
    }
    query = descriptions.get(stage,'') + '\n' + body + '\n' + '\n'.join(text for direction,text in history[:4] if direction == '收')
    query = query[:4000]
    hits = backend.search(query, 'execution_eligible == false')
    stage_query = descriptions.get(stage,'')
    queries = [query]
    if stage_query:
        queries.append(stage_query)
        extra = backend.search(stage_query, 'execution_eligible == false')
        merged = {}
        for hit in hits + extra:
            previous = merged.get(hit['record_id'])
            if previous is None or hit['score'] > previous['score']:
                merged[hit['record_id']] = hit
        hits = sorted(merged.values(),key=lambda hit:hit['score'],reverse=True)
    parents = backend.parents([hit['record_id'] for hit in hits])
    candidates = []
    eligible = []
    for hit in hits:
        row = parents.get(hit['record_id'])
        if not row:
            continue
        usable = row.get('flow_stage') == stage and row.get('review_status') in ('user_approved','maintained_support_reply')
        candidates.append({**hit,'flow_stage':row.get('flow_stage'),'applicable':usable})
        if usable and hit['score'] >= .2 and row.get('reply'):
            eligible.append((hit['score'],row))
    eligible.sort(key=lambda pair:pair[0],reverse=True)
    selected = eligible[0][1] if eligible else None
    return {'status':'matched' if selected else 'not_found','selected':selected,
            'selected_score':eligible[0][0] if eligible else None,
            'query':query,'queries':queries,'candidates':candidates,'index_namespace':backend.namespace,
            'retrieval_method':'bge_m3_dense_ip','flow_stage':stage,
            'execution_eligible':False}
