#!/usr/bin/env bash
set -euo pipefail

# Use the PR's capture binding and peer model for both Android builds.
fixture="$1"
grep -Fxq 'void main() {' "$fixture"
grep -Fxq 'class _Cursor extends Fake implements CursorModel {' "$fixture"
grep -Fxq '  final _Cursor cursorModel = _Cursor();' "$fixture"
{
  echo "import 'dart:ffi' show DynamicLibrary;"
  echo "import 'dart:io' show Platform;"
  echo "import 'package:flutter_hbb/common/widgets/remote_input.dart';"
  # Android updates the local cursor even when no keyboard overlay is open.
  sed '/^void main() {/,$d
       /^class _Cursor extends Fake implements CursorModel {/,/^}/d
       s/  final _Cursor cursorModel = _Cursor();/  late final CursorModel cursorModel = CursorModel(WeakReference(this));/
  ' "$fixture"
  cat <<'DART'
class _AndroidCapture extends _Binding {
  static final _native = RustdeskImpl(DynamicLibrary.open('librustdesk.so'));

  @override
  int versionToNumber({required String v, dynamic hint}) =>
      _native.versionToNumber(v: v, hint: hint);
}

const _point = Offset(120, 130);
const _mouse = PointerDeviceKind.mouse;
const _version = '1.5.5';

Future<void> _waitForCanvas(GlobalKey key) async {
  // runApp schedules root attachment. The first frame can precede this canvas.
  while (true) {
    await WidgetsBinding.instance.endOfFrame;
    final box = key.currentContext?.findRenderObject();
    if (box is RenderBox && box.hasSize && box.size.contains(_point)) return;
  }
}

void _send(int id, bool cancel) {
  final binding = WidgetsBinding.instance;
  binding.handlePointerEvent(PointerDownEvent(
      kind: _mouse, pointer: id, position: _point, buttons: kPrimaryMouseButton));
  binding.handlePointerEvent(cancel
      ? PointerCancelEvent(kind: _mouse, pointer: id, position: _point)
      : PointerUpEvent(kind: _mouse, pointer: id, position: _point));
}

Future<void> _observe(int id, bool relative, bool cancel) async {
  final capture = _AndroidCapture();
  platformFFI.setBindingForTesting(capture);
  final session = _Session();
  session.ffiModel.pi.platform = kPeerPlatformWindows;
  session.ffiModel.pi.version = _version;
  final input = InputModel(WeakReference(session));
  if (relative && !input.setRelativeMouseMode(true)) {
    throw StateError('Cannot enable relative input');
  }
  if (input.relativeMouseMode.value != relative) throw StateError('Wrong mode');
  final seen = <String>[];
  final canvas = GlobalKey();
  runApp(Listener(
    key: canvas,
    onPointerDown: (_) => seen.add('down'),
    onPointerUp: (_) => seen.add('up'),
    onPointerCancel: (_) => seen.add('cancel'),
    child: RawPointerMouseRegion(
        inputModel: input, child: const ColoredBox(color: Color(0xff000000))),
  ));
  await _waitForCanvas(canvas);
  _send(id, cancel);
  await Future<void>.delayed(Duration.zero);
  final end = cancel ? 'cancel' : 'up';
  if (seen.join(' ') != 'down $end') throw StateError('Unexpected pointer events $seen');
  if (session.ffiModel.pi.version != _version) throw StateError('Peer version changed');
  final mode = relative ? 'relative' : 'absolute';
  print('RD_BUTTON $mode $end ${jsonEncode(capture.buttons)}');
}

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  if (!Platform.isAndroid) throw StateError('Run in the Android APK');
  var pointer = 0;
  for (final cancel in [false, true]) {
    for (final relative in [false, true]) {
      await _observe(++pointer, relative, cancel);
    }
  }
  print('RD_BUTTON done');
}
DART
} > test/relative_buttons_test.dart
