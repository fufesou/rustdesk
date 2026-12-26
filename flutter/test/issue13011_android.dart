part of 'android_peer_13011_test.dart';

// Replay two displaced contacts after the second mouse-up. The timing comes
// from the desktop replay. A physical iPad to Android trace is still needed.
Future<void> verifyEchoPair(WidgetTester tester, AndroidSender sender) async {
  tester.view.physicalSize = viewport;
  await tester.pump();
  canvas.updateSize();
  final mouse = await hoverAndResize(tester);
  final echo = clickPoint - const Offset(494, 0);
  expect(gFFI.cursorModel.getRemotePosInRect(echo), isNotNull);
  sender.buttons.clear();
  sender.mouse.clear();
  const hold = Duration(milliseconds: 82);
  const between = Duration(milliseconds: 48);
  const first = Duration(milliseconds: 325);
  const second = Duration(milliseconds: 455);
  final sinceDown = Stopwatch();
  for (var i = 0; i < 2; i++) {
    if (i > 0) await _advance(tester, between);
    sinceDown
      ..reset()
      ..start();
    final press =
        await tester.startGesture(clickPoint, kind: PointerDeviceKind.mouse);
    await _advance(tester, hold);
    await press.up();
  }
  final sinceUp = Stopwatch()..start();
  expect(sender.buttons, ['left:down', 'left:up', 'left:down', 'left:up']);
  final afterMouse = sender.mouse.length;
  var last = Duration.zero;
  for (final at in [first, second]) {
    final remaining = at - sinceUp.elapsed;
    if (remaining > Duration.zero) {
      await tester.runAsync(() => Future<void>.delayed(remaining));
    }
    await tester.pump(at - last);
    last = at;
    record('Echo at $echo, ${sinceUp.elapsedMilliseconds}ms after up, '
        '${sinceDown.elapsedMilliseconds}ms after down');
    expect(sinceDown.elapsed, lessThan(clickFilter));
    await tester.runAsync(() => tester.tapAt(echo));
  }
  await tester.pump(kDoubleTapTimeout + frame);
  final events = await observe(tester, 'duplicate');
  final extra = sender.mouse.skip(afterMouse).toList();
  record('Controller packets after mouse-up: $extra');
  record('Android double-click and two echoes: $events');
  await mouse.removePointer();
  expect(extra, isEmpty);
  expectClick(events.take(3).toList(), clickPoint);
  expectClick(events.skip(3).toList(), clickPoint);
}

// The mouse filter uses wall time, while the gesture timers use Flutter time.
Future<void> _advance(WidgetTester tester, Duration duration) async {
  await tester.runAsync(() => Future<void>.delayed(duration));
  await tester.pump(duration);
}

const _fingerHold = Duration(milliseconds: 50);

Future<void> _fingerTap(WidgetTester tester, [Offset at = center]) async {
  final finger = await tester.runAsync(() => tester.startGesture(at));
  await _advance(tester, _fingerHold);
  await tester.runAsync(() => finger!.up());
}

Future<Stopwatch> _mouseClickBeforeEcho(
    WidgetTester tester, TestGesture mouse) async {
  const mouseHold = Duration(milliseconds: 60);
  const echoDelay = Duration(milliseconds: 537);
  final age = Stopwatch()..start();
  await mouse.down(clickPoint);
  await _advance(tester, mouseHold);
  await mouse.up();
  await _advance(tester, echoDelay - mouseHold);
  return age;
}

Future<void> verifyPostEchoTap(
    WidgetTester tester, AndroidSender sender) async {
  const short = Duration(milliseconds: 200);
  const long = Duration(milliseconds: 400);
  const displaced = Offset(26, 340);
  for (final (echo, gap) in [
    (null, short),
    (displaced, long),
    (displaced, short),
    (center - increment, short)
  ]) {
    tester.view.physicalSize = viewport;
    await tester.pump();
    canvas.updateSize();
    final mouse = await hoverAndResize(tester);
    canvas.update(0, 0, initialScale);
    await tester.pump();
    final age = await _mouseClickBeforeEcho(tester, mouse);
    sender.mouse.clear();
    sender.buttons.clear();
    final early = age.elapsedMilliseconds;
    if (echo != null) {
      expect(early, lessThan(clickFilter.inMilliseconds));
      await tester.runAsync(() => tester.tapAt(echo));
    }
    await _advance(tester, gap);
    final late = age.elapsedMilliseconds;
    expect(late, greaterThan(clickFilter.inMilliseconds));
    expect(sender.mouse, isEmpty);
    await _fingerTap(tester);
    if (gap == short && echo != null) {
      expect(age.elapsedMilliseconds - early,
          lessThan(kDoubleTapTimeout.inMilliseconds));
    }
    await tester.pump(kDoubleTapTimeout + kPressTimeout);
    final events = await observe(tester, 'duplicate');
    record(
        'Post-echo tap echo=$echo gap=${gap.inMilliseconds} ages=$early/$late '
        'packets=${sender.mouse} host=$events');
    await mouse.removePointer();
    expectClick(events.take(3).toList(), clickPoint);
    if (master) {
      expect(sender.mouse, isEmpty);
      expect(events, hasLength(3));
    } else {
      expect(sender.buttons, ['left:down', 'left:up']);
      expectClick(events.skip(3).toList(), center);
    }
  }
}

Future<void> verifyFingerDoubleTap(
    WidgetTester tester, AndroidSender sender) async {
  sender.buttons.clear();
  await _fingerTap(tester);
  await _advance(tester, kPressTimeout);
  await _fingerTap(tester);
  await tester.pump(kDoubleTapTimeout + kPressTimeout);
  final events = await observe(tester, 'duplicate');
  record('Finger double tap: ${sender.buttons} host=$events');
  expect(sender.buttons, ['left:down', 'left:up', 'left:down', 'left:up']);
  expectClick(events.take(3).toList(), center);
  expectClick(events.skip(3).toList(), center);
}

Future<void> verifyTapDrift(WidgetTester tester, AndroidSender sender) async {
  const target = Offset(450, 600);
  const zoom = 0.5;
  final origin = center - target * zoom;
  canvas.update(origin.dx, origin.dy, zoom);
  await tester.pump();
  sender.mouse.clear();
  final finger = await tester.runAsync(() => tester.startGesture(center));
  await _advance(tester, _fingerHold);
  await tester.runAsync(() => finger!.moveBy(const Offset(0, -12)));
  await _advance(tester, frame);
  await tester.runAsync(() => finger!.up());
  final events = await observe(tester, 'touch');
  record('Tap with drift: packets=${sender.mouse} host=$events');
  expectClick(events, target);
  expect(sender.mouse, ['move 450 600', 'down', 'up']);
}

Future<void> verifyBlockedTap(WidgetTester tester, AndroidSender sender) async {
  // The pinned toolbar reports global bounds. The listener gets local points.
  const top = 24.0;
  const bar = Rect.fromLTWH(0, top, 800, 140);
  const at = Offset(400, 176);
  const target = Offset(400, 152);
  final cursor = gFFI.cursorModel;
  tester.view.padding = const FakeViewPadding(top: top);
  await tester.pump(kDoubleTapTimeout + kPressTimeout);
  canvas.update(0, 0, initialScale);
  await tester.pump();
  expect(cursor.getRemotePosInRect(target), target);
  for (final blocked in [true, false]) {
    cursor.keyHelpToolsVisibilityChanged(blocked ? bar : null, false);
    sender.mouse.clear();
    await _fingerTap(tester, at);
    await tester.pump(kDoubleTapTimeout + kPressTimeout);
    final events = await observe(tester, 'touch');
    record('Blocked=$blocked packets=${sender.mouse} host=$events');
    if (blocked) {
      expect(sender.mouse, isEmpty);
      expect(events, isEmpty);
    } else {
      expectClick(events, target);
    }
  }
}
