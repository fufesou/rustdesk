part of 'issue13011_ipad_pointer_test.dart';

Future<void> _checkAutoPan(WidgetTester tester, TestGesture mouse) async {
  canvas.update(0, 0, initialScale);
  await mouse.moveTo(center - spread);
  await tester.pump();
  await mouse.moveTo(center);
  await tester.pump();
  final start = canvas.x;
  await mouse.moveTo(center + spread);
  await tester.pump();
  record('Automatic pan with follow off: x=$start -> ${canvas.x}');
  expect(start, lessThan(0));
  expect(canvas.x, lessThan(start));
  await _capture(tester, 'hover');
  expect(
      await pinch(tester, 'Hover without resize'), greaterThan(initialScale));
}

Future<void> _afterClick(
    WidgetTester tester, TestGesture mouse, Sender sender) async {
  // Start with the pointer and the painted midpoint aligned for both builds.
  final origin = center - _steady.point;
  canvas.update(origin.dx, origin.dy, initialScale);
  await tester.pump();
  final start = _cursorLog.readAsLinesSync().length;
  await mouse.moveTo(center);
  await tester.pump();
  await _expectPaint(tester, center, _steady);
  await tester.runAsync(() => _waitForMac(
      'Hover at the display center',
      () => _cursorLog.readAsLinesSync().skip(start).any((line) =>
          line.startsWith('move ') &&
          line.endsWith(' ${_steady.point.dx.toInt()}'))));
  final click = _Click();
  sender.buttons.clear();
  final elapsed = Stopwatch();
  await tester.runAsync(() async {
    elapsed.start();
    await mouse.down(center);
    await Future<void>.delayed(buttonHold);
    await mouse.up();
    await click.check('Physical mouse click', _steady, held: true);
  });
  expect(sender.buttons, ['left:down', 'left:up']);
  final early = await pinch(tester, 'Inside click filter',
      sinceDown: elapsed, timing: lessThan(clickFilter));
  await tester.runAsync(() => Future<void>.delayed(afterClick));
  final delayed = await pinch(tester, 'After click filter expires',
      sinceDown: elapsed, timing: greaterThan(clickFilter));
  expect([early, delayed], everyElement(greaterThan(initialScale)));
}

Future<void> _resizeSequence(
    WidgetTester tester, TestGesture mouse, Sender sender) async {
  await mouse.moveTo(center - spread);
  await _resizeTo(tester, viewport + resize);
  sender.buttons.clear();
  final first = await pinch(tester, 'Hover and resize, first pinch');
  final projected =
      Offset(canvas.x, canvas.y) + _beforePan.point * canvas.scale;
  await _expectPaint(tester, projected, _beforePan);
  await _capture(tester, 'pinch');
  final repeat = await pinch(tester, 'Hover and resize, repeat pinch');
  record('Post-resize pinch button packets: ${sender.buttons}');
  expect(sender.buttons, isEmpty);
  expect([
    first,
    repeat
  ], everyElement(baseline ? equals(initialScale) : greaterThan(initialScale)));
  await _resizeTo(tester, viewport);
  expect(await pinch(tester, 'Resize after returning to touch'),
      greaterThan(initialScale));
}
