part of 'issue13011_ipad_pointer_test.dart';

Future<void> _panLastFinger(WidgetTester tester, TestGesture right) async {
  await tester.pump(frame);
  await right.moveBy(const Offset(12, 0));
  await tester.pump(frame);
}

Future<void> _pinchClicks(
    WidgetTester tester, TestGesture mouse, Sender sender) async {
  for (final drift in [false, true]) {
    await tester.runAsync(() => Future<void>.delayed(afterClick));
    if (drift) await _resizeTo(tester, viewport);
    canvas.update(0, 0, initialScale);
    await _hoverAt(tester, mouse, center);
    await _click(tester, mouse, sender,
        at: clickPoint, target: _afterPinch, drift: drift);
  }
}

Future<_Marker> _pinchTarget(WidgetTester tester, Offset at, bool drift) async {
  final touch = gFFI.ffiModel.touchMode;
  final staggered = touch && drift;
  final label = !drift
      ? 'Touch pinch with a stationary mouse'
      : touch
          ? 'Pan 12 px between finger lifts'
          : 'Move 1 px while pressed';
  await _resizeTo(tester, viewport + resize);
  expect(await pinch(tester, label, staggered: staggered), closeTo(1.5, 0.001));
  // A 12 px pan at 1.5x moves the target 8 remote pixels within cyan.
  final under = staggered
      ? _Marker(_afterPinch.name, const Offset(470, 326), _afterPinch.color)
      : _afterPinch;
  await _expectPaint(tester, at, under);
  final expected = touch ? under : _beforePan;
  final cursor = gFFI.cursorModel;
  final hotspot = Offset(canvas.x, canvas.y + canvas.getAdjustY()) +
      Offset(cursor.x, cursor.y) * canvas.scale;
  await _expectPaint(tester, hotspot, expected);
  return expected;
}

Future<void> _moveFinger(WidgetTester tester, Offset delta) async {
  final finger = await tester.startGesture(center);
  await finger.moveBy(delta);
  await tester.pump(frame);
  await finger.up();
  await tester.pump(kDoubleTapTimeout);
  expect(gFFI.cursorModel.offset, center);
}

Future<void> _waitAt(WidgetTester tester, Offset at, int start) async {
  await tester.runAsync(() => _waitForMac(
      'Mac cursor at $at',
      () => _cursorLog.readAsLinesSync().skip(start).any(
          (s) => s.startsWith('move ') && s.endsWith(' ${at.dx.round()}'))));
}

Future<void> _hoverAt(WidgetTester tester, TestGesture mouse, Offset at) async {
  final start = _cursorLog.readAsLinesSync().length;
  await mouse.moveTo(at);
  await _waitAt(tester, at, start);
}

Future<void> _switchInputs(WidgetTester tester, TestGesture mouse) async {
  await tester.runAsync(_Click.separateNextClick);
  await _resizeTo(tester, viewport);
  canvas.update(0, 0, initialScale);
  await tester.pump();
  // The Mac observer records only changes in x. Start away from the last click.
  await _hoverAt(tester, mouse, center + spread);
  await _hoverAt(tester, mouse, clickPoint);
  final fingerStart = _cursorLog.readAsLinesSync().length;
  await _moveFinger(tester, center - clickPoint);
  await _waitAt(tester, center, fingerStart);
  await _expectPaint(tester, clickPoint, _beforePan);
  await _expectPaint(tester, center, _cursor);
  final click = _Click();
  await tester.runAsync(() async {
    await mouse.down(clickPoint);
    await Future<void>.delayed(buttonHold);
    await mouse.up();
    await click.check('Mouse after finger at $clickPoint', _cursor, held: true);
    await _Click.separateNextClick();
  });
  await _hoverAt(tester, mouse, center + spread);
  await _firstPinchAfterReset(tester);
}

Future<void> _firstPinchAfterReset(WidgetTester tester) async {
  // Reuse the native connection while running the mobile session boundary.
  gFFI.mobileReset();
  final start = _cursorLog.readAsLinesSync().length;
  await tester.runAsync(() async {
    expect(await gFFI.cursorModel.move(center.dx, center.dy), isTrue);
  });
  await _waitAt(tester, center, start);
  expect(await pinch(tester, 'First pinch after mobile reset'),
      greaterThan(initialScale));
  final tap = _Click();
  await tester.runAsync(() async {
    await tester.tapAt(_finger.point);
    await tap.check('Tap after mobile reset', _cursor, held: false);
  });
}
