import 'dart:convert';
import 'dart:ffi' show DynamicLibrary;
import 'dart:io';
import 'dart:ui' as ui;

import 'package:flutter/gestures.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

import 'issue13011_ipad_pointer_test.dart' hide main;

part 'issue13011_android.dart';

const settle = Duration(milliseconds: 2000);
const midScale = (initialScale + trackpadScale) / 2;
const tolerance = 2;
final previous = env['BUILD_LABEL'] == 'previous';
final master = env['BUILD_LABEL'] == 'master';

class AndroidSender extends Sender {
  AndroidSender(super.lib);
  final mouse = <String>[];

  @override
  Future<void> sessionSendMouse(
      {required SessionID sessionId, required String msg, dynamic hint}) {
    final event = jsonDecode(msg);
    final type = event['type'] ?? '';
    mouse.add(type == '' ? "move ${event['x']} ${event['y']}" : type);
    return super.sessionSendMouse(sessionId: sessionId, msg: msg, hint: hint);
  }
}

Future<List<String>> observe(WidgetTester tester, String stage) async {
  final events = await tester.runAsync(() async {
    if (stage != 'focus') await Future<void>.delayed(settle);
    final result =
        await Process.run('/usr/bin/python3', [env['PEER_DRIVER']!, stage]);
    if (result.exitCode != 0) {
      throw StateError('Android $stage: ${result.stderr}');
    }
    return (jsonDecode(result.stdout) as List).cast<String>();
  });
  expect(events, isNotNull);
  record('Android $stage: $events');
  return events!;
}

void expectClick(List<String> events, Offset expected) {
  expect(events.map((line) => line.split(' ').first), ['DOWN', 'UP', 'CLICK']);
  for (final line in events.take(2)) {
    final fields = line.split(' ');
    expect(int.parse(fields[1]), closeTo(expected.dx, tolerance));
    expect(int.parse(fields[2]), closeTo(expected.dy, tolerance));
  }
}

Future<void> touchThenTrackpad(
    WidgetTester tester, AndroidSender sender) async {
  canvas.update(0, 0, initialScale);
  await tester.pump();
  await tester.runAsync(() => tester.tapAt(center));
  await tester.pump(kDoubleTapTimeout);
  final touch = await observe(tester, 'touch');
  record('First tap mouse messages: ${sender.mouse}');
  expectClick(touch, center);
  final mouse = await tester.createGesture(kind: PointerDeviceKind.mouse);
  await mouse.addPointer(location: center - spread);
  await mouse.moveTo(center);
  await tester.pump();
  Offset target() => gFFI.cursorModel.getRemotePosInRect(center)!;
  final before = target();
  final pad = TestPointer(trackpadDevice, PointerDeviceKind.trackpad);
  await tester.sendEventToBinding(pad.panZoomStart(center));
  final start = target();
  for (final scale in [midScale, trackpadScale]) {
    await tester.sendEventToBinding(pad.panZoomUpdate(center, scale: scale));
    await tester.pump(frame);
  }
  await tester.sendEventToBinding(pad.panZoomEnd());
  await tester.pump(kDoubleTapTimeout);
  final end = target();
  await mouse.removePointer();
  record('Trackpad target: hover=$before start=$start end=$end');
  record(
      'Trackpad after touch: scale=${canvas.scale}, remote scales=${sender.scales}');
  expect(canvas.scale, previous ? initialScale : trackpadScale);
  expect(sender.scales, isEmpty);
  await observe(tester, 'pad');
  if (!master && !previous) {
    expect([before, start, end], everyElement(center));
  }
}

Future<TestGesture> hover(WidgetTester tester) async {
  canvas.update(0, 0, initialScale);
  await tester.pump();
  final mouse = await tester.createGesture(kind: PointerDeviceKind.mouse);
  await mouse.addPointer(location: center);
  await mouse.moveTo(clickPoint);
  await tester.pump();
  return mouse;
}

Future<TestGesture> hoverAndResize(WidgetTester tester) async {
  final mouse = await hover(tester);
  tester.view.physicalSize = viewport + resize;
  await tester.pump();
  canvas.updateSize();
  return mouse;
}

Future<void> fingerPinch(WidgetTester tester) async {
  canvas.update(0, 0, initialScale);
  await tester.pump();
  // Android starts a press on the first touch. Allow its native move to
  // complete before the second finger ends the gesture.
  final left = await tester.runAsync(() async {
    final finger = await tester.startGesture(center - spread);
    await Future<void>.delayed(frame);
    return finger;
  });
  final right = await tester.startGesture(center + spread);
  for (var step = 0; step < steps; step++) {
    await left!.moveBy(-increment);
    await right.moveBy(increment);
    await tester.pump(frame);
  }
  await tester.runAsync(() async {
    await left!.up();
    await right.up();
  });
  await tester.pump(kDoubleTapTimeout);
}

Future<void> verifyPinch(WidgetTester tester, AndroidSender sender) async {
  final mouse = await hoverAndResize(tester);
  sender.mouse.clear();
  await fingerPinch(tester);
  final scale = canvas.scale;
  record('Touch pinch after mouse and resize: $initialScale -> $scale');
  final events = await observe(tester, 'pinch');
  record('Pinch mouse messages: ${sender.mouse}');
  if (master) {
    expect(scale, initialScale);
    expect(events, isEmpty);
  } else {
    expect(scale, greaterThan(initialScale));
    final under = gFFI.cursorModel.getRemotePosInRect(clickPoint)!;
    final move = 'move ${under.dx.toInt()} ${under.dy.toInt()}';
    final start = center - spread;
    expect(sender.mouse, [
      'move ${start.dx.toInt()} ${start.dy.toInt()}',
      'down',
      if (previous) move,
      'up',
      if (!previous) move,
    ]);
    if (previous) {
      expect(events.first, 'DOWN ${start.dx.toInt()} ${start.dy.toInt()}');
      expect(events, contains('UP ${under.dx.toInt()} ${under.dy.toInt()}'));
    } else {
      expectClick(events, start);
    }
  }
  await mouse.removePointer();
  tester.view.physicalSize = viewport;
  await tester.pump();
  canvas.updateSize();
}

Future<void> verifyDuplicate(WidgetTester tester, AndroidSender sender,
    {bool displaced = false}) async {
  // Timing and distance from rustdesk/rustdesk#14515, comment 4039816623.
  const delay = Duration(milliseconds: 537);
  const displacement = Offset(-494, 0);
  final echo = displaced ? clickPoint + displacement : clickPoint;
  if (displaced) {
    tester.view.physicalSize = viewport;
    await tester.pump();
    canvas.updateSize();
  }
  final mouse = await hoverAndResize(tester);
  expect(gFFI.cursorModel.getRemotePosInRect(echo), isNotNull);
  final target = gFFI.cursorModel.getRemotePosInRect(clickPoint)!;
  record('After resize: hover=$clickPoint, image under mouse=$target');
  sender.buttons.clear();
  final elapsed = Stopwatch()..start();
  await mouse.down(clickPoint);
  await tester.runAsync(() => Future<void>.delayed(buttonHold));
  await mouse.up();
  await tester.pump(frame);
  await tester.runAsync(() async {
    final remaining = delay - elapsed.elapsed;
    if (displaced && remaining > Duration.zero) {
      await Future<void>.delayed(remaining);
    }
    record('Touch at $echo after ${elapsed.elapsedMilliseconds}ms');
    expect(elapsed.elapsed, lessThan(clickFilter));
    await tester.tapAt(echo);
  });
  await tester.pump(kDoubleTapTimeout);
  final events = await observe(tester, 'duplicate');
  record('Click and touch at $echo: ${sender.buttons}');
  expect(sender.buttons, ['left:down', 'left:up', if (previous) 'left:down']);
  if (previous) {
    expect(events, contains('LONG_PRESS'));
  } else {
    // Master auto-pans the image, but its cursor stays at the last hover.
    expectClick(events, master ? clickPoint : target);
  }
  if (!master && !previous) {
    await verifyHold(tester, mouse, sender, stylus: displaced);
  }
  await mouse.removePointer();
}

Future<void> verifyHold(
    WidgetTester tester, TestGesture mouse, AndroidSender sender,
    {required bool stylus}) async {
  final kind = stylus ? PointerDeviceKind.stylus : PointerDeviceKind.touch;
  final target = stylus ? center : clickPoint + const Offset(20, 0);
  final delay = stylus ? kLongPressTimeout - buttonHold : afterClick;
  const tapWindow = Duration(seconds: 2);
  final duration = kLongPressTimeout * 2;
  sender.buttons.clear();
  final elapsed = Stopwatch()..start();
  await tester.runAsync(() async {
    await mouse.down(clickPoint);
    await Future<void>.delayed(buttonHold);
    await mouse.up();
    await Future<void>.delayed(delay);
  });
  await tester.pump(delay);
  final age = elapsed.elapsed;
  expect(age, stylus ? lessThan(clickFilter) : greaterThan(clickFilter));
  expect(age, lessThan(tapWindow));
  final finger = await tester.runAsync(() async {
    final contact = await tester.startGesture(target, kind: kind);
    await Future<void>.delayed(duration);
    return contact;
  });
  await tester.pump(duration);
  await tester.runAsync(() => finger!.up());
  await tester.pump(kDoubleTapTimeout);
  final events = await observe(tester, 'hold');
  record(
      '${stylus ? 'Stylus' : 'Finger'} hold ${age.inMilliseconds}ms after mouse down: ${sender.buttons}');
  expect(sender.buttons, ['left:down', 'left:up', 'left:down', 'left:up']);
  expectClick(events.take(3).toList(), clickPoint);
  // 1.2.3 ends the current contact 800 ms after the preceding mouse down.
  if (stylus && env['HOST_VERSION'] == '1.2.3') {
    expectClick(events.skip(3).toList(), target);
    return;
  }
  final point = '${target.dx.toInt()} ${target.dy.toInt()}';
  expect(events.skip(3), ['DOWN $point', 'LONG_PRESS', 'UP $point']);
}

void main() {
  testWidgets('iOS input to an official Android host', (tester) async {
    isTest = true;
    expect(isMobile && isIOS && !isDesktop, isTrue);
    final sender = AndroidSender(DynamicLibrary.open(env['LIBRARY']!));
    platformFFI.setBindingForTesting(sender);
    await initGlobalFFI();
    final session = await tester.runAsync(() async {
      final connection = DirectSession();
      await connection.connect(kPeerPlatformAndroid);
      return connection;
    });
    expect(session, isNotNull);
    try {
      expect(gFFI.ffiModel.touchMode, isTrue);
      await observe(tester, 'focus');
      final display = gFFI.ffiModel.rect!;
      final recorder = ui.PictureRecorder();
      ui.Canvas(recorder).drawRect(display, Paint());
      final picture = recorder.endRecording();
      await gFFI.imageModel.update(
          picture.toImageSync(display.width.toInt(), display.height.toInt()));
      picture.dispose();
      await mount(tester);
      await fingerPinch(tester);
      record('Touch-only pinch: $initialScale -> ${canvas.scale}');
      expect(canvas.scale, greaterThan(initialScale));
      await observe(tester, 'touchOnly');
      sender.mouse.clear();
      await touchThenTrackpad(tester, sender);
      // Master still has the touch detector before resize. Undo its auto-pan.
      if (!previous) {
        final mouse = await hover(tester);
        canvas.update(0, 0, initialScale);
        await tester.pump();
        record('Stylus before resize');
        await verifyHold(tester, mouse, sender, stylus: true);
        await mouse.removePointer();
      }
      await verifyPinch(tester, sender);
      await verifyDuplicate(tester, sender);
      if (!previous) {
        await verifyDuplicate(tester, sender, displaced: true);
        await verifyEchoPair(tester, sender);
        await verifyPostEchoTap(tester, sender);
        if (!master) {
          await verifyFingerDoubleTap(tester, sender);
          await verifyTapDrift(tester, sender);
          await verifyBlockedTap(tester, sender);
        }
      }
      record('Completed Android receiver replay');
    } finally {
      await tester.pumpWidget(const SizedBox.shrink());
      await tester.pump(kDoubleTapTimeout);
      gFFI.imageModel.disposeImage();
      await tester.runAsync(session!.close);
      tester.view.reset();
    }
  },
      skip: env['ISSUE13011'] != 'android-peer',
      timeout: const Timeout(suiteLimit),
      variant: TargetPlatformVariant.only(TargetPlatform.iOS));
}
