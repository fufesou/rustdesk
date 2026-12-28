import hashlib
import io
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path


RELEASE_URL = ('https://github.com/fufesou/RustDeskIddDriver/releases/download/'
               'build_github_ci_test_sign')
DOWNLOAD_TIMEOUT_SECONDS = 30
ARCHIVE_SHA256 = {
    'x64': '6be20c7a1077804ea6f8950aa1960e7cd3d3c3b4c4d40278a06ee901b3b9d5ac',
    'arm64': '438b9e43c9767bcee5f832486ab1ef0b5c75a34006f152f451505888280230b3',
}


def stage_rustdesk_idd(arch, output_dir):
    expected = ARCHIVE_SHA256[arch]
    filename = f'RustDeskIddDriver_{arch}.zip'
    with urllib.request.urlopen(f'{RELEASE_URL}/{filename}', timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f'SHA-256 mismatch for {filename}')

    driver_dir = Path(output_dir) / 'RustDeskIddDriver'
    driver_dir.mkdir(parents=True, exist_ok=True)
    members = ('RustDeskIddDriver/RustDeskIddDriver.inf',
               'RustDeskIddDriver/RustDeskIddDriver.dll',
               'RustDeskIddDriver/rustdeskidddriver.cat',
               'RustDeskIddDriver.cer', f'vc_redist.{arch}.exe', 'README.md')
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for member in members:
            with archive.open(member) as source, (driver_dir / Path(member).name).open('wb') as dest:
                shutil.copyfileobj(source, dest)


if __name__ == '__main__':
    stage_rustdesk_idd(*sys.argv[1:])
