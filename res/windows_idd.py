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
    'x64': '7103d849a97626b74605e20c0a68de643abf4f6348109b908b04c6efe8ed67fd',
    'arm64': '7ea7c3586d7eb036d5c243ff0f51da88d965c64a89e72e56a54a9b4239ca65ce',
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
