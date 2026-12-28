import 'dart:convert';
import 'dart:io';
import 'dart:ui' as ui;

import 'package:flutter/gestures.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/input_model.dart';
import 'package:flutter_hbb/models/model.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:uuid/uuid.dart';

const _screen = ui.Size(3840, 2160);
const _view = ui.Size(520, 600);

class _Packets extends Fake implements RustdeskImpl {
  final events = <String>[];
  final scales = <int>[];

  @override
  Future<void> sessionSendPointer(
      {required SessionID sessionId, required String msg, dynamic hint}) async {
    final event = jsonDecode(msg)['v'];
    if (event['t'] == 'scale') scales.add(event['v'] as int);
  }

  @override
  Future<void> sessionSendMouse(
      {required SessionID sessionId, required String msg, dynamic hint}) async {
    final e = jsonDecode(msg);
    events.add((e['type'] ?? '') == ''
        ? "move ${e['x']} ${e['y']}"
        : "${e['type']} ${e['buttons']}");
  }
}

class _Windows extends FfiModel {
  _Windows(FFI owner) : super(WeakReference(owner)) {
    pi.platform = kPeerPlatformWindows;
  }
  @override
  ui.Rect get rect => ui.Offset.zero & _screen;
}

class _Image extends Fake implements ImageModel {
  @override
  late final ui.Image image;
}

class _Canvas extends CanvasModel {
  _Canvas(FFI owner) : super(WeakReference(owner));

  @override
  ui.Size getSize() => _view;
}

class _Session extends Fake implements FFI {
  @override
  final id = 'windows';
  @override
  final sessionId = const Uuid().v4obj();
  @override
  ConnType connType = ConnType.defaultConn;
  @override
  late final ffiModel = _Windows(this);
  @override
  final _Image imageModel = _Image();
  @override
  late final canvasModel = _Canvas(this);
  @override
  late final cursorModel = CursorModel(WeakReference<FFI>(this));
  @override
  late final inputModel = InputModel(WeakReference<FFI>(this));
}

void main() {
  testWidgets('Windows keeps remote trackpad zoom and existing mouse routing',
      (tester) async {
    expect(isIOS, isTrue);
    tester.view.devicePixelRatio = 2;
    tester.view.physicalSize = _view * 2;
    addTearDown(tester.view.reset);
    final packets = _Packets();
    platformFFI.setBindingForTesting(packets);
    final session = _Session();
    final recorder = ui.PictureRecorder();
    ui.Canvas(recorder);
    final picture = recorder.endRecording();
    session.imageModel.image = picture.toImageSync(1, 1);
    picture.dispose();
    addTearDown(session.imageModel.image.dispose);
    final scale = _view.width / _screen.width;
    session.canvasModel
      ..updateSize()
      ..update(0, (_view.height - _screen.height * scale) / 2, scale);
    expect(session.canvasModel.size, _view);
    final at = _view.center(ui.Offset.zero);
    final input = session.inputModel;
    final trackpad = TestPointer(1, ui.PointerDeviceKind.trackpad);
    input.onPointerPanZoomStart(trackpad.panZoomStart(at));
    input.onPointerPanZoomUpdate(trackpad.panZoomUpdate(at, scale: 1.25));
    input.onPointerPanZoomEnd(trackpad.panZoomEnd());
    expect(session.canvasModel.scale, scale);
    expect(packets.scales, [250, 0]);

    final mouse = TestPointer(2, ui.PointerDeviceKind.mouse);
    input.onPointHoverImage(mouse.hover(at));
    packets.events.clear();
    input.onPointDownImage(mouse.down(at));
    input.onPointUpImage(mouse.up());
    expect(packets.events, ['down left', 'up left']);
    packets.events.clear();

    // An iPad hover can release the button before a synthetic move with
    // stale buttons. Only the separate #17892 patch changes this sequence.
    input.onPointDownImage(mouse.down(at));
    input.onPointHoverImage(
        PointerHoverEvent(kind: ui.PointerDeviceKind.mouse, position: at));
    input.onPointMoveImage(PointerMoveEvent(
        kind: ui.PointerDeviceKind.mouse,
        position: at,
        buttons: 1,
        synthesized: true));
    input.onPointUpImage(PointerUpEvent(
        kind: ui.PointerDeviceKind.mouse, position: at, buttons: 1));
    final combined = Platform.environment['WITH_17892'] == 'true';
    final mouseButtons = packets.events.where((e) => !e.startsWith('move '));
    print('Stale-button trace with #17892=$combined: $mouseButtons');
    const pair = ['down left', 'up left'];
    expect(mouseButtons, [...pair, if (!combined) ...pair]);
  });
}
