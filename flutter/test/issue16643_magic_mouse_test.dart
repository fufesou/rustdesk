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
final viewport = gFFI.canvasModel.getSize();
// Keep the five presses on one Windows target without mobile auto-panning.
final fit = viewport.width / gFFI.ffiModel.rect!.width;
const resize = Offset(32, 0);
const edge = Offset(112, 42);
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
const cadence = Duration(milliseconds: 1200);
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
  const Trial(this.name, {this.echo, this.delay = quick, this.count = 1});
  final String name;
  final Offset? echo;
  final Duration delay;
  final int count;
  Offset get point => name == 'center' ? viewport.center(Offset.zero) : edge;
}

final trials = [
  const Trial('no-hover'),
  const Trial('center'),
  const Trial('mouse-series', count: burst),
  const Trial('intentional-double'),
  const Trial('overlapping-touch', echo: Offset.zero, delay: overlap),
  const Trial('same-position', echo: Offset.zero),
  const Trial('quick-offset', echo: edgeDelta),
  Trial('split-offset', echo: edgeDelta, delay: kDoubleTapTimeout - hold ~/ 2),
  Trial('after-arena-near', echo: inside, delay: afterDoubleTap),
  Trial('after-arena-boundary', echo: boundary, delay: afterDoubleTap),
  const Trial('logged-edge', echo: edgeDelta, delay: edgeDelay),
  const Trial('logged-series', echo: edgeDelta, delay: edgeDelay, count: burst),
  const Trial('mouse-after-mixed'),
  const Trial('after-resize', echo: edgeDelta, delay: edgeDelay),
];

class Replay {
  Replay(this.tester, this.sender);
  final WidgetTester tester;
  final Sender sender;
  final clock = Stopwatch()..start();
  final interval = Duration(milliseconds: bind.getDoubleClickTime());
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
    if (trial.name != 'no-hover') {
      await tester.sendEventToBinding(
          mouse.hover(trial.point, timeStamp: clock.elapsed));
      await Future<void>.delayed(hold);
    }
    final start = clock.elapsed;
    final press = click(PointerDeviceKind.mouse, trial.point);
    if (trial.echo != null || trial.name == 'intentional-double') {
      await Future<void>.delayed(trial.delay - (clock.elapsed - start));
      final delta = trial.echo;
      await (delta == null
          ? click(PointerDeviceKind.mouse, trial.point)
          : click(PointerDeviceKind.touch, trial.point + delta));
    }
    await press;
  }

  Future<void> run() async {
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
      gFFI.canvasModel.update(0, 0, fit);
      await tester.pump();
      expect(gFFI.cursorModel.isInRemoteRect(trial.point), isTrue);
      final touchLayer =
          find.byType(RawTouchGestureDetectorRegion).evaluate().length;
      for (var i = 0; i < trial.count; i++) {
        final next = clock.elapsed + cadence;
        await tester.runAsync(() => play(trial));
        await tester.pump(kDoubleTapTimeout);
        // A tap may be sent only after Flutter's double-tap timer expires.
        final wait = i + 1 == trial.count
            ? kDoubleTapTimeout + interval + hold
            : next - clock.elapsed;
        await tester.runAsync(() => Future<void>.delayed(wait));
      }
      await tester.pump();
      final lines = target.readAsLinesSync();
      record({
        'name': trial.name,
        'touchLayers': touchLayer,
        'inputs': inputs,
        'sent': sender.buttons,
        'windows': lines.skip(start).toList(),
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
