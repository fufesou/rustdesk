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
part 'issue13011_mouse.dart';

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
const scrollStep = Offset(0, 40);
final env = Platform.environment;
final results = File(env['RESULTS']!);
final canvas = gFFI.canvasModel;

void record(String line) =>
    results.writeAsStringSync('$line\n', mode: FileMode.append, flush: true);

Future<void> mount(WidgetTester tester) async {
  tester.view.devicePixelRatio = 1;
  tester.view.physicalSize = viewport;
  if (!gFFI.ffiModel.isPeerAndroid) await _loadMarkers(tester);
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
  // Start both touches outside the previous click's double-tap radius.
  final focus =
      sinceDown == null ? center : center.translate(0, kDoubleTapSlop);
  final elapsed = sinceDown?.elapsed;
  final left = await tester.startGesture(focus - spread);
  final right = await tester.startGesture(focus + spread);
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

Future<List<double>> _checkTrackpad(WidgetTester tester, Sender sender) async {
  final pad = TestPointer(trackpadDevice, PointerDeviceKind.trackpad);
  canvas.update(0, 0, initialScale);
  await tester.pump();
  await tester.sendEventToBinding(pad.panZoomStart(center));
  for (final pan in [scrollStep, scrollStep * 2, scrollStep * 2]) {
    await tester.sendEventToBinding(pad.panZoomUpdate(center, pan: pan));
    await tester.pump(frame);
  }
  await tester.sendEventToBinding(pad.panZoomEnd());
  await tester.pump(kDoubleTapTimeout);
  await tester.runAsync(() => _waitForMac('AppKit vertical scroll',
      () => _macLog.readAsLinesSync().any((s) => s.startsWith('scroll '))));
  record('Trackpad scroll: local=(${canvas.x}, ${canvas.y})');
  expect(Offset(canvas.x, canvas.y), Offset.zero);
  expect(canvas.scale, initialScale);
  const topInset = 24.0;
  tester.view.padding = const FakeViewPadding(top: topInset);
  await tester.pump();
  final origin = tester.getTopLeft(find.byKey(const ValueKey('remote-image')));
  expect(origin, const Offset(0, topInset));
  await _trackpadPinch(tester, sender, origin + center);
  expect(canvas.scale, trackpadScale);
  final focus = Offset(canvas.x, canvas.y) + center * canvas.scale;
  record('Trackpad pinch with top inset $topInset: focus=$focus');
  expect(focus, center, reason: 'Keep the marker under the pointer');
  tester.view.resetPadding();
  final model = gFFI.ffiModel;
  // Only the Flutter routing flag changes. The loopback host stays a Mac.
  model.pi.platform = kPeerPlatformLinux;
  await _trackpadPinch(tester, sender, center);
  final linux = canvas.scale;
  model.pi.platform = kPeerPlatformMacOS;
  model.setViewOnly(endpoint, true);
  expect(model.viewOnly, isTrue);
  await _trackpadPinch(tester, sender, center);
  model.setViewOnly(endpoint, false);
  return [linux, canvas.scale];
}

Future<void> _resizeTo(WidgetTester tester, Size size) async {
  tester.view.physicalSize = size;
  await tester.pump();
  canvas.updateSize();
}

Future<void> _modeTap(WidgetTester tester, Sender sender) async {
  final expected = env['MODE'] == 'touch' ? _finger : _cursor;
  if (expected == _cursor) {
    await _moveFinger(tester, -spread);
    expect(await pinch(tester, 'Pinch after moving the cursor with one finger'),
        greaterThan(initialScale));
  }
  await _expectPaint(tester, expected.point, expected);
  final tap = _Click();
  sender.buttons.clear();
  // Tap-up awaits the native mouse move and button press before releasing.
  await tester.runAsync(() async {
    await tester.tapAt(_finger.point);
    await tap.check('One-finger tap', expected, held: false);
    await _Click.separateNextClick();
  });
  await tester.pump(kDoubleTapTimeout);
  expect(sender.buttons, ['left:down', 'left:up']);
}

Future<List<double>> _hover(WidgetTester tester, TestGesture mouse) async {
  canvas.update(0, 0, initialScale);
  await mouse.moveTo(center);
  await tester.pump();
  final offset = canvas.x;
  await mouse.moveTo(center + spread);
  await tester.pump();
  record('Hover with follow off: x=$offset -> ${canvas.x}');
  final positions = [offset, canvas.x];
  expect(
      await pinch(tester, 'Hover without resize'), greaterThan(initialScale));
  return positions;
}

Future<Stopwatch> _click(WidgetTester tester, TestGesture mouse, Sender sender,
    {required Offset at, required _Marker target}) async {
  final start = _cursorLog.readAsLinesSync().length;
  await mouse.moveTo(at);
  await tester.pump();
  if (target == _beforePan) await _capture(tester, 'hover');
  final hover = target == _afterPinch ? _beforePan : target;
  await _expectPaint(tester, at, hover);
  await tester.runAsync(() => _waitForMac(
      'Fresh hover at $at',
      () => _cursorLog.readAsLinesSync().skip(start).any((s) =>
          s.startsWith('move ') && s.endsWith(' ${hover.point.dx.round()}'))));
  final expected = gFFI.ffiModel.touchMode ? target : hover;
  if (target == _afterPinch) {
    await _resizeTo(tester, viewport + resize);
    await pinch(tester, 'Touch pinch with a stationary mouse');
    await _expectPaint(tester, at, target);
    final cursor = gFFI.cursorModel;
    final hotspot = Offset(canvas.x, canvas.y + canvas.getAdjustY()) +
        Offset(cursor.x, cursor.y) * canvas.scale;
    await _expectPaint(tester, hotspot, expected);
  }
  final observed = _Click();
  sender.buttons.clear();
  final sinceDown = Stopwatch();
  await tester.runAsync(() async {
    sinceDown.start();
    await mouse.down(at);
    await Future<void>.delayed(buttonHold);
    await mouse.up();
    await observed.check('Mouse click at $at', expected, held: true);
  });
  await tester.pump();
  expect(sender.buttons, ['left:down', 'left:up']);
  return sinceDown;
}

Future<void> _afterClick(
    WidgetTester tester, TestGesture mouse, Sender sender) async {
  final origin = center - _steady.point;
  canvas.update(origin.dx, origin.dy, initialScale);
  await tester.pump();
  final elapsed =
      await _click(tester, mouse, sender, at: center, target: _steady);
  final early = await pinch(tester, 'Inside click filter',
      sinceDown: elapsed, timing: lessThan(clickFilter));
  await tester.runAsync(() => Future<void>.delayed(afterClick));
  final delayed = await pinch(tester, 'After click filter expires',
      sinceDown: elapsed, timing: greaterThan(clickFilter));
  expect(early, greaterThan(initialScale));
  expect(delayed, greaterThan(initialScale));
}

Future<List<double>> _resizeSequence(
    WidgetTester tester, TestGesture mouse) async {
  await mouse.moveTo(center - spread);
  await _resizeTo(tester, viewport + resize);
  final first = await pinch(tester, 'Hover and resize, first pinch');
  await _capture(tester, 'pinch');
  final repeat = await pinch(tester, 'Hover and resize, repeat pinch');
  await _resizeTo(tester, viewport);
  expect(await pinch(tester, 'Resize after returning to touch'),
      greaterThan(initialScale));
  return [first, repeat];
}

Future<void> _exercise(WidgetTester tester, Sender sender) async {
  expect(await pinch(tester, 'Touch only'), greaterThan(initialScale));
  final mouse = await tester.createGesture(kind: PointerDeviceKind.mouse);
  canvas.update(0, 0, initialScale);
  await mouse.addPointer(location: center - spread);
  await mouse.moveTo(center + spread);
  await tester.pump();
  await _modeTap(tester, sender);
  final positions = await _hover(tester, mouse);
  await _afterClick(tester, mouse, sender);
  final zooms = await _resizeSequence(tester, mouse);
  await mouse.moveTo(center);
  await _resizeTo(tester, viewport + resize);
  final trackpadZooms = await _checkTrackpad(tester, sender);
  await _resizeTo(tester, viewport);
  canvas.update(0, 0, initialScale);
  await tester.pump();
  await _expectPaint(tester, clickPoint, _beforePan);
  await _click(tester, mouse, sender, at: clickPoint, target: _beforePan);
  await tester.runAsync(_Click.separateNextClick);
  final origin = clickPoint - _afterPan.point;
  canvas.update(origin.dx, origin.dy, initialScale);
  await tester.pump();
  await _click(tester, mouse, sender, at: clickPoint, target: _afterPan);
  await tester.runAsync(() => Future<void>.delayed(afterClick));
  canvas.update(0, 0, initialScale);
  await mouse.moveTo(center);
  await _click(tester, mouse, sender, at: clickPoint, target: _afterPinch);
  if (env['MODE'] == 'mouse') await _switchInputs(tester, mouse);
  await mouse.removePointer();
  expect(positions, [0, 0], reason: 'Hover must not move the viewport');
  expect(zooms, everyElement(greaterThan(initialScale)));
  expect(trackpadZooms, [trackpadScale, trackpadScale]);
}

void main() {
  testWidgets('13011 mobile pointer replay over a direct Mac session',
      (tester) async {
    isTest = true;
    expect(isMobile && isIOS && !isDesktop, isTrue);
    final sender = Sender(DynamicLibrary.open(env['LIBRARY']!));
    platformFFI.setBindingForTesting(sender);
    await initGlobalFFI();
    // The login completer must run on the same real event loop as the native stream.
    final session = await tester.runAsync(() async {
      final connection = DirectSession();
      await connection.connect(kPeerPlatformMacOS);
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
