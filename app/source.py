"""
Verify source files and recover the original Kaggle archive if requested.
"""
import csv
import hashlib
import os
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

URL = 'https://www.kaggle.com/api/v1/datasets/download/garystafford/environmental-sensor-data-132k'
SHA256 = '811ffbf210c8c454f328b95f7e8affc0ce031fdee927a8dfb76035b7e3334287'


def download_source(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Verify the exact dataset version before making it available to the importer.
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        archive = Path(tmp) / 'data.zip'
        candidate = Path(tmp) / 'iot_telemetry_data.csv'
        with urllib.request.urlopen(URL, timeout=120) as response, archive.open('wb') as f:
            shutil.copyfileobj(response, f)
        with zipfile.ZipFile(archive) as z:
            matches = [n for n in z.namelist() if Path(n).name == candidate.name]
            if len(matches) != 1:
                raise ValueError('Expected exactly one telemetry CSV in the archive')
            with z.open(matches[0]) as src, candidate.open('wb') as dest:
                shutil.copyfileobj(src, dest)
        with candidate.open('rb') as f:
            if hashlib.file_digest(f, 'sha256').hexdigest() != SHA256:
                raise ValueError('Downloaded CSV differs from the reviewed dataset')
        candidate.replace(path)


def inspect_source(path):
    """Measure the delivery independently so an interruption can report unread rows."""
    if (not path.exists() and path.name == 'iot_telemetry_data.csv'
            and os.getenv('DOWNLOAD_DATA_IF_MISSING', '0') == '1'):
        download_source(path)
    with path.open('rb') as file:
        checksum = hashlib.file_digest(file, 'sha256').hexdigest()
    with path.open(encoding='utf-8-sig', newline='') as file:
        rows = csv.reader(file, strict=True)
        next(rows, None)
        total = sum(1 for row in rows if row)
    if not total:
        raise ValueError('the input file has no readings')
    return {'source_sha256': checksum, 'source_total': total}
