import 'dart:async';
import 'dart:convert';
import 'dart:ffi' show DynamicLibrary;
import 'dart:io';
import 'dart:ui' as ui;

import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart' show RenderRepaintBoundary;
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/mobile/pages/remote_page.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';

part 'issue13011_mac.dart';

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
const clickFilter = Duration(milliseconds: 700);
const afterClick = Duration(milliseconds: 900);
const suiteLimit = Duration(seconds: 60);
const initialScale = 1.0;
const trackpadScale = 1.25;
const trackpadDevice = 99;
final env = Platform.environment;
final results = File(env['RESULTS']!);
final canvas = gFFI.canvasModel;

void record(String line) =>
    results.writeAsStringSync('$line\n', mode: FileMode.append, flush: true);

Future<void> mount(WidgetTester tester) async {
  tester.view.devicePixelRatio = 1;
  tester.view.physicalSize = viewport;
  await _loadMarkers(tester);
  await tester.pumpWidget(MaterialApp(
    home: MultiProvider(
      providers: [
        ChangeNotifierProvider.value(value: gFFI.ffiModel),
        ChangeNotifierProvider.value(value: gFFI.imageModel),
        ChangeNotifierProvider.value(value: canvas),
      ],
      child: RemotePage(id: endpoint),
    ),
  ));
  await tester.pump(kDoubleTapTimeout);
  canvas.updateSize();
  expect(canvas.locked, isFalse);
  expect(canvas.getDisplayWidth(), greaterThan(viewport.width));
}

Future<double> pinch(WidgetTester tester, String label,
    {Stopwatch? sinceDown, Matcher? timing}) async {
  canvas.update(0, 0, initialScale);
  await tester.pump();
  final before = canvas.scale;
  final elapsed = sinceDown?.elapsed;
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
  final age = elapsed == null ? '' : ' (${elapsed.inMilliseconds}ms)';
  record('$label$age: $before -> ${canvas.scale}');
  if (timing != null) expect(elapsed, timing, reason: label);
  return canvas.scale;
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

Future<void> _resizeTo(WidgetTester tester, Size size) async {
  tester.view.physicalSize = size;
  await tester.pump();
  canvas.updateSize();
}

Future<void> _modeTap(WidgetTester tester, _Sender sender) async {
  canvas.update(0, 0, initialScale);
  await tester.pump();
  await _expectPaint(tester, center, _cursor);
  await _expectPaint(tester, _finger.point, _finger);
  await tester.runAsync(() async {
    final start = _cursorLog.readAsLinesSync().length;
    expect(await gFFI.cursorModel.move(center.dx, center.dy), isTrue);
    await _waitForMac(
        'Place cursor',
        () => _cursorLog.readAsLinesSync().skip(start).any((s) =>
            s.startsWith('move ') && s.endsWith(' ${center.dx.toInt()}')));
  });
  final tap = _Click();
  sender.buttons.clear();
  final expected = gFFI.ffiModel.touchMode ? _finger : _cursor;
  // Tap-up awaits the native mouse move and button press before releasing.
  await tester.runAsync(() async {
    await tester.tapAt(_finger.point);
    await tap.check('One-finger tap', expected, held: false);
    await _Click.separateNextClick();
  });
  await tester.pump(kDoubleTapTimeout);
  expect(sender.buttons, ['left:down', 'left:up']);
}

Future<void> _hover(WidgetTester tester, TestGesture mouse) async {
  canvas.update(0, 0, initialScale);
  await mouse.moveTo(center);
  await tester.pump();
  final offset = canvas.x;
  await mouse.moveTo(center + spread);
  await tester.pump();
  record('Hover with follow off: x=$offset -> ${canvas.x}');
  expect(canvas.x, lessThan(offset));
  expect(
      await pinch(tester, 'Hover without resize'), greaterThan(initialScale));
}

Future<Stopwatch> _click(WidgetTester tester, TestGesture mouse, _Sender sender,
    {required Offset at,
    required _Marker painted,
    required _Marker expectedHit}) async {
  final start = _cursorLog.readAsLinesSync().length;
  await mouse.moveTo(at);
  await tester.pump();
  await _expectPaint(tester, at, painted);
  await tester.runAsync(() => _waitForMac(
      'Fresh hover at $at',
      () => _cursorLog
          .readAsLinesSync()
          .skip(start)
          .any((s) => s.startsWith('move '))));
  final observed = _Click();
  sender.buttons.clear();
  final sinceDown = Stopwatch();
  await tester.runAsync(() async {
    sinceDown.start();
    await mouse.down(at);
    await Future<void>.delayed(buttonHold);
    await mouse.up();
    await observed.check(
        'Mouse click at $at painted=${painted.name}', expectedHit,
        held: true);
    if (painted != expectedHit) {
      record(
          'Panning mismatch reproduced: painted=${painted.name}, hit=${expectedHit.name}');
    }
  });
  await tester.pump();
  expect(sender.buttons, ['left:down', 'left:up']);
  return sinceDown;
}

Future<void> _afterClick(
    WidgetTester tester, TestGesture mouse, _Sender sender) async {
  final origin = center - _steady.point;
  canvas.update(origin.dx, origin.dy, initialScale);
  await tester.pump();
  final elapsed = await _click(tester, mouse, sender,
      at: center, painted: _steady, expectedHit: _steady);
  // Keep this pinch inside the iOS filter but outside Flutter's double-tap window.
  await tester.runAsync(() => Future<void>.delayed(kDoubleTapTimeout + frame));
  final early = await pinch(tester, 'Inside click filter',
      sinceDown: elapsed, timing: lessThan(clickFilter));
  await tester.runAsync(() => Future<void>.delayed(afterClick));
  final delayed = await pinch(tester, 'After click filter expires',
      sinceDown: elapsed, timing: greaterThan(clickFilter));
  expect(early, greaterThan(initialScale));
  expect(delayed, greaterThan(initialScale));
}

Future<void> _resizeSequence(WidgetTester tester, TestGesture mouse) async {
  await mouse.moveTo(center - spread);
  await _resizeTo(tester, viewport + resize);
  final first = await pinch(tester, 'Hover and resize, first pinch');
  final repeat = await pinch(tester, 'Hover and resize, repeat pinch');
  await _resizeTo(tester, viewport);
  expect(await pinch(tester, 'Resize after returning to touch'),
      greaterThan(initialScale));
  expect([first, repeat], [initialScale, initialScale],
      reason: 'Expected to reproduce #13011 on the pinned source');
}

Future<void> _exercise(WidgetTester tester, _Sender sender) async {
  expect(await pinch(tester, 'Touch only'), greaterThan(initialScale));
  final mouse = await tester.createGesture(kind: PointerDeviceKind.mouse);
  await mouse.addPointer(location: center - spread);
  await mouse.moveTo(center + spread);
  await tester.pump();
  await _modeTap(tester, sender);
  await _hover(tester, mouse);
  await _afterClick(tester, mouse, sender);
  await _resizeSequence(tester, mouse);
  await mouse.moveTo(center);
  await _resizeTo(tester, viewport + resize);
  await _checkTrackpad(tester, sender);
  await _resizeTo(tester, viewport);
  canvas.update(0, 0, initialScale);
  await tester.pump();
  await _expectPaint(tester, clickPoint, _beforePan);
  // The pinned client sends the pre-pan position on the first hover.
  // Repeat at the identical point after the view settles to prove recovery.
  await _click(tester, mouse, sender,
      at: clickPoint, painted: _afterPan, expectedHit: _beforePan);
  await tester.runAsync(_Click.separateNextClick);
  await _click(tester, mouse, sender,
      at: clickPoint, painted: _afterPan, expectedHit: _afterPan);
  await mouse.removePointer();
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
