"""Check how the released protocol reads the candidate's real AppKit captures."""

import os
from pathlib import Path
import subprocess
import sys


TEST = "platform::macos::pr80_cursor_test::appkit_cursor_artwork_at_one_and_two_x"
CASES = ("arrow", "ibeam", "hand", "resize")
LEGACY_FIELDS = (b"id:", b"width:", b"height:", b"hotx:", b"hoty:", b"colors:")


def legacy_fields(schema, packet):
    output = subprocess.check_output(["protoc", f"-I{schema.parent}", "--decode=hbb.CursorData", schema.name],
                                     input=packet.read_bytes(), timeout=10)
    fields = [line for line in output.splitlines() if line.startswith(LEGACY_FIELDS)]
    if not all(any(line.startswith(key) for line in fields) for key in (b"width:", b"height:", b"colors:")):
        raise AssertionError(f"Released decoder did not find the bitmap in {packet.name}")
    return fields


def run(binary, schema):
    folder = Path(os.environ["PR80_MACOS_RESULTS"])
    folder.mkdir()
    result = subprocess.run([binary, TEST, "--exact", "--nocapture"], timeout=60,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    print(result.stdout, flush=True)
    result.check_returncode()
    if "1 passed; 0 failed" not in result.stdout:
        raise AssertionError("The native macOS cursor test did not run")
    for name in CASES:
        original, retina = (legacy_fields(schema, folder / f"{name}-{density}.pb") for density in ("1x", "2x"))
        if original != retina:
            raise AssertionError(f"Released decoder saw different legacy pixels, dimensions or hotspot for {name}")
        print(f"RustDesk 1.4.9 schema decoded identical legacy artwork and hotspot for {name}")


if __name__ == "__main__":
    run(sys.argv[1], Path(sys.argv[2]).resolve())
