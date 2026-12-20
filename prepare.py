"""Prepare isolated native builds and a second set with test-only IOCP delivery."""
import hashlib
import shutil
import tarfile
import urllib.request
from pathlib import Path

CRATES = {
    "1.0.3": "2886843bf800fba2e3377cff24abf6379b4c4d5c6681eaf9ea5b0d15090450bd",
    "1.2.6": "2cdc282e00476816b4c0672d24e3cbf09caf9fef4916d8910fd9ffcefaebdc0b",
}
PIPE = Path("src/sys/windows/named_pipe.rs")
BLOB = "3ccc8eaa3227b354e3343b806003b9614eefcffd"

# Adapted from the experiment at tokio-rs/mio#2058 (issuecomment-7244841002).
# Only a direct ReadFile error enters here. A real pending read already owns its IOCP packet.
POST = r"""
            if err.raw_os_error() == Some(ERROR_PIPE_LISTENING as i32) {
                const STATUS_PIPE_LISTENING: usize = 0xC00000B3;
                const PIPE_COMPLETION_KEY: usize = 1;
                let delay = std::env::args().nth(1).expect("missing test delay")
                    .parse::<u64>().expect("invalid test delay");
                let port = emu_port.expect("missing completion port");
                (*overlapped).Internal = STATUS_PIPE_LISTENING;
                let packet = CompletionStatus::new(0, PIPE_COMPLETION_KEY, overlapped.cast());
                if delay == 0 {
                    port.post(packet)?;
                } else {
                    std::thread::spawn(move || {
                        std::thread::sleep(std::time::Duration::from_millis(delay));
                        port.post(packet).expect("test completion failed");
                    });
                }
                eprintln!("probe: posted 536");
                return Ok(RETURN_VALUE);
            }"""


def instrument(source, old):
    start = source.index("unsafe fn read_overlapped(")
    pointer = "overlapped: *mut OVERLAPPED,"
    pos = source.index(pointer, start) + len(pointer)
    source = source[:pos] + "\n        emu_port: Option<Arc<CompletionPort>>," + source[pos:]
    marker = "let err = io::Error::last_os_error();"
    pos = source.index(marker, source.index("ReadFile(", start)) + len(marker)
    snippet = POST.replace("RETURN_VALUE", "None" if old else "()")
    source = source[:pos] + snippet + source[pos:]
    pos = source.index("fn schedule_read(")
    borrow = "let e = unsafe {" if old else "let res = unsafe {"
    pos = source.index(borrow, pos)
    source = source[:pos] + "let emu_port = io.cp.clone();\n        " + source[pos:]
    call = source.index("me.read_overlapped(", pos)
    end = source.index("\n", call) - 1
    if source[end] != ")" or source.count("me.read_overlapped(") != 1:
        raise ValueError("unexpected call to read_overlapped")
    return source[:end] + ", emu_port" + source[end:]


def prepare(case, version, injected):
    name = ("posted-" if injected else "native-") + case
    target = Path(name)
    target.mkdir()
    shutil.copytree(f"mio-{version}", target / "mio")
    source = target / "mio" / PIPE
    if case == "backport":
        content = (Path("backport") / PIPE).read_bytes().replace(b"\r\n", b"\n")
        header = f"blob {len(content)}\0".encode()
        if hashlib.sha1(header + content).hexdigest() != BLOB:
            raise ValueError("backport mismatch")
        source.write_bytes(content)
    if injected:
        source.write_text(instrument(source.read_text(), version == "1.0.3"), newline="\n")
    manifest = Path("Cargo.toml").read_text().replace("=1.0.3", "=" + version)
    manifest = manifest.replace('"probe.rs"', '"../probe.rs"')
    manifest += '\n[patch.crates-io]\nmio = { path = "mio" }\n'
    (target / "Cargo.toml").write_text(manifest)


if __name__ == "__main__":
    for version, checksum in CRATES.items():
        archive = Path(f"mio-{version}.crate")
        urllib.request.urlretrieve(f"https://static.crates.io/crates/mio/{archive}", archive)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != checksum:
            raise ValueError("Mio package mismatch")
        with tarfile.open(archive) as package:
            package.extractall(filter="data")
    for case, version in [("stock", "1.0.3"), ("backport", "1.0.3"), ("latest", "1.2.6")]:
        prepare(case, version, False)
        prepare(case, version, True)
