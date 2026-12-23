import 'dart:async';
import 'dart:ffi' show DynamicLibrary;
import 'dart:io';

import 'package:flutter/gestures.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/common/widgets/remote_input.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/models/model.dart' show CanvasModel;
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

import 'issue13011_ipad_pointer_test.dart' hide main;

const settle = Duration(milliseconds: 500);
const delivery = Duration(seconds: 8);
const pixelTolerance = 2;
final target = File("${env['RUNNER_TEMP']}/target.txt");
const platforms = {
  'windows': (kPeerPlatformWindows, TargetPlatform.windows),
  'linux': (kPeerPlatformLinux, TargetPlatform.linux),
  'macos': (kPeerPlatformMacOS, TargetPlatform.macOS),
};
final platform = platforms[Platform.operatingSystem]!;

Future<List<String>> eventsAfter(int start, String edge) async {
  final clock = Stopwatch()..start();
  while (clock.elapsed < delivery) {
    final events = target.readAsLinesSync().skip(start).toList();
    if (events.any((line) => line.startsWith('$edge '))) return events;
    await Future<void>.delayed(frame);
  }
  throw TimeoutException('Host did not receive $edge');
}

Future<void> hoverAndClick(WidgetTester tester, Sender sender) async {
  final mouse = await tester.createGesture(kind: PointerDeviceKind.mouse);
  final middle = canvas.getSize().center(Offset.zero);
  final point = middle + Offset(CanvasModel.leftToEdge, CanvasModel.topToEdge);
  final origin = middle - gFFI.ffiModel.rect!.center;
  canvas.update(origin.dx, origin.dy, initialScale);
  await mouse.addPointer(location: point - spread);
  await mouse.moveTo(point);
  await tester.pump();
  final start = target.readAsLinesSync().length;
  // Keep the double-tap timer on the widget clock advanced by pump().
  await tester.runAsync(() => Future<void>.delayed(settle));
  await mouse.down(point);
  await tester.runAsync(() => Future<void>.delayed(buttonHold));
  await mouse.up();
  final click = await tester.runAsync(() => eventsAfter(start, 'up'));
  final host = gFFI.ffiModel.rect!.center;
  record('Host click $click at display center $host');
  expect(click!.map((s) => s.split(' ').first), ['down', 'up']);
  for (final line in click) {
    final fields = line.split(' ');
    expect(int.parse(fields[2]), closeTo(host.dx, pixelTolerance));
    expect(int.parse(fields[3]), closeTo(host.dy, pixelTolerance));
  }
  final before = canvas.x;
  await mouse.moveTo(point + spread);
  await tester.pump();
  record('Hover X $before -> ${canvas.x}');
  expect(canvas.x, lessThan(before), reason: 'Auto-pan on oversized desktop');
  await mouse.removePointer();
  await tester.pump(kDoubleTapTimeout);
  record('Mouse ${sender.buttons}');
  expect(sender.buttons, ['left:down', 'left:up']);
}

Future<void> trackpad(WidgetTester tester, Sender sender) async {
  final pad = TestPointer(trackpadDevice, PointerDeviceKind.trackpad);
  canvas.update(0, 0, initialScale);
  await tester.pump();
  final start = target.readAsLinesSync().length;
  await tester.sendEventToBinding(pad.panZoomStart(center));
  // Windows passes raw trackpad deltas to the receiver, in WHEEL_DELTA units.
  const windowsNotch = Offset(0, 120);
  final step = Platform.isWindows ? windowsNotch : scrollStep;
  for (final pan in [step, step * 2, step * 2]) {
    await tester.sendEventToBinding(pad.panZoomUpdate(center, pan: pan));
    await tester.pump(frame);
  }
  await tester.sendEventToBinding(pad.panZoomEnd());
  await tester.pump(kDoubleTapTimeout);
  record('Trackpad Y ${sender.scroll}, canvas ${canvas.x},${canvas.y}');
  expect(sender.scroll, isNotEmpty);
  expect(sender.scroll, everyElement(greaterThan(0)));
  expect(Offset(canvas.x, canvas.y), Offset.zero);
  expect(canvas.scale, initialScale);
  final wheel = await tester.runAsync(() => eventsAfter(start, 'scroll'));
  record('Host scroll $wheel');
  expect(wheel, isNotNull);
  sender.scales.clear();
  final pinchStart = target.readAsLinesSync().length;
  await tester.sendEventToBinding(pad.panZoomStart(center));
  await tester
      .sendEventToBinding(pad.panZoomUpdate(center, scale: trackpadScale));
  await tester.sendEventToBinding(pad.panZoomEnd());
  await tester.pump(kDoubleTapTimeout);
  record('Trackpad pinch local ${canvas.scale}, sent ${sender.scales}');
  expect(sender.scales, [greaterThan(0), 0]);
  expect(canvas.scale, initialScale);
  await checkWindowsZoom(tester, pinchStart);
}

Future<void> checkWindowsZoom(WidgetTester tester, int start) async {
  if (!Platform.isWindows) return;
  final zoom = await tester.runAsync(() => eventsAfter(start, 'zoom'));
  record('Windows Ctrl+wheel $zoom');
  expect(zoom, isNotEmpty);
}

Future<void> replay(WidgetTester tester, Sender sender) async {
  tester.view.devicePixelRatio = 1;
  tester.view.physicalSize = viewport;
  // Same nesting as desktop RemotePage._buildRawTouchAndPointerRegion.
  await tester.pumpWidget(Directionality(
    textDirection: TextDirection.ltr,
    child: RawTouchGestureDetectorRegion(
      ffi: gFFI,
      child: RawPointerMouseRegion(
          inputModel: gFFI.inputModel, child: const SizedBox.expand()),
    ),
  ));
  canvas.updateSize();
  expect(canvas.getDisplayWidth(), greaterThan(viewport.width));
  await hoverAndClick(tester, sender);
  await trackpad(tester, sender);
  if (!Platform.isMacOS) {
    tester.view.physicalSize = viewport + resize;
    await tester.pump();
    canvas.updateSize();
    sender.scales.clear();
    final start = target.readAsLinesSync().length;
    final local = await pinch(tester, 'Touch pinch after mouse and resize');
    record('Touch scale sent ${sender.scales}');
    expect(local, initialScale);
    expect(sender.scales, contains(greaterThan(0)));
    expect(sender.scales.last, 0);
    expect(sender.buttons.where((s) => s == 'left:down'), hasLength(1));
    await checkWindowsZoom(tester, start);
  }
  await tester.runAsync(() => Future<void>.delayed(settle));
}

void main() {
  testWidgets('Desktop mixed input with native loopback', (tester) async {
    isTest = true;
    expect(isDesktop, isTrue);
    final sender = Sender(DynamicLibrary.open(env['LIBRARY']!));
    platformFFI.setBindingForTesting(sender);
    await initGlobalFFI();
    final session = await tester.runAsync(() async {
      final connection = DirectSession();
      await connection.connect(platform.$1);
      return connection;
    });
    expect(session, isNotNull);
    try {
      await replay(tester, sender);
    } finally {
      await tester.pumpWidget(const SizedBox.shrink());
      await tester.runAsync(session!.close);
      tester.view.reset();
    }
  },
      skip: env['ISSUE13011'] != 'desktop',
      timeout: const Timeout(suiteLimit),
      variant: TargetPlatformVariant.only(platform.$2));
}
