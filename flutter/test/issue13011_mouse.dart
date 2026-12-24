part of 'issue13011_ipad_pointer_test.dart';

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
