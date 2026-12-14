# agent/rag/chunker.py
# 分块: FAQ (Word/Excel/PDF/Markdown) + 邮件 (SQLite)
# FAQ: 按 Markdown 标题 (# ## ###) 切, 每块 <= 800 字
# 邮件: subject + body 一起, 一封一个 chunk, body 过长 (>= 1500) 切
# 输出统一: {'text': str, 'source': 'faq'|'email', 'doc_id': str, 'chunk_idx': int, 'metadata': dict}

import re
import os
import sqlite3
from typing import List, Dict, Any, Optional
from pathlib import Path


# ============ 文本清洗 ============
# 常见签名/引用/退订/系统提示的标记
_QUOTE_MARKERS = [
    r'-{5,}\s*Original Message\s*-{5,}',                # -----Original Message-----
    r'_{5,}.*?_{5,}',                                     # _______...________
    r'(?im)^\s*On .+ wrote:.*$',                          # On Mon, Jan 1 wrote:
    r'(?im)^\s*在.{5,80}写道：.*$',                       # 在 2026年1月1日 写道：
    r'(?im)^\s*From:\s+.+\s*Sent:\s+.+',                  # Outlook style header
    r'(?im)^\s*发件人[:：]\s+.+\s*发送时间[:：]',          # 中文 Outlook style
]

# 邮件签名分隔符（"-- " 后通常是签名）
_SIGNATURE_SEP = re.compile(r'\n\s*--\s*\n')

# 常见自动签名 / 系统提示 / 退订链接
_SPAM_LINE_PATTERNS = [
    r'(?im)^\s*(to unsubscribe|click here|opt[- ]?out|manage (your )?preferences|email preferences|update (your )?profile)\b[^\n]*$',
    r'(?im)^\s*(sent from|get (it )?on|download (it )?on|you are receiving)[^\n]{0,80}(iphone|ipad|android|outlook|gmail|mail|app)[^\n]*$',
    r'(?im)^\s*(caution|warning|notice|confidential):\s*this (email )?(message )?(originated|came)[^\n]*$',
    r'(?im)^\s*此邮件(可能|由)[^\n]{0,30}(外部|系统|自动)[^\n]*$',
    r'(?im)^\s*本邮件(及其|含|可能含)附件[^\n]{0,30}(机密|保密|限制)[^\n]*$',
    r'(?im)^\s*if you (no longer wish|do not wish)[^\n]*$',
    r'(?im)^\s*you (can )?(unsubscribe|update)[^\n]*$',
]

# 退订 URL 关键字
_UNSUBSCRIBE_URL_RE = re.compile(r'https?://\S*(?:unsubscribe|optout|opt-out|email[-_]?preference)[^\s)>"]*', re.IGNORECASE)

# 引用行（> 开头，含 > > 嵌套）
_QUOTED_LINE_RE = re.compile(r'(?:^|\n)\s*>+[^\n]*')

# 噪声发件人邮箱模式（这些发件人不是真客户）
_NOISE_SENDER_PATTERNS = [
    re.compile(r'noreply@', re.IGNORECASE),
    re.compile(r'no-?reply@', re.IGNORECASE),
    re.compile(r'postmaster@', re.IGNORECASE),
    re.compile(r'marketing@(hello\.)?klaviyo\.', re.IGNORECASE),
    re.compile(r'@(mail\.)?beehiiv\.com$', re.IGNORECASE),
    re.compile(r'@(mail\.)?convertkit\.com$', re.IGNORECASE),
    re.compile(r'@(mail\.)?shopify\.com$', re.IGNORECASE),
    re.compile(r'@myamazonguy\.com$', re.IGNORECASE),
    re.compile(r'@brandexpand\.', re.IGNORECASE),
    re.compile(r'@depothelp\.', re.IGNORECASE),
    re.compile(r'@wayfair\.', re.IGNORECASE),
    re.compile(r'@service\.bosszhipin\.', re.IGNORECASE),   # 招聘
    re.compile(r'@walmart\.', re.IGNORECASE),
    re.compile(r'@mailsupport\.aliyun\.', re.IGNORECASE),
    re.compile(r'@alibaba\.', re.IGNORECASE),
    re.compile(r'10000@qq\.com$', re.IGNORECASE),            # QQ 自动转发，9 成是营销
    re.compile(r'10000@exmail\.weixin\.qq\.com$', re.IGNORECASE),
    re.compile(r'cv@service\.bosszhipin\.', re.IGNORECASE),  # 招聘
]


def is_noise_sender(email_addr: str) -> bool:
    """判断一个发件人邮箱是否属于噪声（系统/营销/招聘）"""
    if not email_addr:
        return False
    return any(p.search(email_addr) for p in _NOISE_SENDER_PATTERNS)


def clean_email_body(body: str, max_chars: int = 4000) -> str:
    """清洗邮件正文：去引用块、签名、退订链接、系统提示，压缩空白，截断到 max_chars。"""
    if not body:
        return ''
    text = body

    # 1. 在"Original Message"分界处截断（如果存在，整块引用都丢掉）
    for marker in _QUOTE_MARKERS:
        m = re.search(marker, text, flags=re.MULTILINE | re.DOTALL)
        if m:
            text = text[: m.start()]

    # 2. 去掉所有 > 开头的引用行（含 > > 嵌套）
    text = _QUOTED_LINE_RE.sub('', text)

    # 3. 去掉 "-- \nName\n..." 这种签名块
    parts = _SIGNATURE_SEP.split(text, maxsplit=1)
    text = parts[0] if parts else ''

    # 4. 去掉常见自动签名 / 系统提示 / 退订行
    for pat in _SPAM_LINE_PATTERNS:
        text = re.sub(pat, '', text)

    # 5. 去掉退订 URL
    text = _UNSUBSCRIBE_URL_RE.sub('', text)

    # 6. 压缩空白
    text = re.sub(r'\n{3,}', '\n\n', text)
    text = re.sub(r'[ \t]+', ' ', text)
    text = text.strip()

    # 7. 硬截断（BGE-M3 max_length=512 tokens，约 1500-2000 英文字符；用 4000 留余量）
    if len(text) > max_chars:
        text = text[:max_chars] + '...[truncated]'

    return text


# ============ Markdown / FAQ ============
def chunk_markdown(text: str, max_chars: int = 800) -> List[str]:
    """按 Markdown 层级和结构块切分，保留完整标题路径。

    旧实现先按标题粗切，再对整个 chunk 做字符切片，会把 Markdown
    表格从任意位置截断，也会让后续 chunk 丢失产品名称和章节上下文。
    这里使用一个标题栈（等价于对 Markdown 标题树做深度优先遍历）：

    * 每个内容块都带 ``标题路径``；
    * 表格按“表头 + 完整数据行”切分；
    * 普通段落/列表只在结构块边界合并；
    * 单个普通块过长时才做最后的文本切分。
    """
    if not text or not text.strip():
        return []
    if max_chars < 100:
        raise ValueError('max_chars must be at least 100')

    lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    heading_re = re.compile(r'^\s*(#{1,6})\s+(.+?)\s*$')
    fence_re = re.compile(r'^\s*(```+|~~~+)')
    heading_stack: List[tuple[int, str]] = []
    document_title = ''
    atoms: List[Dict[str, Any]] = []
    pending: List[str] = []
    in_fence = False

    def clean_inline(value: str) -> str:
        # Feishu 导出的 Markdown 常见 \_、\-、\. 转义，保留真实字符便于检索。
        return re.sub(r'\\([\\`*{}\[\]()#+.!_|>~-])', r'\1', value)

    def current_path() -> List[str]:
        return [title for _, title in heading_stack]

    def flush_pending() -> None:
        nonlocal pending
        block = '\n'.join(pending).strip()
        pending = []
        if not block or re.fullmatch(r'\s*(---+|\*\*\*|___+)\s*', block):
            return
        atoms.append({
            'kind': 'text',
            'path': current_path(),
            'text': clean_inline(block),
        })

    def is_table_start(index: int) -> bool:
        if index + 1 >= len(lines):
            return False
        header = lines[index].strip()
        separator = lines[index + 1].strip()
        return ('|' in header and
                bool(re.match(
                    r'^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$',
                    separator)))

    def consume_table(index: int) -> int:
        table_lines = [lines[index].rstrip(), lines[index + 1].rstrip()]
        index += 2
        while index < len(lines):
            line = lines[index]
            if not line.strip() or heading_re.match(line):
                break
            # 非表格内容表示表格结束；普通单元格中的 | 仍会被保留。
            if '|' not in line:
                break
            table_lines.append(line.rstrip())
            index += 1
        atoms.append({
            'kind': 'table',
            'path': current_path(),
            'text': '\n'.join(clean_inline(x) for x in table_lines).strip(),
        })
        return index

    index = 0
    while index < len(lines):
        line = lines[index]
        fence = fence_re.match(line)
        if fence:
            pending.append(line)
            in_fence = not in_fence
            index += 1
            continue
        if in_fence:
            pending.append(line)
            index += 1
            continue

        heading = heading_re.match(line)
        if heading:
            flush_pending()
            level = len(heading.group(1))
            title = clean_inline(heading.group(2).strip())
            if not document_title and level == 1:
                document_title = title
                heading_stack = [(1, title)]
            elif level == 1 and document_title:
                # 导出文档常有多个 H1；保留文档标题作为根路径。
                heading_stack = [(1, document_title)]
                if title != document_title:
                    heading_stack.append((1, title))
            else:
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                if document_title and not heading_stack:
                    heading_stack = [(1, document_title)]
                heading_stack.append((level, title))
            index += 1
            continue

        if is_table_start(index):
            flush_pending()
            index = consume_table(index)
            continue

        if line.strip():
            pending.append(line)
        else:
            flush_pending()
        index += 1
    flush_pending()

    def prefix(path: List[str]) -> str:
        return f"标题路径：{' > '.join(path)}\n\n" if path else ''

    def split_text_atom(atom: Dict[str, Any]) -> List[str]:
        text_value = atom['text']
        head = prefix(atom['path'])
        available = max_chars - len(head)
        if len(text_value) <= available:
            return [head + text_value]
        # 只对普通文本做最后的安全切分，优先按行，再按字符兜底。
        parts: List[str] = []
        cur = ''
        for line in text_value.splitlines():
            candidate = f'{cur}\n{line}'.strip() if cur else line
            if cur and len(candidate) > available:
                parts.append(head + cur.strip())
                cur = line
            else:
                cur = candidate
        if cur.strip():
            parts.append(head + cur.strip())
        final: List[str] = []
        for part in parts:
            if len(part) <= max_chars:
                final.append(part)
            else:
                body = part[len(head):]
                for offset in range(0, len(body), available):
                    final.append(head + body[offset:offset + available])
        return final

    chunks: List[str] = []
    for atom in atoms:
        head = prefix(atom['path'])
        if atom['kind'] == 'text':
            chunks.extend(split_text_atom(atom))
            continue

        # 表格永远保留表头和完整数据行；单行过长时宁可超过 max_chars，
        # 也不把一行拆成两个伪表格。
        table_lines = atom['text'].splitlines()
        table_head = table_lines[:2]
        rows = table_lines[2:]
        current = table_head[:]
        for row in rows:
            candidate = '\n'.join(current + [row])
            if len(head) + len(candidate) <= max_chars or current == table_head:
                current.append(row)
            else:
                chunks.append(head + '\n'.join(current).strip())
                current = table_head[:] + [row]
        if len(current) > 2:
            chunks.append(head + '\n'.join(current).strip())

    return [chunk.strip() for chunk in chunks if chunk.strip()]


def chunk_faq_file(path: str) -> List[Dict[str, Any]]:
    """读一个 FAQ 文件 → chunks list"""
    p = Path(path)
    if not p.exists():
        return []
    text = p.read_text(encoding='utf-8', errors='ignore')
    chunks = chunk_markdown(text)
    return [
        {
            'text': c,
            'source': 'faq',
            'doc_id': p.name,
            'chunk_idx': i,
            'metadata': {'file': str(p), 'ext': p.suffix}
        }
        for i, c in enumerate(chunks)
    ]


# ============ PDF ============
def pdf_to_markdown(pdf_path: str, output_dir: str = None, ocr: bool = False,
                    ocr_engine: str = 'tesseract') -> Dict[str, Any]:
    """PDF → layout Markdown, excluding detected page headers and footers.

    Keeps headings, tables and column reading order as recognized by
    PyMuPDF4LLM Layout. OCR is optional and uses the same layout pipeline.
    The source PDF is never overwritten. Empty pages produce no placeholders.
    """
    from .pdf_parser import convert_pdf
    return convert_pdf(pdf_path, output_dir=output_dir, ocr=ocr, ocr_engine=ocr_engine)


def chunk_pdf_file(pdf_path: str, output_md_dir: str = None, ocr: bool = False,
                   ocr_engine: str = 'tesseract') -> List[Dict[str, Any]]:
    """PDF → MD → chunks

    Args:
        pdf_path: PDF 文件路径
        output_md_dir: 中间 .md 文件输出目录（None 不写盘）
        ocr: 扫描页用 OCR；ocr_engine 可选 rapidocr / tesseract / paddle

    Returns:
        chunk list, 形如:
        {
            'text': str,
            'source': 'pdf',
            'doc_id': str,           # PDF 文件名
            'chunk_idx': int,
            'metadata': {
                'file': str,
                'ext': '.pdf',
                'pages': int,
                'text_pages': int,
                'scanned_pages': int,
                'ocr_used': bool,
            }
        }
    """
    result = pdf_to_markdown(pdf_path, output_dir=output_md_dir, ocr=ocr, ocr_engine=ocr_engine)
    md = result['markdown']
    if not md.strip():
        return []
    chunks = chunk_markdown(md)
    p = Path(pdf_path)
    return [
        {
            'text': c,
            'source': 'pdf',
            'doc_id': p.name,
            'chunk_idx': i,
            'metadata': {
                'file': str(p),
                'ext': '.pdf',
                'pages': result['pages'],
                'text_pages': result['text_pages'],
                'scanned_pages': result['scanned_pages'],
                'ocr_used': result['ocr_used'],
                'ocr_engine': result['ocr_engine'],
                'parser': result['parser'],
                'parser_version': result['parser_version'],
                'parsing_version': result['parsing_version'],
            }
        }
        for i, c in enumerate(chunks)
    ]


# ============ xlsx ============
def _xlsx_row_to_md(headers: list, row: list) -> str:
    """一行数据 → markdown 表格行（headers + row 对齐）"""
    # 清理 None
    cells = [str(c).strip() if c is not None else '' for c in row]
    # 补齐到 headers 长度
    while len(cells) < len(headers):
        cells.append('')
    # 截断到 headers 长度
    cells = cells[:len(headers)]
    # 拼 markdown
    lines = ['| ' + ' | '.join(headers) + ' |', '| ' + ' | '.join(['---'] * len(headers)) + ' |', '| ' + ' | '.join(cells) + ' |']
    return '\n'.join(lines)


def _xlsx_sheet_rows(ws) -> tuple:
    """读一个 sheet 的所有非空行。返回 (headers, [(row_idx, row_values)...])"""
    rows = []
    for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
        cells = list(row)
        # 过滤完全空行
        if all(c is None or (isinstance(c, str) and not c.strip()) for c in cells):
            continue
        rows.append((row_idx, cells))
    if not rows:
        return [], []
    headers = [str(c).strip() if c is not None else '' for c in rows[0][1]]
    return headers, rows[1:]


def chunk_xlsx_product_table(
    path: str,
    max_chars: int = 4000,
) -> List[Dict[str, Any]]:
    """xlsx (产品主表) → chunks: 1 个产品 (行) = 1 个 chunk

    适用场景: 产品档案 / 产品信息表, 每行 1 个产品, 每列 1 个属性 (内部SKU, 名称, ASIN, 保修时间等)

    Args:
        path: xlsx 文件路径
        max_chars: 单 chunk 字符上限 (默认 4000, 容纳 44 列全部属性)

    Returns:
        chunk list:
        {
            'text': str,                 # markdown 表格: 内部SKU + 全部属性
            'source': 'xlsx',
            'doc_id': str,                # 文件名
            'chunk_idx': int,
            'metadata': {
                'file': str,
                'ext': '.xlsx',
                'sheet': str,
                'row': int,                # 行号 (1-based)
                'row_label': str,          # 内部SKU / A 列
                'strategy': 'product_table',
            }
        }
    """
    import openpyxl
    p = Path(path)
    if not p.exists():
        return []
    wb = openpyxl.load_workbook(str(p), data_only=True)
    out = []
    chunk_idx = 0
    for sn in wb.sheetnames:
        ws = wb[sn]
        if ws.max_row < 2 or ws.max_column < 2:
            continue
        # 第一行: 列标签 (属性名)
        headers = [str(ws.cell(row=1, column=c).value or '').strip()
                   for c in range(1, ws.max_column + 1)]
        # 第一列: 行标签 (产品内部SKU)
        for r in range(2, ws.max_row + 1):
            row_label = str(ws.cell(row=r, column=1).value or '').strip()
            if not row_label:
                continue
            # 拼 markdown 表格
            parts = [
                f'# Product: {row_label}',
                '',
                f'> Source: `{p.name}` (sheet: {sn}, row: {r})',
                '',
                '| 属性 | 值 |',
                '| --- | --- |',
            ]
            n_attrs = 0
            for c in range(2, ws.max_column + 1):
                v = ws.cell(row=r, column=c).value
                if v is None or not str(v).strip():
                    continue
                col_label = headers[c - 1] if (c - 1) < len(headers) else f'col_{c}'
                parts.append(f'| {col_label} | {str(v)[:200]} |')
                n_attrs += 1
            if n_attrs == 0:
                continue  # 全空行, 跳过
            md = '\n'.join(parts)
            if len(md) > max_chars:
                md = md[:max_chars] + '...[truncated]'
            out.append({
                'text': md,
                'source': 'xlsx',
                'doc_id': p.name,
                'chunk_idx': chunk_idx,
                'metadata': {
                    'file': str(p),
                    'ext': '.xlsx',
                    'sheet': sn,
                    'row': r,
                    'row_label': row_label,
                    'strategy': 'product_table',
                }
            })
            chunk_idx += 1
    wb.close()
    return out


def chunk_xlsx_file(
    path: str,
    strategy: str = 'row',  # 'row' | 'sheet' | 'qa_matrix' | 'cell'
    max_chars: int = 2000,
) -> List[Dict[str, Any]]:
    """xlsx → chunks

    Args:
        path: xlsx 文件路径
        strategy: chunk 切分策略
            - 'row': 每行 = 1 chunk（headers + row 拼成 markdown 表格）— 默认
            - 'sheet': 每个 sheet = 1 chunk（整张 sheet 拼成 markdown）— 适合宽表
            - 'qa_matrix': 稀疏问题×模板矩阵 — 每非空 cell = 1 chunk (行标签 + 列标签 + cell 内容)
            - 'cell': 暂未实现
        max_chars: 单 chunk 字符上限

    Returns:
        chunk list, 形如:
        {
            'text': str,
            'source': 'xlsx',
            'doc_id': str,           # 文件名
            'chunk_idx': int,
            'metadata': {
                'file': str,
                'ext': '.xlsx',
                'sheet': str,
                'row': int | None,    # strategy='row' / 'qa_matrix' 时
                'col': int | None,    # strategy='qa_matrix' 时
                'row_label': str | None,  # strategy='qa_matrix' 时
                'col_label': str | None,  # strategy='qa_matrix' 时
                'strategy': str,
            }
        }
    """
    import openpyxl  # 在函数里 import
    p = Path(path)
    if not p.exists():
        return []
    # 注意: 不开 read_only=True — openpyxl 的 read_only 模式在某些文件上会把宽表误读成 1×1
    # 对 10MB 级别的 xlsx 全量加载可接受
    wb = openpyxl.load_workbook(str(p), data_only=True)
    out = []
    chunk_idx = 0
    for sn in wb.sheetnames:
        ws = wb[sn]
        if strategy == 'sheet':
            # 整张 sheet 当一个 chunk
            all_rows = []
            for row in ws.iter_rows(values_only=True):
                cells = [str(c) if c is not None else '' for c in row]
                if any(c.strip() for c in cells):
                    all_rows.append('| ' + ' | '.join(cells) + ' |')
            if not all_rows:
                continue
            text = f'# Sheet: {sn}\n\n' + '\n'.join(all_rows)
            if len(text) > max_chars:
                # 太长就截断
                text = text[:max_chars] + '...[truncated]'
            out.append({
                'text': text,
                'source': 'xlsx',
                'doc_id': p.name,
                'chunk_idx': chunk_idx,
                'metadata': {
                    'file': str(p),
                    'ext': '.xlsx',
                    'sheet': sn,
                    'row': None,
                    'strategy': 'sheet',
                }
            })
            chunk_idx += 1
        else:
            # strategy='row': 每行 1 chunk
            headers, data_rows = _xlsx_sheet_rows(ws)
            if not data_rows:
                continue
            for row_idx, row_values in data_rows:
                # 清理空值
                if all(not str(c).strip() for c in row_values if c is not None):
                    continue
                md = _xlsx_row_to_md(headers, row_values)
                if len(md) > max_chars:
                    md = md[:max_chars] + '...[truncated]'
                out.append({
                    'text': md,
                    'source': 'xlsx',
                    'doc_id': p.name,
                    'chunk_idx': chunk_idx,
                    'metadata': {
                        'file': str(p),
                        'ext': '.xlsx',
                        'sheet': sn,
                        'row': row_idx,
                        'strategy': 'row',
                    }
                })
                chunk_idx += 1
    wb.close()
    return out


def chunk_xlsx_qa_matrix(
    path: str,
    max_chars: int = 2000,
    skip_empty: bool = True,
) -> List[Dict[str, Any]]:
    """xlsx (稀疏问题×模板矩阵) → chunks

    适用场景: 客服回复模板, 类目表 (每列是 1 个问题类别, 每行是 1 个问题, cell 是模板内容)

    Args:
        path: xlsx 文件路径
        max_chars: 单 chunk 字符上限
        skip_empty: 跳过空 cell

    Returns:
        chunk list:
        {
            'text': str,                 # markdown 格式: 类别 + 问题 + 模板内容
            'source': 'xlsx',
            'doc_id': str,                # 文件名
            'chunk_idx': int,
            'metadata': {
                'file': str,
                'ext': '.xlsx',
                'sheet': str,
                'row': int,               # 行号 (1-based)
                'col': int,               # 列号 (1-based)
                'row_label': str,         # A 列 / 第一列的标签 (问题名)
                'col_label': str,         # 第一行 / 列标题的标签 (类别名)
            }
        }
    """
    import openpyxl
    p = Path(path)
    if not p.exists():
        return []
    wb = openpyxl.load_workbook(str(p), data_only=True)
    out = []
    chunk_idx = 0
    for sn in wb.sheetnames:
        ws = wb[sn]
        if ws.max_row < 2 or ws.max_column < 2:
            # 1×1 或单行/单列, 不适合 matrix 策略, 跳过
            continue
        # 第一行: 列标签 (类别名), 跳过 A1 (是 A 列自己的标签)
        col_labels = [str(ws.cell(row=1, column=c).value or '').strip()
                      for c in range(2, ws.max_column + 1)]
        # 从第 2 行起: 行标签 (A 列) + 该行的 cell
        for r in range(2, ws.max_row + 1):
            row_label = str(ws.cell(row=r, column=1).value or '').strip()
            if not row_label:
                continue
            for c in range(2, ws.max_column + 1):
                cell_value = ws.cell(row=r, column=c).value
                if cell_value is None:
                    if skip_empty:
                        continue
                    cell_text = ''
                else:
                    cell_text = str(cell_value).strip()
                if skip_empty and not cell_text:
                    continue
                # 拼 markdown
                col_label = col_labels[c - 2] if (c - 2) < len(col_labels) else ''
                parts = [
                    f'# Sheet: {sn}',
                    f'## 类别: {col_label}' if col_label else None,
                    f'## 问题: {row_label}',
                    '',
                    cell_text,
                ]
                md = '\n'.join(p for p in parts if p is not None)
                if len(md) > max_chars:
                    md = md[:max_chars] + '...[truncated]'
                out.append({
                    'text': md,
                    'source': 'xlsx',
                    'doc_id': p.name,
                    'chunk_idx': chunk_idx,
                    'metadata': {
                        'file': str(p),
                        'ext': '.xlsx',
                        'sheet': sn,
                        'row': r,
                        'col': c,
                        'row_label': row_label,
                        'col_label': col_label,
                        'strategy': 'qa_matrix',
                    }
                })
                chunk_idx += 1
    wb.close()
    return out


# ============ 邮件 ============
def chunk_email(subject: str, body: str, conv_id: str, max_chars: int = 1500, clean: bool = True) -> List[Dict[str, Any]]:
    """一封邮件, subject + body 一起, body 过长按 \\n\\n 切

    clean=True 时先用 clean_email_body 清洗 body（去签名/引用/退订等）。
    """
    if clean:
        body = clean_email_body(body)
    if not body and not subject:
        return []
    text = f'Subject: {subject}\n\n{body}'.strip() if subject else body
    if len(text) <= max_chars:
        return [{
            'text': text,
            'source': 'email',
            'doc_id': conv_id,
            'chunk_idx': 0,
            'metadata': {'conversation_id': conv_id, 'subject': subject[:200]}
        }]
    # 超长按段落切
    parts = re.split(r'\n\s*\n', text)
    chunks = []
    cur = ''
    idx = 0
    for p in parts:
        if len(cur) + len(p) + 2 <= max_chars:
            cur = f'{cur}\n\n{p}' if cur else p
        else:
            if cur:
                chunks.append(cur)
                idx += 1
            cur = p
    if cur:
        chunks.append(cur)
    return [
        {
            'text': c.strip(),
            'source': 'email',
            'doc_id': conv_id,
            'chunk_idx': i,
            'metadata': {'conversation_id': conv_id, 'subject': subject[:200]}
        }
        for i, c in enumerate(chunks) if c.strip()
    ]


EMAIL_MARKDOWN_CHUNKING_VERSION = 'role-aware-parent-child-v1'


def chunk_email_markdown_file(
    path: str, max_chars: int = 1600, role_aware: bool = True,
) -> List[Dict[str, Any]]:
    """Parse a cleaned conversation Markdown file into retrieval-oriented chunks.

    The cleaned format is expected to contain a conversation title/metadata block
    followed by ``## [客服] ...`` and ``## [客户] ...`` sections. In role-aware
    mode each case part produces a complete parent plus separate customer and
    service children. Retrieval matches a small role-specific child, while
    parent expansion supplies the complete case to the LLM. ``role_aware=False``
    preserves the legacy combined-case output.
    """
    p = Path(path)
    if not p.exists():
        return []
    raw = p.read_text(encoding='utf-8', errors='ignore').replace('\r\n', '\n').replace('\r', '\n')
    if not raw.strip():
        return []

    lines = raw.split('\n')
    conv_id = p.stem
    title = ''
    metadata: Dict[str, Any] = {'file': str(p), 'ext': p.suffix}
    header_done = False
    meta_labels = {
        '客户邮箱': 'customer_email',
        '主题': 'subject',
        '订单号': 'order_id',
        '轮数': 'round_count',
    }
    turn_re = re.compile(r'^\s*##\s*\[(客服|客户)\]\s*(.*?)\s*$')
    turns: List[Dict[str, str]] = []
    current: Optional[Dict[str, str]] = None

    def flush_turn() -> None:
        nonlocal current
        if current is None:
            return
        body = re.sub(r'\n{3,}', '\n\n', '\n'.join(current['lines'])).strip()
        if body:
            turns.append({'role': current['role'], 'timestamp': current['timestamp'], 'body': body})
        current = None

    for line in lines:
        if line.startswith('# ') and not title:
            title = line[2:].strip()
            m = re.search(r'会话\s+(.+)$', title)
            if m:
                conv_id = m.group(1).strip()
            continue
        m = turn_re.match(line)
        if m:
            flush_turn()
            current = {'role': m.group(1), 'timestamp': m.group(2), 'lines': []}
            header_done = True
            continue
        if not header_done:
            meta_match = re.match(r'^\s*[-*]\s*([^：:]+)\s*[：:]\s*(.*?)\s*$', line)
            if meta_match:
                label, value = meta_match.group(1).strip(), meta_match.group(2).strip()
                key = meta_labels.get(label)
                if key:
                    metadata[key] = value
                    if key == 'subject' and value:
                        title = value
        elif current is not None:
            current['lines'].append(line)
    flush_turn()

    # Metadata is useful for filtering/display, but email addresses are not put
    # into the embedded text.  They are high-cardinality and add little recall.
    subject = str(metadata.get('subject', '') or '')
    order_id = str(metadata.get('order_id', '') or '')
    base = [f'会话：{conv_id}']
    if subject:
        base.append(f'主题：{subject}')
    if order_id:
        base.append(f'订单号：{order_id}')

    customer_positions = [i for i, t in enumerate(turns) if t['role'] == '客户']
    chunks: List[Dict[str, Any]] = []

    def split_service_body(body: str) -> List[str]:
        """Prefer paragraphs and numbered steps over arbitrary character cuts."""
        parts = re.split(
            r'\n\s*\n|(?=^\s*(?:\(?\d+[.)]|Step\s+\d+|Setp\s+\d+|[-*])\s+)',
            body,
            flags=re.MULTILINE,
        )
        return [p.strip() for p in parts if p.strip()]

    def split_lines(text: str, limit: int) -> List[str]:
        out: List[str] = []
        current = ''
        for line in text.splitlines():
            if len(line) > limit:
                if current:
                    out.append(current.strip())
                    current = ''
                out.extend(line[i:i + limit] for i in range(0, len(line), limit))
                continue
            candidate = f'{current}\n{line}'.strip() if current else line
            if current and len(candidate) > limit:
                out.append(current.strip())
                current = line
            else:
                current = candidate
        if current.strip():
            out.append(current.strip())
        return out or ['']

    def emit_case(customer: Dict[str, str], service: Optional[Dict[str, str]],
                  turn_index: int, case_index: int) -> None:
        case_prefix = '\n'.join(base + ['', '客户问题：', customer['body']])
        service_body = service['body'] if service else ''
        service_parts = split_service_body(service_body) if service_body else ['']
        # Keep the customer question intact whenever possible. If the answer is
        # too long, pack response paragraphs/steps around the same question.
        label = '\n\n本轮客服处理：\n'
        available = max_chars - len(case_prefix) - len(label)
        if available < 300:
            question_header = '\n'.join(base + ['', '客户问题：'])
            customer_limit = max(200, max_chars - len(question_header) - len(label) - 200)
            customer_parts = split_lines(customer['body'], customer_limit)
            case_prefixes = [ '\n'.join(base + ['', '客户问题：', part]) for part in customer_parts ]
        else:
            case_prefixes = [case_prefix]

        parts_to_emit: List[str] = []
        for prefix in case_prefixes:
            current = ''
            budget = max_chars - len(prefix) - len(label)
            for service_part in service_parts:
                service_part = service_part.strip()
                if len(service_part) > budget:
                    if current:
                        parts_to_emit.append(prefix + label + current.strip())
                        current = ''
                    for small in split_lines(service_part, max(50, budget)):
                        parts_to_emit.append(prefix + label + small)
                    continue
                candidate = f'{current}\n\n{service_part}'.strip() if current else service_part
                if current and len(candidate) > budget:
                    parts_to_emit.append(prefix + label + current.strip())
                    current = service_part
                else:
                    current = candidate
            if current or not service:
                parts_to_emit.append(prefix + (label + current if service else ''))

        for part_index, text in enumerate(parts_to_emit):
            common_metadata = {
                **metadata,
                'conversation_id': conv_id,
                'title': title,
                'turn_index': turn_index,
                'case_index': case_index,
                'part_index': part_index,
            }
            if not role_aware:
                chunks.append({
                    'text': text.strip(),
                    'source': 'email',
                    'doc_id': conv_id,
                    'chunk_idx': len(chunks),
                    'metadata': {
                        **common_metadata,
                        'chunk_type': 'customer_service_case',
                        'roles': 'customer+service',
                    },
                })
                continue

            parent_id = f'email::{conv_id}::case{case_index}::part{part_index}'
            chunks.append({
                'text': text.strip(),
                'source': 'email',
                'doc_id': conv_id,
                'chunk_idx': len(chunks),
                'metadata': {
                    **common_metadata,
                    'strategy': EMAIL_MARKDOWN_CHUNKING_VERSION,
                    'chunk_type': 'parent',
                    'chunk_id': parent_id,
                    'parent_chunk_id': None,
                    'roles': 'customer+service',
                },
            })

            customer_text = '\n'.join(base + ['', 'Customer question:', customer['body']]).strip()
            chunks.append({
                'text': customer_text[:max_chars],
                'source': 'email',
                'doc_id': conv_id,
                'chunk_idx': len(chunks),
                'metadata': {
                    **common_metadata,
                    'strategy': EMAIL_MARKDOWN_CHUNKING_VERSION,
                    'chunk_type': 'child',
                    'role': 'customer',
                    'parent_chunk_id': parent_id,
                },
            })

            if service:
                service_part = text.split(label, 1)[1].strip() if label in text else service_body
                service_header = '\n'.join(
                    base + [
                        '', 'Related customer question:', customer['body'][:400],
                        '', 'Service answer:',
                    ]
                ).strip()
                service_budget = max(200, max_chars - len(service_header) - 1)
                service_text = f'{service_header}\n{service_part[:service_budget]}'
                chunks.append({
                    'text': service_text[:max_chars],
                    'source': 'email',
                    'doc_id': conv_id,
                    'chunk_idx': len(chunks),
                    'metadata': {
                        **common_metadata,
                        'strategy': EMAIL_MARKDOWN_CHUNKING_VERSION,
                        'chunk_type': 'child',
                        'role': 'service',
                        'parent_chunk_id': parent_id,
                    },
                })

    for case_index, pos in enumerate(customer_positions):
        customer = turns[pos]
        next_service = next((turns[i] for i in range(pos + 1, len(turns))
                             if turns[i]['role'] == '客服'), None)
        emit_case(customer, next_service, pos, case_index)

    # Malformed/empty conversations still get one useful fallback chunk.
    if not chunks and turns:
        text = '\n\n'.join(f"{t['role']}：\n{t['body']}" for t in turns)
        text = '\n'.join(base) + '\n\n' + text
        chunks.append({
            'text': text[:max_chars],
            'source': 'email',
            'doc_id': conv_id,
            'chunk_idx': 0,
            'metadata': {
                **metadata,
                'conversation_id': conv_id,
                'title': title,
                'strategy': EMAIL_MARKDOWN_CHUNKING_VERSION if role_aware else 'legacy',
                'chunk_type': 'parent' if role_aware else 'conversation_fallback',
                'chunk_id': f'email::{conv_id}::fallback' if role_aware else None,
            },
        })
    return chunks


def chunk_emails_from_db(
    db_path: str,
    conv_ids: Optional[List[str]] = None,
    limit: int = None,
    clean: bool = True,
    min_body_chars: int = 50,
    skip_mock: bool = True,
    mode: str = 'thread',  # v0.7 阶段 2: 'thread' = 读 emails 表拼整个 thread, 'legacy' = 读 conversations.body_text
) -> List[Dict[str, Any]]:
    """从 SQLite 读邮件 → chunks

    v0.7 阶段 2 改造 (mode='thread' 默认):
      - 查 emails 表, 按 conversation_id 分组, 拼接该 conv 的所有 incoming 邮件
      - outgoing 不进 RAG (避免 "自己回过的答案被召回到自己")
      - metadata 加 incoming_count / thread_last_email_time / mailbox_source
      - chunk 文本格式: subject + "\n\n" + (incoming #1 body) + "\n---\n" + (incoming #2 body) + ...
      - 拼接后超长按 chunk_email() 现有逻辑软切

    mode='legacy' (阶段 1 行为, 兜底):
      - 查 conversations 表, 取 last_subject + body_text
      - 兼容老代码, 不删

    v0.6 行为 (两个 mode 都有):
      - clean=True: 用 clean_email_body 清洗 body
      - skip_mock=True: 过滤 MOCK-* 测试意图
      - min_body_chars: 过滤太短的 body
      - chunk metadata 注入 problem_category_code (从 agent_intents 取该会话最新一条)
    """
    if not os.path.exists(db_path):
        return []
    if mode == 'thread':
        return _chunk_thread_from_db(db_path, conv_ids, limit, clean, min_body_chars, skip_mock)
    # legacy 行为 (阶段 1)
    return _chunk_legacy_from_db(db_path, conv_ids, limit, clean, min_body_chars, skip_mock)


def _chunk_legacy_from_db(
    db_path: str,
    conv_ids: Optional[List[str]] = None,
    limit: int = None,
    clean: bool = True,
    min_body_chars: int = 50,
    skip_mock: bool = True,
) -> List[Dict[str, Any]]:
    """[legacy] 阶段 1 行为: 查 conversations.body_text (最后一条邮件)"""
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    q = """
    select c.conversation_id, c.last_subject, c.body_text
    from conversations c
    where c.body_text is not null and length(c.body_text) > ?
    """
    args: List[Any] = [min_body_chars]
    if conv_ids:
        placeholders = ','.join('?' * len(conv_ids))
        q += f' and c.conversation_id in ({placeholders})'
        args.extend(conv_ids)
    if skip_mock:
        q += """
          and c.conversation_id not in (
            select distinct conversation_id from agent_intents
            where intent_detail like '%MOCK%' or problem_category_code like 'mock%'
          )
        """
    if limit:
        q += f' limit {int(limit)}'
    rows = con.execute(q, args).fetchall()
    con.close()
    cat_map = _load_problem_category_map(db_path) if rows else {}
    out = []
    for r in rows:
        chunks = chunk_email(r['last_subject'] or '', r['body_text'] or '', r['conversation_id'], clean=clean)
        cat = cat_map.get(r['conversation_id'])
        if cat:
            for c in chunks:
                c.setdefault('metadata', {})['problem_category_code'] = cat
        out.extend(chunks)
    return out


def _chunk_thread_from_db(
    db_path: str,
    conv_ids: Optional[List[str]] = None,
    limit: int = None,
    clean: bool = True,
    min_body_chars: int = 50,
    skip_mock: bool = True,
) -> List[Dict[str, Any]]:
    """v0.7 阶段 2: 查 emails 表, 按 conversation_id 分组, 拼接该 conv 所有 incoming 邮件"""
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row

    # 1. 先取目标 conv_ids (供 limit 限制)
    # 阶段 2 暂时按 conversations.last_update_time DESC 取最近更新的 conv, 再 join emails
    cq = "select conversation_id, last_subject, source, body_text from conversations c where 1=1"
    cargs: List[Any] = []
    if conv_ids:
        placeholders = ','.join('?' * len(conv_ids))
        cq += f' and c.conversation_id in ({placeholders})'
        cargs.extend(conv_ids)
    if skip_mock:
        cq += """
          and c.conversation_id not in (
            select distinct conversation_id from agent_intents
            where intent_detail like '%MOCK%' or problem_category_code like 'mock%'
          )
        """
    if limit:
        cq += f' order by c.last_update_time desc limit {int(limit)}'
    conv_rows = con.execute(cq, cargs).fetchall()
    if not conv_rows:
        con.close()
        return []

    target_ids = [r['conversation_id'] for r in conv_rows]
    conv_meta = {r['conversation_id']: r for r in conv_rows}  # conv_id → (last_subject, source, body_text fallback)

    # 2. 查这些 conv 的所有 incoming 邮件
    placeholders = ','.join('?' * len(target_ids))
    eq = f"""
    select conversation_id, subject, body_text, email_time
    from emails
    where conversation_id in ({placeholders})
      and direction = '收'
      and body_text is not null
      and length(body_text) > ?
    order by conversation_id, email_time
    """
    email_rows = con.execute(eq, target_ids + [min_body_chars]).fetchall()
    con.close()

    # 3. 按 conv_id 分组
    by_conv: Dict[str, List] = {}
    for r in email_rows:
        by_conv.setdefault(r['conversation_id'], []).append(r)

    # 4. 拼接 + 调 chunk_email
    cat_map = _load_problem_category_map(db_path) if email_rows else {}
    out = []
    for cid, cdata in conv_meta.items():
        emails = by_conv.get(cid, [])
        if not emails:
            # 兜底: 走 legacy 用 conversations.body_text
            chunks = chunk_email(cdata['last_subject'] or '', cdata['body_text'] or '', cid, clean=clean)
        else:
            # 拼接: subject + "\n\n" + (incoming #1) + "\n---\n" + (incoming #2) + ...
            subject = cdata['last_subject'] or emails[0]['subject'] or ''
            parts = []
            for e in emails:
                parts.append(e['body_text'])
            joined_body = '\n\n---\n\n'.join(parts)
            chunks = chunk_email(subject, joined_body, cid, clean=clean)

        # metadata 增强
        cat = cat_map.get(cid)
        mailbox = cdata['source'] or ''
        incoming_count = len(emails) if emails else 0
        last_time = emails[-1]['email_time'] if emails else ''
        for c in chunks:
            md = c.setdefault('metadata', {})
            if cat:
                md['problem_category_code'] = cat
            if mailbox:
                md['mailbox_source'] = mailbox
            md['incoming_count'] = incoming_count
            if last_time:
                md['thread_last_email_time'] = last_time
        out.extend(chunks)
    return out


def _load_problem_category_map(db_path: str) -> Dict[str, str]:
    """从 agent_intents 表取每个 conversation_id 最新一条非空 problem_category_code

    返回: {conversation_id: problem_category_code}
    """
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("""
        select conversation_id, problem_category_code
        from agent_intents
        where (conversation_id, created_at) in (
            select conversation_id, max(created_at)
            from agent_intents
            where problem_category_code is not null and problem_category_code != ''
            group by conversation_id
        )
    """)
    out = {row[0]: row[1] for row in cur.fetchall() if row[0]}
    con.close()
    return out


# ============ v0.9 阶段 4.5: 父子切块 (Parent-Child) ============
# 父块 = 整个产品 (44 属性), 子块 = 单个属性 (1 行)
# 检索时用子块精准匹配, 送 LLM 时带父块提供完整上下文

def chunk_xlsx_product_table_parent_child(
    path: str,
    max_chars: int = 4000,
    child_max_chars: int = 300,
) -> List[Dict[str, Any]]:
    """xlsx (产品主表) → 父子 chunk 对.

    返回的 list 元素结构:
        {
            'text': str, 'source': 'xlsx', 'doc_id': str, 'chunk_idx': int,
            'metadata': { 'file': str, 'ext': '.xlsx', 'sheet': str,
                          'row': int, 'row_label': str,
                          'strategy': 'product_table_parent_child',
                          'chunk_type': 'parent' | 'child',
                          'parent_chunk_id': str | None,  # child 有, parent=None
                          'parent_doc_id': str | None,     # child 指向 parent
                          'parent_row': int | None }       # child 指向 parent row
        }

    父块 = 整个产品 (44 属性 markdown 表格), chunk_type='parent'
    子块 = 单个属性 (1 行 markdown), chunk_type='child', parent_* 字段指向父块
    """
    import openpyxl
    import hashlib
    p = Path(path)
    if not p.exists():
        return []
    wb = openpyxl.load_workbook(str(p), data_only=True)
    out = []
    chunk_idx = 0
    for sn in wb.sheetnames:
        ws = wb[sn]
        if ws.max_row < 2 or ws.max_column < 2:
            continue
        headers = [str(ws.cell(row=1, column=c).value or '').strip()
                   for c in range(1, ws.max_column + 1)]
        for r in range(2, ws.max_row + 1):
            row_label = str(ws.cell(row=r, column=1).value or '').strip()
            if not row_label:
                continue
            # 收集所有非空 cell (属性: 值)
            attrs = []
            for c in range(2, ws.max_column + 1):
                v = ws.cell(row=r, column=c).value
                if v is None or not str(v).strip():
                    continue
                col_label = headers[c - 1] if (c - 1) < len(headers) else f'col_{c}'
                attrs.append((col_label, str(v)))
            if not attrs:
                continue
            # parent_id (稳定 hash, 跨 rerun 一致)
            parent_id = f'{p.name}::{sn}::row{r}::{hashlib.md5(row_label.encode()).hexdigest()[:8]}'

            # 父块 markdown
            parent_parts = [
                f'# Product: {row_label}',
                '',
                f'> Source: `{p.name}` (sheet: {sn}, row: {r})',
                '',
                '| 属性 | 值 |',
                '| --- | --- |',
            ]
            for col_label, val in attrs:
                parent_parts.append(f'| {col_label} | {val[:200]} |')
            parent_md = '\n'.join(parent_parts)
            if len(parent_md) > max_chars:
                parent_md = parent_md[:max_chars] + '...[truncated]'

            # 写父块
            out.append({
                'text': parent_md,
                'source': 'xlsx',
                'doc_id': p.name,
                'chunk_idx': chunk_idx,
                'metadata': {
                    'file': str(p),
                    'ext': '.xlsx',
                    'sheet': sn,
                    'row': r,
                    'row_label': row_label,
                    'strategy': 'product_table_parent_child',
                    'chunk_type': 'parent',
                    'chunk_id': parent_id,
                    'parent_chunk_id': None,
                    'parent_doc_id': None,
                    'parent_row': None,
                }
            })
            chunk_idx += 1
            # 写子块 (每个属性 1 个 chunk)
            for col_label, val in attrs:
                child_md = f'# Product: {row_label}\n\n> Source: `{p.name}` (sheet: {sn}, row: {r})\n\n**{col_label}**: {val}'
                if len(child_md) > child_max_chars:
                    child_md = child_md[:child_max_chars] + '...[truncated]'
                out.append({
                    'text': child_md,
                    'source': 'xlsx',
                    'doc_id': p.name,
                    'chunk_idx': chunk_idx,
                    'metadata': {
                        'file': str(p),
                        'ext': '.xlsx',
                        'sheet': sn,
                        'row': r,
                        'row_label': row_label,
                        'strategy': 'product_table_parent_child',
                        'chunk_type': 'child',
                        'parent_chunk_id': parent_id,
                        'parent_doc_id': p.name,
                        'parent_row': r,
                        'attribute_name': col_label,
                        'attribute_value': val[:500],
                    }
                })
                chunk_idx += 1
    wb.close()
    return out


# ============ v0.9 阶段 4.5: 父子检索 (child 匹配 → 取 parent) ============
# retriever 在检索后, 把 top-k 的 child chunks 替换成对应 parent chunks 给 LLM
# (但 child chunk 本身也保留为 'matched' 证据)
