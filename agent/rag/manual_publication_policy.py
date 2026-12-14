"""Content-based exclusions for the manual knowledge index."""

import hashlib
from pathlib import Path

EXCLUDED_MANUAL_SHA256 = frozenset({
    # 高压通用说明书.pdf
    '9d43b04231ae790dc6e02785d008c274db0f92e0737a10b8e0e307ee56cfb48e',
    # 高压通用说明书 背面.pdf
    '8ac7f64313f1fe4b294ddb27df0a120c2b29060280ade0855782f4d257f24856',
})


def is_excluded_pdf(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest() in EXCLUDED_MANUAL_SHA256
