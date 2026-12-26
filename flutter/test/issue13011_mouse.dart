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

Future<void> _edgeDrag(WidgetTester tester, TestGesture mouse) async {
  // Align the real Mac's right edge with the viewport at the reported scale.
  const scale = 1 / 8;
  const row = 200;
  const moves = 20;
  const step = 2.0;
  final x = _display.width.toInt() - 1;
  final at = Offset(viewport.width - 1, center.dy);
  canvas.update(
      viewport.width - _display.width * scale, at.dy - row * scale, scale);
  await tester.pump();
  final start = _cursorLog.readAsLinesSync().length;
  await mouse.moveTo(at);
  await _waitAt(tester, Offset(x.toDouble(), row.toDouble()), start);
  const swipe = Offset(40, 0);
  final finger = await tester.startGesture(at - swipe * 2);
  await finger.moveBy(swipe);
  await tester.pump(frame);
  await finger.moveBy(swipe / 2);
  await finger.up();
  await tester.pump(kDoubleTapTimeout);
  expect(gFFI.cursorModel.offset, Offset(x.toDouble(), row.toDouble()));
  final observed = _Click();
  await tester.runAsync(() async {
    await mouse.down(at);
    await Future<void>.delayed(buttonHold);
    for (var i = 1; i <= moves; i++) {
      await mouse.moveTo(at.translate(0, i * step));
      await Future<void>.delayed(frame);
    }
    await mouse.up();
    await _waitForMac('Edge drag release',
        () => observed.events.any((line) => line.startsWith('up ')));
  });
  final events = observed.events;
  final end = row + (moves * step / scale).round();
  final rows = events
      .where((line) => line.startsWith('drag background $x '))
      .map((line) => int.parse(line.split(' ').last))
      .toList();
  record('Edge drag: ${events.first}, rows=$rows, ${events.last}');
  expect(events.first, 'down background $x $row');
  expect(rows, contains(inExclusiveRange(row, end)));
  expect(events.last, 'up background $x $end');
  await tester.runAsync(() => Future<void>.delayed(afterClick));
}

Future<void> _secondDrag(WidgetTester tester, TestGesture mouse) async {
  const fingerTarget = Offset(50, 300);
  const drop = Offset(349, 300);
  const next = Offset(350, 300);
  const rejected = Offset(342, 345);
  await _hoverAt(tester, mouse, center);
  final start = _cursorLog.readAsLinesSync().length;
  final finger = await tester.startGesture(const Offset(700, 300));
  await finger.moveBy(const Offset(-40, 0));
  await tester.pump(frame);
  await finger.moveBy(fingerTarget - gFFI.cursorModel.offset);
  await tester.pump(frame);
  await finger.up();
  await tester.pump(kDoubleTapTimeout + kPressTimeout);
  await _waitAt(tester, fingerTarget, start);

  // First cross the edge within tolerance, then overshoot on a diagonal.
  // Neither coordinate of the rejected move should affect the next drag.
  for (final (from, to, down, up) in [
    (center, drop, 50, 0),
    (drop, next, 0, 1),
    (next, rejected, 1, 1),
    (rejected, rejected + const Offset(1, 0), 1, 2),
  ]) {
    final drag = _Click();
    await tester.runAsync(() async {
      await mouse.down(from);
      await Future<void>.delayed(buttonHold);
      await mouse.moveTo(to);
      await Future<void>.delayed(buttonHold);
      await mouse.up();
      await _waitForMac('Edge drop',
          () => drag.events.any((line) => line.startsWith('up ')));
      await _Click.separateNextClick();
    });
    final events = drag.events;
    record('Edge drop: $events');
    expect(events.first, 'down background $down 300');
    expect(events.last, 'up background $up 300');
    if (to == rejected) expect(events, hasLength(2));
  }
  await tester.runAsync(() => Future<void>.delayed(afterClick));
}

Future<void> _switchInputs(WidgetTester tester, TestGesture mouse) async {
  await tester.runAsync(_Click.separateNextClick);
  await _resizeTo(tester, viewport);
  await _edgeDrag(tester, mouse);
  canvas.update(0, 0, initialScale);
  await tester.pump();
  await _secondDrag(tester, mouse);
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
