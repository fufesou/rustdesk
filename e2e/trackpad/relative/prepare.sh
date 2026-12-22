#!/usr/bin/env bash
set -euo pipefail

# Frozen capture from test/android_mouse_cancel_test.dart at 3c5f7cdbb.
# The PR removed that fixture in 89d1f87d5. Keep the Android inputs identical.
cat > test/relative_buttons_test.dart <<'DART'
import 'dart:ffi' show DynamicLibrary;
import 'dart:io' show Platform;
import 'package:flutter_hbb/common/widgets/remote_input.dart';
import 'dart:convert';

import 'package:flutter/gestures.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_hbb/common.dart' show SessionID;
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/input_model.dart';
import 'package:flutter_hbb/models/model.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:uuid/uuid.dart';

class _Binding extends Fake implements RustdeskImpl {
  final buttons = <String>[];

  @override
  Future<void> sessionSendMouse(
      {required SessionID sessionId, required String msg, dynamic hint}) async {
    final event = jsonDecode(msg);
    if (event['type'] == 'up' || event['type'] == 'down') {
      buttons.add("${event['type']} ${event['buttons']}");
    }
  }
}

class _Display extends FfiModel {
  _Display(FFI session) : super(WeakReference(session));

  @override
  Rect get rect => const Rect.fromLTWH(0, 0, 800, 600);
}


class _Session extends Fake implements FFI {
  @override
  final id = '';
  @override
  final SessionID sessionId = const Uuid().v4obj();
  @override
  final connType = ConnType.defaultConn;
  @override
  late final ffiModel = _Display(this);
  @override
  late final canvasModel = CanvasModel(WeakReference(this));
  @override
  late final CursorModel cursorModel = CursorModel(WeakReference(this));
}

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
