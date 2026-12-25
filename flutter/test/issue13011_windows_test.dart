import 'dart:convert';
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
  final id = 'edge';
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
  testWidgets('iOS Mouse Mode keeps the Windows endpoint at 520 / 3840',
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
    final mouse = TestPointer(1, ui.PointerDeviceKind.mouse);
    final at = _view.center(ui.Offset.zero);
    final input = session.inputModel;
    input.onPointHoverImage(mouse.hover(at));
    await session.cursorModel.updatePan(const ui.Offset(300, 0), at, false);
    expect(packets.events.last, 'move 3840 1080');
    packets.events.clear();
    input.onPointDownImage(mouse.down(at));
    input.onPointUpImage(mouse.up());
    expect(packets.events, ['down left', 'up left']);
    packets.events.clear();

    final end = at.translate(0, 40);
    input.onPointDownImage(mouse.down(at));
    input.onPointMoveImage(mouse.move(end));
    input.onPointUpImage(mouse.up());
    input.onPointDownImage(mouse.down(end));
    input.onPointUpImage(mouse.up());
    expect(packets.events,
        ['down left', 'move 3840 1375', 'up left', 'down left', 'up left']);

    // A second press must leave the next swipe at the virtual cursor.
    await session.cursorModel.updatePan(const ui.Offset(-20, 0), end, false);
    expect(packets.events.last, 'move 3692 1375');
  });
}
