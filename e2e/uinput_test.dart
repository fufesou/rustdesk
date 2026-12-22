import 'dart:convert';
import 'dart:ffi';
import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/common/widgets/remote_input.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

import 'runner_mouse_test.dart' hide main;

const releaseLimit = Duration(milliseconds: 50);
const held = Duration(milliseconds: 60);
const dragY = 310;
const clickX = 310;
const clickY = 410;
const rates = [125, 250, 250, 250, 250, 250, 1000, 4000, 8000];
final appTrace = File('$directory/app-order.txt');

List<String> buttons(File file) =>
    file.readAsLinesSync().where((s) => !s.startsWith('move ')).toList();

Future<void> startObservation() async {
  expect(File('$directory/portal-approved').existsSync(), isTrue);
  expect(File('$directory/position').readAsStringSync(), 'GdkWaylandDisplay');
  await Future<void>.delayed(deviceSetup);
  // Leave GNOME's post-login overview before presenting the full-screen target.
  await bind.sessionInputKey(
    sessionId: gFFI.sessionId,
    name: 'VK_ESCAPE',
    down: false,
    press: true,
    alt: false,
    ctrl: false,
    shift: false,
    command: false,
  );
  await Future<void>.delayed(const Duration(seconds: 1));
  File('$directory/show-target').writeAsStringSync('show');
  final ready = File('$directory/target-ready');
  await waitUntil(ready.existsSync, 'target not mapped');
  print('MOUSE target ${ready.readAsStringSync()}');
  const focusX = 160;
  const focusY = 120;
  await sendMouse('', focusX, focusY);
  await Future<void>.delayed(settle);
  await sendMouse('down', 0, 0);
  await Future<void>.delayed(settle);
  await sendMouse('up', 0, 0);
  await waitUntil(
      () => buttons(appTrace).length >= 2, 'GNOME target is not in front');
  final focus = buttons(appTrace);
  print('MOUSE focus GTK=$focus');
  checkButtons(focus, const [('down', focusX, focusY), ('up', focusX, focusY)]);
  File('$directory/observe-mouse').writeAsStringSync('observe');
  await waitUntil(trace.existsSync, 'missing guest observer');
  final digest = File('$directory/loaded.sha256').readAsStringSync();
  expect(digest, Platform.environment['RECEIVER_SHA']);
  print('MOUSE GNOME Wayland loaded core=$digest');
}

void checkButtons(List<String> entries, List<(String, int, int)> points) {
  expect(entries, hasLength(points.length));
  for (final (i, entry) in entries.indexed) {
    final fields = entry.split(' ');
    final (type, x, y) = points[i];
    expect(fields.first, type);
    expect(int.parse(fields[3]), closeTo(x, tolerance));
    expect(int.parse(fields[2]), closeTo(y, tolerance));
  }
}

Future<void> stress(Listener listener, Sender sender) async {
  final before = sender.moves;
  final buttonStart = sender.buttons.length;
  final appStart = buttons(appTrace).length;
  final (tail, callUs) = await drag(listener);
  await waitUntil(
      () => trace.readAsStringSync().contains('up '), 'no evdev release');
  tail.stop();
  final elapsed = tail.elapsedMicroseconds;
  final sent = sender.moves - before;
  final kernel = buttons(trace);
  print('MOUSE stress hz=$sampleCount sent=$sent releaseUs=$elapsed '
      'releaseCallUs=$callUs evdev=$kernel');
  await waitUntil(
      () => buttons(appTrace).length >= appStart + 2, 'no GTK release');
  final gtk = buttons(appTrace).skip(appStart).toList();
  print('MOUSE stress GTK=$gtk');
  expect(sent, sampleCount + 1);
  expect(sender.buttons.skip(buttonStart), ['down', 'up']);
  const expected = [('down', dragStart, dragY), ('up', dragEnd, dragY)];
  checkButtons(kernel, expected);
  checkButtons(gtk, expected);
  if (fixed) {
    expect(tail.elapsed, lessThan(releaseLimit));
  } else {
    expect(tail.elapsed, greaterThan(const Duration(seconds: 1)));
  }
}

Future<void> sendMouse(String type, int x, int y) {
  return bind.sessionSendMouse(
    sessionId: gFFI.sessionId,
    msg: jsonEncode({
      'type': type,
      'x': '$x',
      'y': '$y',
      if (type.isNotEmpty) 'buttons': 'left'
    }),
  );
}

// Hold each button long enough to distinguish a drag and a click from switch
// bounce. Send the final move, release, new move and press back to back.
Future<void> immediateClick(int trial) async {
  final start = buttons(appTrace).length;
  final kernelStart = buttons(trace).length;
  await sendMouse('', dragStart, dragY);
  await sendMouse('down', 0, 0);
  await Future<void>.delayed(held);
  if (trial == rates.indexOf(sampleCount)) {
    final sweep = Stopwatch()..start();
    for (var i = 0; i < sampleCount; i++) {
      while (sweep.elapsedMicroseconds < i * samplePeriodUs) {
        await Future<void>.delayed(Duration.zero);
      }
      await sendMouse('', 150 + i % 200, dragY);
    }
    print(
        'MOUSE pre-click reports=$sampleCount elapsedUs=${sweep.elapsedMicroseconds}');
  }
  await sendMouse('', dragEnd, dragY);
  final clock = Stopwatch()..start();
  await sendMouse('', lineEnd, dragY);
  await sendMouse('up', 0, 0);
  await sendMouse('', clickX, clickY);
  await sendMouse('down', 0, 0);
  clock.stop();
  await Future<void>.delayed(held);
  await sendMouse('up', 0, 0);
  await waitUntil(
      () => buttons(trace).length >= kernelStart + 4, 'missing evdev click');
  final kernel = buttons(trace).skip(kernelStart).toList();
  print('MOUSE immediate trial=$trial submitUs=${clock.elapsedMicroseconds} '
      'evdev=$kernel');
  await waitUntil(
      () => buttons(appTrace).length >= start + 4, 'missing GTK click');
  final gtk = buttons(appTrace).skip(start).toList();
  print('MOUSE immediate trial=$trial GTK=$gtk');
  const expected = [
    ('down', dragStart, dragY),
    ('up', lineEnd, dragY),
    ('down', clickX, clickY),
    ('up', clickX, clickY)
  ];
  checkButtons(kernel, expected);
  checkButtons(gtk, expected);
}

Future<void> checkRates(Listener input, Sender sender) async {
  for (final (trial, hz) in rates.indexed) {
    final start = buttons(appTrace).length;
    final before = sender.moves;
    final step = await straightDrag(input, sender, hz);
    await waitUntil(
        () => buttons(appTrace).length >= start + 2, 'missing GTK drag');
    final gtk = buttons(appTrace).skip(start).toList();
    final sent = sender.moves - before;
    print(
        'MOUSE straight trial=$trial hz=$hz sent=$sent minStep=$step GTK=$gtk');
    expect(sent, hz + 1);
    checkButtons(
        gtk, const [('down', dragStart, dragY), ('up', lineEnd, dragY)]);
  }
  final sustained = Platform.environment['CLICK_CASE'] == 'sustained';
  print('MOUSE click cases=${sustained ? "sustained 4 kHz" : "all"}');
  for (var i = 0; i < rates.length; i++) {
    if (sustained && rates[i] != sampleCount) continue;
    await Future<void>.delayed(settle);
    await immediateClick(i);
  }
}

void main() {
  testWidgets('Unsampled controller to a GNOME Wayland uinput receiver',
      (tester) async {
    isTest = true;
    final sender =
        Sender(DynamicLibrary.open(Platform.environment['LIBRARY']!));
    platformFFI.setBindingForTesting(sender);
    await initGlobalFFI();
    await tester.pumpWidget(RawPointerMouseRegion(
        inputModel: gFFI.inputModel, child: const SizedBox.expand()));
    final listener = tester.widget<Listener>(find
        .descendant(
            of: find.byType(RawPointerMouseRegion),
            matching: find.byType(Listener))
        .first);
    final result = await tester.runAsync(() async {
      await bind.mainInit(
          appDir: Platform.environment['RUNNER_TEMP']!, customClientConfig: '');
      final session = DirectSession();
      await session.connect();
      try {
        await startObservation();
        await stress(listener, sender);
        await checkRates(listener, sender);
        return true;
      } finally {
        await session.close();
      }
    });
    expect(result, isTrue);
  }, timeout: const Timeout(Duration(seconds: 150)));
}
