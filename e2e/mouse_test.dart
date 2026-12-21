import 'dart:async';
import 'dart:convert';
import 'dart:ffi';
import 'dart:io';

import 'package:flutter/gestures.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/common/widgets/remote_input.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/model.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

part 'cadence.dart';

const address = '127.0.0.1:21118';
const loginTimeout = Duration(seconds: 42);
const settle = Duration(milliseconds: 150);
const deviceSetup = Duration(seconds: 2);
const sampleCount = 4000;
const samplePeriodUs = 250;
const traceTimeout = Duration(seconds: 14);
const releaseBudget = Duration(milliseconds: 500);
const dragStart = 140;
const dragEnd = 420;
const releaseChecks = 5;
const boundaryHz = 250;
const tolerance = 2;
final directory = Platform.environment['TRACE_DIR']!;
final fixed = Platform.environment['CASE'] == 'fix';
final trace = File('$directory/mouse-order.txt');

class Sender extends RustdeskImpl {
  Sender(DynamicLibrary library) : super.raw(RustdeskPlatform(library));
  int moves = 0;
  int lastX = -1;
  Motion? motion;
  final buttons = <String>[];

  @override
  Future<void> sessionSendMouse(
      {required SessionID sessionId, required String msg, dynamic hint}) {
    final event = jsonDecode(msg);
    if (event['type'] == '') {
      moves++;
      lastX = int.parse(event['x']);
      motion?.sample(lastX);
    } else {
      buttons.add(event['type']);
    }
    return super.sessionSendMouse(sessionId: sessionId, msg: msg, hint: hint);
  }

  @override
  Future<void> sessionSendPointer(
      {required SessionID sessionId, required String msg, dynamic hint}) {
    final value = jsonDecode(msg)['v'];
    if (value['t'] == 'scale') {
      print('MOUSE scale=${value['v']} lastSubmittedX=$lastX');
    }
    return super.sessionSendPointer(sessionId: sessionId, msg: msg, hint: hint);
  }
}

class DirectSession {
  final ready = Completer<void>();
  final sessionId = gFFI.sessionId;
  late final StreamSubscription<EventToUI> subscription;
  bool direct = false;
  bool received = false;

  Future<void> connect() async {
    gFFI.id = address;
    final error = bind.sessionAddSync(
        sessionId: sessionId,
        id: address,
        isFileTransfer: false,
        isViewCamera: false,
        isPortForward: false,
        isRdp: false,
        isTerminal: false,
        switchUuid: '',
        forceRelay: false,
        password: File('$directory/password').readAsStringSync().trim(),
        isSharedPassword: false,
        connToken: null,
        loginMethod: '');
    expect(error, isEmpty);
    subscription = bind
        .sessionStart(sessionId: sessionId, id: address)
        .listen(receive, onError: ready.completeError);
    await ready.future.timeout(loginTimeout);
    expect(direct, isTrue);
    expect(gFFI.ffiModel.pi.version, Platform.environment['HOST_VERSION']);
    expect(gFFI.ffiModel.pi.isWayland, Platform.isLinux);
    if (Platform.isMacOS) {
      print('MOUSE host scale=${gFFI.ffiModel.pi.displays.first.scale}');
    }
    print(
        'MOUSE direct login ${gFFI.ffiModel.pi.platform} ${gFFI.ffiModel.pi.version} wayland=${gFFI.ffiModel.pi.isWayland}');
  }

  Future<void> receive(EventToUI event) async {
    if (event is EventToUI_Rgba) {
      bind.sessionNextRgba(sessionId: sessionId, display: event.field0);
    }
    if (event is! EventToUI_Event || event.field0 == 'close') return;
    final msg = jsonDecode(event.field0) as Map<String, dynamic>;
    if (msg['name'] == 'connection_ready') direct = msg['direct'] == 'true';
    if (msg['name'] == 'peer_info' && !received) {
      received = true;
      try {
        await gFFI.ffiModel.handlePeerInfo(msg, address, false);
        await gFFI.ffiModel.updateCurDisplay(sessionId);
        ready.complete();
      } catch (error, stack) {
        ready.completeError(error, stack);
      }
    }
    if (msg['name'] == 'msgbox' && !ready.isCompleted) {
      print('MOUSE login message ${msg['type']} ${msg['text']}');
      if (msg['type'] == 'error')
        ready.completeError(StateError('Login refused'));
    }
  }

  Future<void> close() async {
    await bind.sessionClose(sessionId: sessionId);
    unawaited(subscription.cancel());
  }
}

Offset point(int x) {
  final c = gFFI.canvasModel;
  return Offset(CanvasModel.leftToEdge + c.x + (x + 0.25) * c.scale,
      CanvasModel.topToEdge + c.y + 310.25 * c.scale);
}

Future<void> waitUntil(bool Function() condition, String what) async {
  final elapsed = Stopwatch()..start();
  while (!condition()) {
    if (elapsed.elapsed > traceTimeout) throw TimeoutException(what);
    await Future<void>.delayed(const Duration(milliseconds: 10));
  }
}

(Stopwatch, int) timedRelease(Listener input, int x) {
  final event = PointerUpEvent(kind: PointerDeviceKind.mouse, position: point(x));
  final tail = Stopwatch()..start();
  input.onPointerUp!(event);
  return (tail, tail.elapsedMicroseconds);
}

Future<(Stopwatch, int)> drag(Listener input) async {
  input.onPointerHover!(PointerHoverEvent(
      kind: PointerDeviceKind.mouse, position: point(dragStart)));
  if (Platform.isLinux) {
    await waitUntil(
        () => trace.readAsLinesSync().any((line) =>
            line.startsWith('move ') && line.endsWith(' $dragStart')),
        'missing evdev start position');
    print('MOUSE evdev ready at x=$dragStart');
  }
  await Future<void>.delayed(settle);
  // Flutter reports button transitions on move as well. This route exercises
  // the drag handler without asking a headless engine for other app windows.
  void move(int x) => input.onPointerMove!(PointerMoveEvent(
      kind: PointerDeviceKind.mouse,
      buttons: kPrimaryMouseButton,
      position: point(x)));
  move(dragStart);
  await waitUntil(
      () => trace.readAsStringSync().contains('down '), 'missing down');
  final clock = Stopwatch()..start();
  var longestGap = 0;
  var last = 0;
  for (int i = 0; i < sampleCount; i++) {
    while (clock.elapsedMicroseconds < i * samplePeriodUs) {
      await Future<void>.delayed(Duration.zero);
    }
    final now = clock.elapsedMicroseconds;
    if (now - last > longestGap) longestGap = now - last;
    last = now;
    move(i == sampleCount - 1 ? dragEnd : 150 + i % 200);
  }
  clock.stop();
  final timing = timedRelease(input, dragEnd);
  print(
      'MOUSE injected $sampleCount drag samples in ${clock.elapsedMilliseconds} ms maxInputGapUs=$longestGap');
  return timing;
}

Future<void> checkTarget(Listener input, Sender sender) async {
  if (Platform.isLinux) {
    expect(File('$directory/portal-approved').existsSync(), isTrue);
    // Login can replace the uinput mouse when it sets the desktop range.
    // Open the observer after device setup, before the first measured hover.
    await Future<void>.delayed(deviceSetup);
    File('$directory/observe-mouse').writeAsStringSync('observe');
  }
  await waitUntil(trace.existsSync, 'missing OS observer');
  await Future<void>.delayed(settle);
  final initial = sender.moves;
  final (tail, callUs) = await drag(input);
  await waitUntil(
      () => trace.readAsStringSync().contains('up '), 'missing release');
  tail.stop();
  await Future<void>.delayed(settle);
  final events = trace.readAsLinesSync();
  final down = events.singleWhere((s) => s.startsWith('down '));
  final up = events.singleWhere((s) => s.startsWith('up '));
  final sent = sender.moves - initial;
  final moves = events.where((s) => s.startsWith('move ')).length;
  final x = int.parse(up.split(' ').last);
  print(
      'MOUSE samples=$sampleCount sent=$sent observedMoves=$moves releaseTailMs=${tail.elapsedMilliseconds} releaseCallUs=$callUs downX=${down.split(' ').last} upX=$x lastSentX=${sender.lastX}');
  expect(sender.buttons, ['down', 'up']);
  expect(sender.lastX, closeTo(dragEnd, tolerance));
  if (fixed) {
    expect(sent, inInclusiveRange(3, 400));
    expect(tail.elapsed, lessThan(releaseBudget));
    expect(x, closeTo(hostX(dragEnd), tolerance));
    expect(int.parse(down.split(' ').last), closeTo(hostX(dragStart), tolerance));
    expect(events.last, up);
  } else {
    expect(sent, greaterThanOrEqualTo(sampleCount));
    if (Platform.isLinux) expect(tail.elapsedMilliseconds, greaterThan(1000));
  }
  print('MOUSE verified ${fixed ? "fix" : "master"}');
}

int hostX(int x) =>
    Platform.isMacOS ? (x / gFFI.ffiModel.pi.displays.first.scale).floor() : x;

void hoverPair(Listener input) {
  for (final x in [dragStart, dragEnd]) {
    input.onPointerHover!(PointerHoverEvent(
        kind: PointerDeviceKind.mouse, position: point(x)));
  }
}

Future<void> checkScroll(Listener input, Sender sender) async {
  for (final takeover in [false, true]) {
    final start = sender.buttons.length;
    final moves = sender.moves;
    hoverPair(input);
    input.onPointerSignal!(
        const PointerScrollEvent(scrollDelta: Offset(0, 100)));
    input.onPointerPanZoomStart!(const PointerPanZoomStartEvent());
    input.onPointerPanZoomUpdate!(
        const PointerPanZoomUpdateEvent(panDelta: Offset(0, 20)));
    final wheel = gFFI.inputModel.scroll(1);
    final sent = sender.buttons.sublist(start);
    expect(sender.lastX, closeTo(dragEnd, tolerance));
    expect(sent, containsAllInOrder(['wheel', 'trackpad', 'wheel']));
    if (takeover) {
      // The scrolls are already queued in Rust. Only a new hover is pending.
      hoverPair(input);
      gFFI.cursorModel.gotMouseControl = false;
    }
    await wheel;
    final target = takeover ? dragStart : dragEnd;
    int observedX() => int.parse(trace
        .readAsLinesSync()
        .lastWhere((line) => line.startsWith('move '))
        .split(' ')
        .last);
    await waitUntil(() => (observedX() - hostX(target)).abs() <= tolerance,
        'scroll target not reached');
    await Future<void>.delayed(settle);
    final observed = observedX();
    print('MOUSE scroll takeover=$takeover moves=${sender.moves - moves} '
        'x=${sender.lastX} hostX=$observed events=$sent');
    expect(sender.moves - moves, takeover ? 3 : 2);
    expect(sender.lastX, closeTo(target, tolerance));
    expect(observed, closeTo(hostX(target), tolerance));
    expect(sender.buttons.sublist(start), sent);
  }
}

Future<void> observeWindowsPinch(Listener input, Sender sender) async {
  final moves = sender.moves;
  hoverPair(input);
  input.onPointerPanZoomStart!(const PointerPanZoomStartEvent());
  input.onPointerPanZoomUpdate!(const PointerPanZoomUpdateEvent(scale: 1.25));
  await Future<void>.delayed(settle);
  input.onPointerPanZoomEnd!(const PointerPanZoomEndEvent());
  await Future<void>.delayed(settle);
  expect(sender.moves - moves, 2);
  expect(sender.lastX, closeTo(dragEnd, tolerance));
}

void main() {
  testWidgets('High rate absolute motion through the native RustDesk session',
      (tester) async {
    isTest = true;
    final sender =
        Sender(DynamicLibrary.open(Platform.environment['LIBRARY']!));
    platformFFI.setBindingForTesting(sender);
    await initGlobalFFI();
    await tester.pumpWidget(RawPointerMouseRegion(
        inputModel: gFFI.inputModel, child: const SizedBox.expand()));
    final listener = tester.widget<Listener>(find
        .descendant(
            of: find.byType(RawPointerMouseRegion),
            matching: find.byType(Listener))
        .first);
    final result = await tester.runAsync(() async {
      await bind.mainInit(
          appDir: Platform.environment['RUNNER_TEMP']!, customClientConfig: '');
      final session = DirectSession();
      await session.connect();
      try {
        await checkTarget(listener, sender);
        final minimumSteps = <int, int>{};
        for (final hz in [125, boundaryHz, 1000, 4000, 8000]) {
          final repeats = hz == boundaryHz ? releaseChecks : 1;
          for (int round = 0; round < repeats; round++) {
            final step = await straightDrag(listener, sender, hz);
            minimumSteps.update(hz, (old) => old < step ? old : step,
                ifAbsent: () => step);
          }
        }
        // Keep measurements at every rate even when a baseline drag reverses.
        expect(minimumSteps.values, everyElement(greaterThan(0)),
            reason: 'Minimum observed step in px per input rate $minimumSteps');
        if (fixed) {
          if (Platform.isWindows) await observeWindowsPinch(listener, sender);
          await checkScroll(listener, sender);
        }
        return true;
      } finally {
        await session.close();
      }
    });
    expect(result, isTrue);
  }, timeout: const Timeout(Duration(seconds: 100)));
}
