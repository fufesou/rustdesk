"""Compile the page fixture in the pinned RemotePage library, without modifying app code."""

from pathlib import Path
import re
import sys


def prepare(app, output):
    fixtures = Path(__file__).parent
    page = app / "lib/desktop/pages/remote_page.dart"
    # Imports in the original page are relative to lib/desktop/pages.
    def relocate(match):
        source = (page.parent / match[1]).resolve().relative_to((app / "lib").resolve())
        return f"import 'package:flutter_hbb/{source.as_posix()}';"

    source = re.sub(
        r"^import '([^':]+)';", relocate, page.read_text(encoding="utf-8"), flags=re.M
    )
    template = (fixtures / "image_exit_test.dart").read_text(encoding="utf-8")
    marker = "import 'package:flutter_hbb/desktop/pages/remote_page.dart';"
    if template.count(marker) != 1:
        raise ValueError("The image exit test requires exactly one RemotePage import")
    output.mkdir(parents=True, exist_ok=True)
    (output / "pr118_image_exit_test.dart").write_text(template.replace(marker, source), encoding="utf-8")
    (output / "pr118_desktop_test.dart").write_bytes((fixtures / "desktop_test.dart").read_bytes())


if __name__ == "__main__":
    prepare(Path(sys.argv[1]), Path(sys.argv[2]))
