"""Trace one real Release drop on a disposable desktop without publishing paths."""

from pathlib import Path
import re

EMFILE = "RD_FILE_LIMIT EMFILE"


def instrument(trace, plugin):
    dart = plugin.parents[2] / "lib/src"
    channel, target = dart / "channel.dart", dart / "drop_target.dart"
    remote = Path("lib/desktop/pages/remote_page.dart")
    common = Path("lib/common.dart")
    trace(plugin, "group.notify(queue: .main) {",
          r'_ = fputs("RD_DROP swift_urls \(urls.count)\n", stderr)')
    for path in (channel, target, remote):
        marker = "import 'dart:async';" if path == remote else "import 'package:flutter/widgets.dart';"
        trace(path, marker, "import 'dart:io' as probe;")
    trace(channel, 'case "performOperation":',
          """probe.stderr.writeln('RD_DROP dart_channel offset=${_offset != null} listeners=${_listeners.length}');""")
    trace(target, "bool inBounds = renderBox.paintBounds.contains(position);",
          """if (event is DropDoneEvent) probe.stderr.writeln(
            'RD_DROP target bounds=$inBounds idle=${_status == _DragTargetStatus.idle}');""")
    trace(remote, "void _dropFiles(BuildContext context, DropDoneDetails details) {",
          """probe.stderr.writeln('RD_DROP flutter selected=$_isSelectedTab '
            'blocked=${_blockableOverlayState.middleBlocked.value} files=${details.files.length}');""")
    for marker, stage in (
        ("final location = details.globalPosition;", "allowed"),
        ("if (!hit.path.any((entry) => entry.target == canvas)) return;", "hit_canvas"),
        ("model.rect?.contains(Offset(point.x.toDouble(), point.y.toDouble())) !=\n"
         "            true) {\n      return;\n    }", "valid_point"),
    ):
        trace(remote, marker, f"probe.stderr.writeln('RD_DROP {stage}');")
    trace(common, "int? submitTimeout}) {\n  dialogManager.dismissAll();",
          """if (type == 'custom-error') probe.stderr.writeln('RD_DROP dialog_error $text');""")
    trace(common, "Widget msgboxContent(String type, String title, String text) {",
          """if (type == 'custom-error') {
            WidgetsBinding.instance.addPostFrameCallback((_) => probe.stderr.writeln('RD_DROP dialog_frame'));
          }""")
    trace_transfer(trace)


def trace_transfer(trace):
    client = Path("../src/client/io_loop/drop_files.rs")
    finder = Path("../libs/clipboard/src/platform/unix/macos/file_drop.rs")
    trace(client, "fn start_drop(&mut self, paths: Vec<String>, x: i32, y: i32) {",
          'eprintln!("RD_DROP viewer_start");')
    trace(client, "tx.send(Data::Message(packet(id, Union::Start(start))))?;",
          'eprintln!("RD_DROP offer_queued");')
    trace(client, "fn drop_error(&self, error: &str) {", 'eprintln!("RD_DROP viewer_error {error}");')
    trace(Path("../src/server/connection.rs"), "Some(message::Union::FileDrop(request)) => {",
          """if matches!(&request.union, Some(file_drop::Union::Start(_))) {
              eprintln!("RD_DROP host_offer");
          }""")
    trace(Path("../src/ui_cm_interface.rs"), "let request = FileDrop::parse_from_tokio_bytes(&bytes)?;",
          """if matches!(&request.union, Some(file_drop::Union::Start(_))) {
              eprintln!("RD_DROP manager_offer");
          }""")
    trace(finder, "fn perform(start: FileDropStart, reader: &mut Reader) -> ResultType<()> {",
          'eprintln!("RD_DROP finder_start");')
    native = finder.with_suffix(".m")
    trace(native, "#import <AppKit/AppKit.h>", "#include <stdio.h>")
    trace(native, "error = [drop start];",
          r'fprintf(stderr, "RD_DROP native_start ok=%d\n", error == NULL);')
    trace(native, "self.accepted = (operation & NSDragOperationCopy) != 0;",
          r'fprintf(stderr, "RD_DROP native_end copy=%d\n", (int)self.accepted);')
    trace(finder, "let transfer = &mut *context.cast::<Transfer>();",
          'eprintln!("RD_DROP finder_request");')
    trace(finder, "let error = unsafe { rd_finder_drop(&offer) };",
          'eprintln!("RD_DROP finder_return ok={}", error.is_null() && reader.error.is_none());')


def report(data):
    stages = ("swift_urls", "dart_channel", "target", "flutter", "allowed", "hit_canvas",
              "valid_point", "viewer_start", "offer_queued", "host_offer", "manager_offer",
              "finder_start", "native_start", "native_end", "finder_request", "finder_return",
              "viewer_error", "dialog_error",
              "dialog_frame")
    for stage in stages:
        events = re.findall(r"RD_DROP " + stage + r"\b([^\r\n]*)", data)
        print("Drop stage", stage, len(events))
        for detail in events:
            if not detail.strip():
                continue
            # Keep the original in the runner's private log. Do not publish OS paths or identifiers.
            safe = re.sub(r"\S*[/\\]\S*|\b\d{5,}\b", "<redacted>", detail.strip())
            print("Drop detail", stage, safe[:160])


def displayed_error(data):
    return EMFILE in data or ("RD_DROP viewer_error" in data and "RD_DROP dialog_frame" in data)
