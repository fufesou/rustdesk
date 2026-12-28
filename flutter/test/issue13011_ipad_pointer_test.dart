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
final baseline = env['BASELINE'] == 'true';
final expectedPadScale = baseline ? initialScale : trackpadScale;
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
  expect(canvas.scale, expectedPadScale);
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
  canvas.update(0, 0, initialScale);
  await tester.pump();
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

Future<void> _exercise(WidgetTester tester, Sender sender) async {
  expect(await pinch(tester, 'Touch only'), greaterThan(initialScale));
  final mouse = await tester.createGesture(kind: PointerDeviceKind.mouse);
  canvas.update(0, 0, initialScale);
  await mouse.addPointer(location: center - spread);
  await mouse.moveTo(center);
  await tester.pump();
  await _modeTap(tester, sender);
  await _checkAutoPan(tester, mouse);
  await _afterClick(tester, mouse, sender);
  await _resizeSequence(tester, mouse, sender);
  await mouse.moveTo(center);
  await _resizeTo(tester, viewport + resize);
  final trackpadZooms = await _checkTrackpad(tester, sender);
  expect(trackpadZooms, [expectedPadScale, expectedPadScale]);
  await mouse.removePointer();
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
