"""Conservative geometry reconstruction for OCR fold-outs and step diagrams.

No words or numeric values are inferred. The raw OCR lines remain authoritative
preview evidence; generated generic table headers are explicitly labelled.
"""

import re
from statistics import median


def _center(line):
    x0,y0,x1,y1=line['bbox']
    return ((x0+x1)/2,(y0+y1)/2)


def _join(values):
    text=''
    preserve={'low','high','non','multi','single','double','self','well','pre','post'}
    for value in values:
        match=re.search(r'([A-Za-z]+)-$',text)
        if match and re.match(r'^[a-z]',value):
            text=text[:-1]+('-' if match[1].lower() in preserve else '')+value
        else:
            text=(text+' '+value).strip()
    return text


def _rows(lines):
    rows=[]
    for line in sorted(lines,key=lambda l:(_center(l)[1],l['bbox'][0])):
        cy=_center(line)[1]
        h=line['bbox'][3]-line['bbox'][1]
        if rows and abs(cy-rows[-1]['cy']) <= max(2,min(h,rows[-1]['height'])*.55):
            rows[-1]['cells'].append(line)
        else:
            rows.append(dict(cy=cy,height=h,cells=[line]))
    for row in rows:
        row['cells'].sort(key=lambda l:l['bbox'][0])
    return rows


def _plain_rows(rows):
    out=[]; pending=[]; last_y=None
    def flush():
        if pending:
            out.append(_join(pending));pending.clear()
    for row in rows:
        text=' '.join(cell['text'] for cell in row['cells'])
        if re.search(r'^\d+\s+Volt Tap$',row['cells'][0]['text'],re.I):
            flush();out.append('### '+text);last_y=row['cy'];continue
        if (last_y is not None and row['cy']-last_y>row['height']*2.2) or re.match(r'^(?:\d+[.)]\s|NOTE:|WARNING:|CAUTION:)',text,re.I):
            flush()
        pending.append(text);last_y=row['cy']
    flush()
    return '\n\n'.join(out)


def _tables_or_text(lines,details,table_context=False):
    rows=_rows(lines);out=[];plain=[];index=0
    while index<len(rows):
        row=rows[index];n=len(row['cells'])
        end=index+1
        credible = table_context or (n==2 and all(len(c['text'])<=55 for c in row['cells'])
                                    and any(re.search(r'\d',c['text']) for c in row['cells'])) or (
            row['cells'][0]['text'].strip().lower() in ('field','parameter','model','item','property'))
        if n>=2 and credible:
            centers=[_center(c)[0] for c in row['cells']]
            while end<len(rows):
                other=rows[end]
                if len(other['cells'])!=n or other['cy']-rows[end-1]['cy']>max(row['height'],other['height'])*2.5:
                    break
                if any(abs(_center(c)[0]-x)>max(12,row['height']*2) for c,x in zip(other['cells'],centers)):
                    break
                end+=1
        if n>=2 and end-index>=2:
            if plain:out.append(_plain_rows(plain));plain=[]
            data=[[c['text'] for c in r['cells']] for r in rows[index:end]]
            paired=n%2==0 and all(re.search(r'[A-Za-z]',r[c]) and not re.search(r'\d',r[c]) for r in data for c in range(0,n,2))
            header=['Field','Value']*(n//2) if paired else data[0]
            body=data if paired else data[1:]
            def md(cells):return '| '+' | '.join(c.replace('|',r'\|') for c in cells)+' |'
            out.append('\n'.join([md(header),md(['---']*n)]+[md(r) for r in body]))
            details['tables'].append(dict(rows=data,header=header,header_inferred=paired,
                                          bbox=[min(c['bbox'][0] for r in rows[index:end] for c in r['cells']),
                                                min(c['bbox'][1] for r in rows[index:end] for c in r['cells']),
                                                max(c['bbox'][2] for r in rows[index:end] for c in r['cells']),
                                                max(c['bbox'][3] for r in rows[index:end] for c in r['cells'])]))
            index=end
        else:
            plain.append(row);index+=1
    if plain:out.append(_plain_rows(plain))
    return '\n\n'.join(x for x in out if x)


def _steps(lines,bounds,details,table_context=False):
    anchors=[]
    for line in lines:
        match=re.match(r'^Step\s*(\d+)\s*(?:[:.)]\s*(.*))?$',line['text'],re.I)
        if match:anchors.append((line,match[1],match[2] or ''))
    explicit_numbers={a[1] for a in anchors if a[2]}
    anchors=[a for a in anchors if a[2] or a[1] not in explicit_numbers]
    if not anchors:return None
    groups=[]
    for anchor in sorted(anchors,key=lambda a:a[0]['bbox'][0]):
        x=anchor[0]['bbox'][0]
        if not groups or x-groups[-1][0] > 10:groups.append([x,[anchor]])
        else:groups[-1][1].append(anchor)
    starts=[g[0] for g in groups]
    pitch=median([b-a for a,b in zip(starts,starts[1:])]) if len(starts)>1 else bounds[2]-bounds[0]
    edges=[bounds[0]]+[x-pitch*.05 for x in starts[1:]]+[bounds[2]]
    consumed=set(); rendered=[]
    anchor_lookup={id(a[0]):a for a in anchors}
    ordered=[anchor_lookup[id(cell)] for row in _rows([a[0] for a in anchors]) for cell in row['cells']]
    ys=sorted(set(round(a[0]['bbox'][1]/10)*10 for a in ordered))
    for anchor,number,initial in ordered:
        col=min(range(len(starts)),key=lambda i:abs(anchor['bbox'][0]-starts[i]))
        top=anchor['bbox'][1]-2
        below=[y for y in ys if y>anchor['bbox'][1]+10]
        bottom=min(below) if below else bounds[3]
        # A repeated label above a diagram ends an explicit paragraph.
        if initial:
            captions=[l['bbox'][1] for l in lines if re.fullmatch(r'Step\s*'+number,l['text'],re.I)
                      and edges[col]<=_center(l)[0]<edges[col+1] and l['bbox'][1]>anchor['bbox'][3]+2]
            if captions:bottom=min(bottom,min(captions))
        parts=[initial] if initial else []
        consumed.add(id(anchor))
        for line in sorted(lines,key=lambda l:(_center(l)[1],l['bbox'][0])):
            if line is anchor:continue
            cx,cy=_center(line)
            if edges[col]<=cx<edges[col+1] and top<=cy<bottom:
                if re.fullmatch(r'Step\s*\d+',line['text'],re.I):continue
                if line['bbox'][2]-line['bbox'][0]>pitch*1.25:continue
                parts.append(line['text']);consumed.add(id(line))
        text=_join(parts)
        if text:
            rendered.append(f'Step {number}: {text}')
            details['steps'].append(dict(number=int(number),text=text,bbox=anchor['bbox']))
    for line in lines:
        if re.fullmatch(r'Step\s*\d+',line['text'],re.I):consumed.add(id(line))
    others=[line for line in lines if id(line) not in consumed]
    before=[l for l in others if l['bbox'][1]<min(a[0]['bbox'][1] for a in anchors)]
    after=[l for l in others if l not in before]
    return '\n\n'.join(x for x in [_tables_or_text(before,details,table_context),'\n\n'.join(rendered),_tables_or_text(after,details,table_context)] if x)


def reconstruct_ocr_page(lines, page_rect, heading_boxes=()):
    from .manual_parser import section_type
    x0,y0,x1,y1=page_rect
    width,height=x1-x0,y1-y0
    details=dict(panels=[],tables=[],steps=[],excluded_lines=[])
    def is_heading(line):
        return section_type(line['text'])!='other' or any(
            box[0]<=_center(line)[0]<=box[2] and box[1]<=_center(line)[1]<=box[3] for box in heading_boxes)
    visible=[]
    for line in lines:
        aligned_value=any(other is not line and not re.fullmatch(r'\d{1,3}',other['text']) and
                          abs(_center(other)[1]-_center(line)[1]) <= min(other['bbox'][3]-other['bbox'][1],line['bbox'][3]-line['bbox'][1])*.4
                          for other in lines)
        if (re.fullmatch(r'\d{1,3}',line['text']) and line['bbox'][1]>y0+height*.88 and not aligned_value) or (
                len(line['text'])<=2 and line['bbox'][3]-line['bbox'][1]>height*.04):
            details['excluded_lines'].append(line);continue
        visible.append(line)
    intervals=[]
    body=[l for l in visible if not is_heading(l)] or visible
    for line in sorted(body,key=lambda l:l['bbox'][0]):
        left,right=line['bbox'][0],line['bbox'][2]
        if intervals and left<=intervals[-1][1]+width*.02:intervals[-1][1]=max(intervals[-1][1],right)
        else:intervals.append([left,right])
    obvious_prose_columns=(len(intervals)>=2 and all(b-a>=width*.22 for a,b in intervals)
                           and not any(section_type(l['text']) in ('specifications','parameters') for l in visible))
    cuts=[(a[1]+b[0])/2 for a,b in zip(intervals,intervals[1:])] if width/height>2.2 or obvious_prose_columns else []
    edges=[x0]+cuts+[x1]
    output=[]
    for i,(left,right) in enumerate(zip(edges,edges[1:])):
        panel=[l for l in visible if left<=_center(l)[0]<right]
        if not panel:continue
        short_cover=(sum(len(l['text']) for l in panel)<250 and not any(is_heading(l) for l in panel)
                     and not any(re.match(r'Step\s*\d',l['text'],re.I) for l in panel)
                     and any(re.search(r'SUNVIE|official website|User|Manual',l['text'],re.I) for l in panel))
        details['panels'].append(dict(bounds=[left,y0,right,y1],excluded_as_cover=short_cover,line_count=len(panel)))
        if short_cover:continue
        buffer=[];table_context=False
        def flush():
            if buffer:
                output.append(_steps(buffer,[left,y0,right,y1],details,table_context) or _tables_or_text(buffer,details,table_context));buffer.clear()
        for line in sorted(panel,key=lambda l:(_center(l)[1],l['bbox'][0])):
            if is_heading(line):
                flush();output.append('## '+line['text'])
                table_context=section_type(line['text']) in ('specifications','parameters')
            else:buffer.append(line)
        flush()
    return '\n\n'.join(x for x in output if x),details
