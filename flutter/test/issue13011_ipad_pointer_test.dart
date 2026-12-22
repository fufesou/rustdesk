import 'dart:async';
import 'dart:convert';
import 'dart:ffi' show DynamicLibrary;
import 'dart:io';
import 'dart:ui' as ui;

import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/mobile/pages/remote_page.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';

const endpoint = '127.0.0.1:21118';
const viewport = Size(800, 600);
const resize = Offset(32, 0);
const center = Offset(400, 300);
const spread = Offset(90, 0);
const increment = Offset(16, 0);
const steps = 4;
const frame = Duration(milliseconds: 16);
const buttonHold = Duration(milliseconds: 120);
const clickPoint = Offset(520, 340);
const deliveryLimit = Duration(seconds: 8);
const afterClick = Duration(milliseconds: 900);
const loginLimit = Duration(seconds: 35);
const suiteLimit = Duration(seconds: 60);
const initialScale = 1.0;
const trackpadScale = 1.25;
const trackpadDevice = 99;
final env = Platform.environment;
final results = File(env['RESULTS']!);
final canvas = gFFI.canvasModel;

void record(String line) =>
    results.writeAsStringSync('$line\n', mode: FileMode.append, flush: true);

class _Sender extends RustdeskImpl {
  _Sender(DynamicLibrary lib) : super.raw(RustdeskPlatform(lib));

  final scales = <int>[];
  final buttons = <String>[];

  @override
  Future<void> sessionSendPointer(
      {required SessionID sessionId, required String msg, dynamic hint}) {
    final value = jsonDecode(msg)['v'];
    if (value['t'] == 'scale') scales.add(value['v'] as int);
    return super.sessionSendPointer(sessionId: sessionId, msg: msg, hint: hint);
  }

  @override
  Future<void> sessionSendMouse(
      {required SessionID sessionId, required String msg, dynamic hint}) {
    final event = jsonDecode(msg);
    if (event['type'] == 'down' || event['type'] == 'up') {
      buttons.add("${event['buttons']}:${event['type']}");
    }
    return super.sessionSendMouse(sessionId: sessionId, msg: msg, hint: hint);
  }
}

class _Session {
  final id = gFFI.sessionId;
  final ready = Completer<void>();
  late final StreamSubscription<EventToUI> events;
  bool direct = false;

  Future<void> connect() async {
    await bind.mainInit(appDir: env['RUNNER_TEMP']!, customClientConfig: '');
    gFFI.id = endpoint;
    final error = bind.sessionAddSync(
        sessionId: id,
        id: endpoint,
        isFileTransfer: false,
        isViewCamera: false,
        isPortForward: false,
        isRdp: false,
        isTerminal: false,
        switchUuid: '',
        forceRelay: false,
        password:
            File("${env['TRACE_DIR']}/password").readAsStringSync().trim(),
        isSharedPassword: false,
        loginMethod: '');
    expect(error, isEmpty);
    events = bind
        .sessionStart(sessionId: id, id: endpoint)
        .listen(receive, onError: ready.completeError);
    await ready.future.timeout(loginLimit);
    expect(direct, isTrue);
    expect(gFFI.ffiModel.pi.platform, kPeerPlatformMacOS);
    expect(gFFI.ffiModel.pi.version, env['HOST_VERSION']);
    expect(gFFI.ffiModel.keyboard, isTrue);
    const follow = 'follow-remote-cursor';
    expect(
        bind.sessionGetToggleOptionSync(sessionId: id, arg: follow), isFalse);
    record(
        'Direct Mac session, $follow off, display=${gFFI.ffiModel.rect?.size}');
    await gFFI.inputModel.moveMouse(center.dx, center.dy);
    await _waitForMacHover(center);
  }

  Future<void> receive(EventToUI event) async {
    if (event is EventToUI_Rgba) {
      bind.sessionNextRgba(sessionId: id, display: event.field0);
    }
    if (event is! EventToUI_Event || event.field0 == 'close') return;
    final msg = jsonDecode(event.field0) as Map<String, dynamic>;
    if (msg['name'] == 'connection_ready') direct = msg['direct'] == 'true';
    if (msg['name'] == 'permission' && msg.containsKey('keyboard')) {
      record("Peer keyboard permission: ${msg['keyboard']}");
      expect(msg['keyboard'], 'true', reason: 'Host keyboard permission');
    }
    if (msg['name'] == 'msgbox' && msg['type'] == 'error') {
      final error = StateError('Mac session reported an error');
      if (ready.isCompleted) throw error;
      ready.completeError(error);
    }
    if (msg['name'] == 'peer_info' && !ready.isCompleted) {
      try {
        await gFFI.ffiModel.handlePeerInfo(msg, endpoint, false);
        await gFFI.ffiModel.updateCurDisplay(id);
        ready.complete();
      } catch (error, stack) {
        ready.completeError(error, stack);
      }
    }
  }

  Future<void> close() async {
    await bind.sessionClose(sessionId: id);
    // The bridge stream can wait for another native event after the session closes.
    unawaited(events.cancel());
  }
}

Future<void> mount(WidgetTester tester) async {
  tester.view.devicePixelRatio = 1;
  tester.view.physicalSize = viewport;
  // A display-sized test surface keeps desktop pixels out of the evidence.
  final picture = ui.PictureRecorder();
  final display = gFFI.ffiModel.rect!;
  ui.Canvas(picture).drawRect(Offset.zero & display.size, Paint());
  final target = picture.endRecording();
  await gFFI.imageModel.update(
      target.toImageSync(display.width.toInt(), display.height.toInt()));
  target.dispose();
  await tester.pumpWidget(MaterialApp(
    home: ChangeNotifierProvider.value(
      value: gFFI.ffiModel,
      child: RemotePage(id: endpoint),
    ),
  ));
  await tester.pump(kDoubleTapTimeout);
  canvas.updateSize();
  expect(canvas.locked, isFalse);
  expect(canvas.getDisplayWidth(), greaterThan(viewport.width));
}

Future<bool> pinch(WidgetTester tester, String label) async {
  canvas.update(0, 0, initialScale);
  await tester.pump();
  final before = canvas.scale;
  final left = await tester.startGesture(center - spread);
  final right = await tester.startGesture(center + spread);
  await tester.pump(frame);
  for (var i = 0; i < steps; i++) {
    await left.moveBy(-increment);
    await right.moveBy(increment);
    await tester.pump(frame);
  }
  await left.up();
  await right.up();
  await tester.pump(kDoubleTapTimeout);
  final zoomed = canvas.scale > before;
  record('$label: $before -> ${canvas.scale}');
  return zoomed;
}

Future<void> _checkTrackpad(WidgetTester tester, _Sender sender) async {
  final pad = TestPointer(trackpadDevice, PointerDeviceKind.trackpad);
  canvas.update(0, 0, initialScale);
  sender.scales.clear();
  await tester.sendEventToBinding(pad.panZoomStart(center));
  await tester
      .sendEventToBinding(pad.panZoomUpdate(center, scale: trackpadScale));
  await tester.sendEventToBinding(pad.panZoomEnd());
  await tester.pump(kDoubleTapTimeout);
  record(
      'Trackpad scale=$trackpadScale local=${canvas.scale} sent=${sender.scales}');
  expect(sender.scales, [greaterThan(0), 0]);
  expect(canvas.scale, initialScale);
}

Future<void> _waitForMac(String label, bool Function() delivered) async {
  final elapsed = Stopwatch()..start();
  while (!delivered()) {
    if (elapsed.elapsed > deliveryLimit) throw TimeoutException(label);
    await Future<void>.delayed(frame);
  }
  record(label);
}

Future<void> _waitForMacHover(Offset point) {
  final log = File("${env['TRACE_DIR']}/mouse-order.txt");
  final x = (point.dx / gFFI.ffiModel.pi.displays.first.scale).floor();
  bool reached(String s) => s.startsWith('move ') && s.endsWith(' $x');
  return _waitForMac(
      'Mac cursor reached x=$x', () => log.readAsLinesSync().any(reached));
}

Future<void> _resizeTo(WidgetTester tester, Size size) async {
  tester.view.physicalSize = size;
  await tester.pump();
  canvas.updateSize();
}

Future<void> _exercise(WidgetTester tester, _Sender sender) async {
  expect(await pinch(tester, 'Touch only'), isTrue);
  canvas.update(0, 0, initialScale);
  final mouse = await tester.createGesture(kind: PointerDeviceKind.mouse);
  await mouse.addPointer(location: center - spread);
  await mouse.moveTo(center);
  await tester.pump();
  final offset = canvas.x;
  await mouse.moveTo(center + spread);
  await tester.pump();
  record('Hover with follow off: x=$offset -> ${canvas.x}');
  expect(canvas.x, lessThan(offset));
  expect(await pinch(tester, 'Hover without resize'), isTrue);
  await mouse.moveTo(center);
  await _resizeTo(tester, viewport + resize);
  final first = await pinch(tester, 'Hover and resize, first pinch');
  final repeat = await pinch(tester, 'Hover and resize, repeat pinch');
  await mouse.moveTo(center - spread);
  await _resizeTo(tester, viewport);
  await _checkTrackpad(tester, sender);
  sender.buttons.clear();
  await tester.runAsync(() async {
    await mouse.moveTo(clickPoint);
    await _waitForMacHover(clickPoint);
    final target = File("${env['RUNNER_TEMP']}/target.txt");
    final start = target.readAsLinesSync().length;
    List<String> received() => target.readAsLinesSync().skip(start).toList();
    await mouse.down(clickPoint);
    await Future<void>.delayed(buttonHold);
    await mouse.up();
    await _waitForMac('AppKit received click', () => received().contains('up'));
    expect(received(), ['down', 'up']);
  });
  await tester.pump();
  record('Mouse click sent=${sender.buttons}');
  expect(sender.buttons, ['left:down', 'left:up']);
  await pinch(tester, 'Immediately after click');
  await tester.runAsync(() => Future<void>.delayed(afterClick));
  await pinch(tester, 'After click filter expires');
  await mouse.removePointer();
  await _resizeTo(tester, viewport + resize);
  expect(await pinch(tester, 'Resize after returning to touch'), isTrue);
  expect([first, repeat], [false, false],
      reason: 'Expected to reproduce #13011 on the pinned source');
}

void main() {
  testWidgets('13011 mobile pointer replay over a direct Mac session',
      (tester) async {
    isTest = true;
    expect(isMobile && isIOS && !isDesktop, isTrue);
    final sender = _Sender(DynamicLibrary.open(env['LIBRARY']!));
    platformFFI.setBindingForTesting(sender);
    await initGlobalFFI();
    // The login completer must run on the same real event loop as the native stream.
    final session = await tester.runAsync(() async {
      final connection = _Session();
      await connection.connect();
      return connection;
    });
    expect(session, isNotNull);
    try {
      final touch = env['MODE'] == 'touch';
      if (gFFI.ffiModel.touchMode != touch) gFFI.ffiModel.toggleTouchMode();
      expect(gFFI.ffiModel.touchMode, touch);
      await mount(tester);
      await _exercise(tester, sender);
    } finally {
      await tester.pumpWidget(const SizedBox.shrink());
      await tester.pump(kDoubleTapTimeout);
      gFFI.imageModel.disposeImage();
      await tester.runAsync(session!.close);
      tester.view.reset();
    }
  },
      skip: env['ISSUE13011'] != 'replay',
      timeout: const Timeout(suiteLimit),
      variant: TargetPlatformVariant.only(TargetPlatform.iOS));
}
