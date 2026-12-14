"""Prepare customer-facing manual copies. This module cannot send email."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import zipfile

import pymupdf

MAX_ATTACHMENT_BYTES=30*1024*1024


def sha256(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def english_filename(name, *, fallback_sku=None):
    value=re.sub(r'[<>:"/\\|?*\x00-\x1f]',' ',str(name or ''))
    value=re.sub(r'[^\x20-\x7e]',' ',value)
    value=re.sub(r'\s+',' ',value).strip(' .')[:140].rstrip(' .')
    if not re.search(r'[A-Za-z]',value):
        if fallback_sku is None or str(name or '').strip():
            raise ValueError('english_product_name_required')
        value=re.sub(r'[^A-Za-z0-9._-]', '_', str(fallback_sku)).strip(' .')[:140].rstrip(' .')
        if not value:
            raise ValueError('attachment_sku_filename_required')
    if value.upper() in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}:
        value='Product '+value
    return value


def resolve_files(database,sku,identity_kind='internal_sku'):
    if identity_kind not in ('internal_sku','seller_sku'):
        raise ValueError('invalid_sku_kind')
    with sqlite3.connect(Path(database).resolve().as_uri()+'?mode=ro',uri=True) as conn:
        conn.row_factory=sqlite3.Row
        field='sku' if identity_kind=='internal_sku' else 'seller_sku'
        rows=conn.execute(f'SELECT * FROM product WHERE active=1 AND {field}=? COLLATE NOCASE',(sku,)).fetchall()
        if not rows:
            raise ValueError('unknown_sku')
        if len(rows)!=1:
            raise ValueError('ambiguous_sku')
        product=dict(rows[0])
        mappings=conn.execute('''SELECT file_path,file_sha256,file_order FROM product_manual_file
            WHERE product_sku=? ORDER BY file_order,file_path''',(product['sku'],)).fetchall()
    if not mappings:
        raise ValueError('no_manual')
    files=[];seen=set()
    for row in mappings:
        path=Path(row['file_path']).resolve()
        if not path.is_file():
            raise ValueError('source_missing: '+path.name)
        if sha256(path)!=row['file_sha256']:
            raise ValueError('source_changed: '+path.name)
        if row['file_sha256'] in seen:
            continue
        seen.add(row['file_sha256'])
        with pymupdf.open(path) as pdf:
            if not pdf.is_pdf or pdf.needs_pass or len(pdf)==0:
                raise ValueError('source_pdf_unavailable')
            pages=len(pdf)
        files.append(dict(path=path,sha256=row['file_sha256'],size=path.stat().st_size,pages=pages))
    return product,files


def optimize_pdf(source,target,profile):
    with pymupdf.open(source) as doc:
        pages=len(doc)
        if profile!='lossless_pdf':
            dpi,quality=profile
            doc.rewrite_images(dpi_threshold=dpi+20,dpi_target=dpi,quality=quality,
                               color=True,gray=True,bitonal=False,set_to_gray=False)
        doc.save(target,garbage=4,deflate=True,use_objstms=1)
    with pymupdf.open(target) as check:
        if not check.is_pdf or len(check)!=pages:
            raise ValueError('compressed_pdf_validation_failed')


def prepare_attachments(database,sku,output_dir,*,identity_kind='internal_sku',limit_bytes=MAX_ATTACHMENT_BYTES):
    if not isinstance(limit_bytes,int) or limit_bytes<=0:
        raise ValueError('invalid_size_limit')
    product,sources=resolve_files(database,str(sku).strip(),identity_kind)
    name=english_filename(product.get('name_en'),fallback_sku=product['sku'])
    output=Path(output_dir).resolve()
    output.mkdir(parents=True,exist_ok=True)
    if any(output.iterdir()):
        raise ValueError('output_directory_not_empty')
    work=output/'.work'
    work.mkdir()
    copies=[]
    for index,source in enumerate(sources,1):
        path=work/f'Manual {index:02d}.pdf'
        shutil.copyfile(source['path'],path)
        if sha256(path)!=source['sha256']:
            raise ValueError('source_changed_during_copy')
        copies.append(path)
    multiple=len(copies)>1
    filename=name+('.zip' if multiple else '.pdf')
    delivery=output/filename
    def package():
        if multiple:
            with zipfile.ZipFile(delivery,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
                for path in copies:
                    archive.write(path,arcname=f'{name}/{path.name}')
        else:
            shutil.copyfile(copies[0],delivery)
        return delivery.stat().st_size
    compression='zip' if multiple else 'none'
    attempts=[]
    try:
        size=package()
        if size>limit_bytes:
            for profile in ('lossless_pdf',(180,85),(144,80)):
                profile_name=profile if isinstance(profile,str) else f'pdf_images_{profile[0]}dpi_q{profile[1]}'
                failures=[]
                for i,path in enumerate(copies):
                    candidate=work/f'optimized-{i}.pdf'
                    try:
                        optimize_pdf(path,candidate,profile)
                        if candidate.stat().st_size<path.stat().st_size:
                            candidate.replace(path)
                    except Exception as error:
                        failures.append(type(error).__name__)
                    finally:
                        candidate.unlink(missing_ok=True)
                size=package()
                attempts.append(dict(method=profile_name,size_bytes=size,errors=failures))
                compression=profile_name+('+zip' if multiple else '')
                if size<=limit_bytes:
                    break
        if size>limit_bytes:
            delivery.unlink(missing_ok=True)
            raise ValueError('size_limit_unmet')
        # Recheck all originals and final members before declaring them usable.
        if multiple:
            with zipfile.ZipFile(delivery) as archive:
                if archive.testzip() is not None:
                    raise ValueError('zip_validation_failed')
                for path,source in zip(copies,sources,strict=True):
                    with pymupdf.open(stream=archive.read(f'{name}/{path.name}'),filetype='pdf') as doc:
                        if len(doc)!=source['pages']:
                            raise ValueError('page_count_changed')
        for source in sources:
            if sha256(source['path'])!=source['sha256']:
                delivery.unlink(missing_ok=True)
                raise ValueError('source_changed_during_preparation')
        result=dict(preview_only=True,sku=product['sku'],product_name=product['name_en'],
            filename=filename,mime_type='application/zip' if multiple else 'application/pdf',
            size_bytes=size,sha256=sha256(delivery),source_count=len(sources),
            original_size_bytes=sum(s['size'] for s in sources),limit_bytes=limit_bytes,
            compression=compression,attempts=attempts,
            sources=[dict(path=str(s['path']),sha256=s['sha256'],size_bytes=s['size'],pages=s['pages']) for s in sources],
            members=[f'{name}/{p.name}' for p in copies] if multiple else [filename])
        (output/'manifest.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        return result
    finally:
        shutil.rmtree(work)
