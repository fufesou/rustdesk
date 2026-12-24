import 'dart:async';
import 'dart:convert';
import 'dart:ffi' show DynamicLibrary;
import 'dart:io';
import 'dart:ui' as ui;

import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/common/widgets/remote_input.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/mobile/pages/remote_page.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart' hide isWindows;
import 'package:provider/provider.dart';

const endpoint = '127.0.0.1:21118';
final viewport = gFFI.ffiModel.rect!.size;
const resize = Offset(32, 0);
const edge = Offset(112, 42);
final center = viewport.center(Offset.zero);
// rustdesk/rustdesk#14515, comment 4039816623 gives the distance and
// down-to-down delay, but no direction, coordinates or press duration.
const edgeDelta = Offset(494.43907574148943, 0);
const edgeDelay = Duration(milliseconds: 537);
const inside = Offset(79, 0);
const boundary = Offset(80, 0);
const hold = Duration(milliseconds: 65);
const overlap = Duration(milliseconds: 30);
const quick = Duration(milliseconds: 125);
final afterDoubleTap = kDoubleTapTimeout + quick;
const burst = 5;
const loginLimit = Duration(seconds: 25);
const suiteLimit = Duration(seconds: 60);
final env = Platform.environment;
final target = File("${env['RUNNER_TEMP']}/target.txt");
final report = File(env['RESULTS']!);

void record(Map<String, Object> data) =>
    report.writeAsStringSync('${jsonEncode(data)}\n', mode: FileMode.append);

class Sender extends RustdeskImpl {
  Sender(DynamicLibrary lib) : super.raw(RustdeskPlatform(lib));
  final buttons = <String>[];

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

class Session {
  final id = gFFI.sessionId;
  final ready = Completer<void>();
  late final StreamSubscription<EventToUI> stream;
  bool direct = false;

  Future<Session> connect() async {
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
        password: File("${env['RUNNER_TEMP']}/password").readAsStringSync(),
        isSharedPassword: false,
        loginMethod: '');
    expect(error, isEmpty);
    stream = bind
        .sessionStart(sessionId: id, id: endpoint)
        .listen(receive, onError: ready.completeError);
    await ready.future.timeout(loginLimit);
    expect(direct, isTrue);
    expect(gFFI.ffiModel.pi.platform, kPeerPlatformWindows);
    expect(gFFI.ffiModel.pi.version, env['HOST_VERSION']);
    expect(gFFI.ffiModel.keyboard, isTrue);
    expect(gFFI.ffiModel.pi.displays.first.scale, 1);
    return this;
  }

  Future<void> receive(EventToUI event) async {
    if (event is EventToUI_Rgba) {
      bind.sessionNextRgba(sessionId: id, display: event.field0);
    }
    if (event is! EventToUI_Event || event.field0 == 'close') return;
    final msg = jsonDecode(event.field0) as Map<String, dynamic>;
    if (msg['name'] == 'connection_ready') direct = msg['direct'] == 'true';
    if (msg['name'] == 'permission' && msg.containsKey('keyboard')) {
      expect(msg['keyboard'], 'true', reason: 'Host keyboard permission');
    }
    if (msg['name'] == 'msgbox' && msg['type'] == 'error') {
      final error = StateError('Windows session reported an error');
      if (ready.isCompleted) throw error;
      ready.completeError(error);
    }
    if (msg['name'] != 'peer_info' || ready.isCompleted) return;
    try {
      await gFFI.ffiModel.handlePeerInfo(msg, endpoint, false);
      await gFFI.ffiModel.updateCurDisplay(id);
      ready.complete();
    } catch (error, stack) {
      ready.completeError(error, stack);
    }
  }

  Future<void> close() async {
    await bind.sessionClose(sessionId: id);
    // The native stream can wait for another event after closing.
    unawaited(stream.cancel());
  }
}

Future<void> mount(WidgetTester tester) async {
  tester.view.devicePixelRatio = 1;
  tester.view.physicalSize = viewport;
  final display = gFFI.ffiModel.rect!;
  final recorder = ui.PictureRecorder();
  ui.Canvas(recorder).drawRect(display, Paint());
  final scene = recorder.endRecording();
  await gFFI.imageModel
      .update(scene.toImageSync(display.width.toInt(), display.height.toInt()));
  scene.dispose();
  await tester.pumpWidget(MaterialApp(
    home: MultiProvider(
      providers: [
        ChangeNotifierProvider.value(value: gFFI.ffiModel),
        ChangeNotifierProvider.value(value: gFFI.imageModel),
        ChangeNotifierProvider.value(value: gFFI.canvasModel),
      ],
      child: RemotePage(id: endpoint),
    ),
  ));
  await tester.pump(kDoubleTapTimeout);
  gFFI.canvasModel.updateSize();
  await tester.pump();
  expect(find.byType(RawPointerMouseRegion), findsOneWidget);
  expect(find.byType(RawTouchGestureDetectorRegion), findsOneWidget);
}

class Trial {
  final String name;
  final Offset point;
  final Offset? echo;
  final Duration delay;
  final bool doubleClick;
  final bool hover;

  const Trial(this.name,
      {this.point = edge,
      this.echo,
      this.delay = quick,
      this.doubleClick = false,
      this.hover = true});
}

final trials = [
  const Trial('no-hover', hover: false),
  for (int i = 1; i <= burst; i++) Trial('single-$i', point: center),
  const Trial('intentional-double', doubleClick: true),
  const Trial('overlapping-touch', echo: Offset.zero, delay: overlap),
  const Trial('same-position', echo: Offset.zero),
  Trial('after-arena-near', echo: inside, delay: afterDoubleTap),
  Trial('after-arena-boundary', echo: boundary, delay: afterDoubleTap),
  const Trial('logged-edge', echo: edgeDelta, delay: edgeDelay),
  for (int i = 1; i <= burst; i++) Trial('offset-touch-$i', echo: edgeDelta),
  const Trial('mouse-after-mixed'),
  const Trial('after-resize', echo: edgeDelta),
];

class Replay {
  Replay(this.tester, this.sender);
  final WidgetTester tester;
  final Sender sender;
  final clock = Stopwatch()..start();
  final inputs = <String>[];
  final mouse = TestPointer(0, PointerDeviceKind.mouse);
  int nextContact = 1;

  Future<void> click(PointerDeviceKind kind, Offset point) async {
    // New contact ID on the same device, even for the second mouse click.
    final pointer = TestPointer(nextContact++, kind);
    final buttons = kind == PointerDeviceKind.mouse ? kPrimaryMouseButton : 0;
    inputs.add('${kind.name}-down ${clock.elapsedMilliseconds} $point');
    await tester
        .sendEventToBinding(pointer.down(point, timeStamp: clock.elapsed));
    await Future<void>.delayed(hold);
    final up = pointer.up(timeStamp: clock.elapsed).copyWith(buttons: buttons);
    inputs.add('${kind.name}-up ${clock.elapsedMilliseconds} buttons=$buttons');
    await tester.sendEventToBinding(up);
  }

  Future<void> play(Trial trial) async {
    if (trial.hover) {
      await tester.sendEventToBinding(
          mouse.hover(trial.point, timeStamp: clock.elapsed));
      await Future<void>.delayed(hold);
    }
    final start = clock.elapsed;
    final press = click(PointerDeviceKind.mouse, trial.point);
    if (trial.echo != null || trial.doubleClick) {
      await Future<void>.delayed(trial.delay - (clock.elapsed - start));
      final kind =
          trial.doubleClick ? PointerDeviceKind.mouse : PointerDeviceKind.touch;
      await click(kind, trial.point + (trial.echo ?? Offset.zero));
    }
    await press;
  }

  Future<void> run() async {
    final interval = Duration(milliseconds: bind.getDoubleClickTime());
    expect(interval, greaterThan(kDoubleTapTimeout));
    record({
      'host': env['HOST_VERSION']!,
      'direct': true,
      'mode': env['MODE']!,
      'doubleClickMs': interval.inMilliseconds
    });
    await tester.sendEventToBinding(mouse.addPointer(location: edge));
    await tester.pump();
    var start = target.readAsLinesSync().length;
    for (final trial in trials) {
      inputs.clear();
      sender.buttons.clear();
      if (trial.name == 'after-resize') {
        tester.view.physicalSize = viewport + resize;
        await tester.pump();
        gFFI.canvasModel.updateSize();
      }
      gFFI.canvasModel.update(0, 0, 1);
      await tester.pump();
      expect(gFFI.cursorModel.isInRemoteRect(trial.point), isTrue);
      final startMs = clock.elapsedMilliseconds;
      final touchLayer =
          find.byType(RawTouchGestureDetectorRegion).evaluate().length;
      // Gesture timers, DateTime.now() and native delivery must share real time.
      await tester.runAsync(() => play(trial));
      await tester.pump(kDoubleTapTimeout);
      await tester.runAsync(() => Future<void>.delayed(interval + hold));
      await tester.pump();
      final lines = target.readAsLinesSync();
      record({
        'name': trial.name,
        'touchLayers': touchLayer,
        'inputs': inputs,
        'sent': sender.buttons,
        'windows': lines.skip(start).toList(),
        'elapsedMs': clock.elapsedMilliseconds - startMs
      });
      start = lines.length;
    }
    await tester.sendEventToBinding(mouse.removePointer());
    await tester.pump(kDoubleTapTimeout);
    expect(target.readAsLinesSync(), hasLength(start),
        reason: 'Late host event');
  }
}

void main() {
  testWidgets('16643 iOS pointer replay to a native Windows session',
      (tester) async {
    isTest = true;
    expect(isMobile && isIOS && !isDesktop && !isWindows, isTrue);
    final sender = Sender(DynamicLibrary.open(env['LIBRARY']!));
    platformFFI.setBindingForTesting(sender);
    await initGlobalFFI();
    final session = await tester.runAsync(() => Session().connect());
    expect(session, isNotNull);
    try {
      final touch = env['MODE'] == 'touch';
      if (gFFI.ffiModel.touchMode != touch) gFFI.ffiModel.toggleTouchMode();
      expect(gFFI.ffiModel.touchMode, touch);
      await mount(tester);
      await Replay(tester, sender).run();
    } finally {
      await tester.pumpWidget(const SizedBox.shrink());
      await tester.pump(kDoubleTapTimeout);
      gFFI.imageModel.disposeImage();
      await tester.runAsync(session!.close);
      tester.view.reset();
    }
  },
      skip: env['ISSUE16643'] != 'replay',
      timeout: const Timeout(suiteLimit),
      variant: TargetPlatformVariant.only(TargetPlatform.iOS));
}
