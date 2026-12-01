import base64
import hashlib
import concurrent.futures
import shutil
import tempfile
import time
import urllib.error
import json
import os
import re
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

version = os.environ['RELEASE_VERSION']
if not re.fullmatch(r'\d+\.\d+\.\d+', version):
    raise ValueError('Invalid version')
suffixes = ['windows-x64.exe', 'macos-x64.dmg', 'macos-arm64.dmg',
            'linux-amd64.deb', 'linux-x64.tar.gz', 'linux-arm64.deb',
            'linux-arm64.tar.gz', 'android.apk', 'ios-simulator.zip']
packages = {f'ThinkFromHere-{version}-{suffix}' for suffix in suffixes}
expected = packages | {name + '.sha256' for name in packages}
destination = Path('release')
destination.mkdir()


def collect(artifact):
    url = artifact['url']
    print('::add-mask::' + url, flush=True)
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != 'https' or not parsed.hostname or not parsed.hostname.endswith(('.blob.core.windows.net', '.actions.githubusercontent.com')):
        raise ValueError('Unexpected artifact host')
    with tempfile.TemporaryFile() as archive:
        for attempt in range(6):
            try:
                with urllib.request.urlopen(url, timeout=180) as response:
                    shutil.copyfileobj(response, archive, 1024 * 1024)
                break
            except urllib.error.HTTPError as error:
                if error.code not in (429, 500, 502, 503, 504) or attempt == 5:
                    raise
                print(f"Retrying {artifact['name']} after HTTP {error.code}", flush=True)
                time.sleep(min(60, 5 * 2**attempt))
                archive.seek(0)
                archive.truncate()
        archive.seek(0)
        if 'sha256:' + hashlib.file_digest(archive, 'sha256').hexdigest() != artifact['digest']:
            raise ValueError('Artifact SHA-256 mismatch: ' + artifact['name'])
        archive.seek(0)
        with zipfile.ZipFile(archive) as bundle:
            for member in bundle.infolist():
                if member.is_dir():
                    continue
                name = member.filename
                if name not in expected:
                    raise ValueError('Unexpected artifact member: ' + name)
                with bundle.open(member) as source, (destination / name).open('xb') as output:
                    shutil.copyfileobj(source, output)
    print('Verified artifact: ' + artifact['name'], flush=True)


with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
    list(pool.map(collect, json.loads(os.environ['RELEASE_ARTIFACTS'])))

if {p.name for p in destination.iterdir() if not p.name.endswith('.sha256')} != packages:
    raise ValueError('Incomplete platform set')
for name in sorted(packages):
    digest = hashlib.file_digest((destination / name).open('rb'), 'sha256').hexdigest()
    checksum = destination / (name + '.sha256')
    if checksum.exists():
        parts = checksum.read_text().strip().split(maxsplit=1)
        if len(parts) != 2 or parts[0] != digest or parts[1].lstrip('*') != name:
            raise ValueError('Package checksum mismatch: ' + name)
    checksum.write_text(f'{digest}  {name}\n')
    print(f'{digest}  {name}', flush=True)

# The mirror uploader needs content-bound PUT signatures. Compute the signing
# metadata on the runner where the verified release bytes are already present.
mirror_files = []
for file in sorted(destination.iterdir()):
    with file.open('rb') as source:
        md5 = hashlib.file_digest(source, 'md5').digest()
    mirror_files.append({'name': file.name, 'size': file.stat().st_size,
                         'md5': base64.b64encode(md5).decode('ascii')})
print('Mirror signing metadata ' + json.dumps(mirror_files, separators=(',', ':')))
