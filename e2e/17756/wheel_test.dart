import 'dart:ffi';
import 'dart:io';

import 'package:flutter/gestures.dart';
import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/common/widgets/remote_input.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/model.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

import 'runner_mouse_test.dart' show DirectSession, directory, waitUntil;

const settle = Duration(milliseconds: 700);
const replaySettle = Duration(milliseconds: 1600);
const notch = 40.0;
const horizontal = Offset(notch, 0);
const vertical = Offset(0, notch);
final trace = File('$directory/target.txt');
final results = File(Platform.environment['RESULTS']!);

void record(String message) {
  results.writeAsStringSync('$message\n', mode: FileMode.append, flush: true);
}

Offset position() {
  final line =
      trace.readAsLinesSync().lastWhere((s) => s.startsWith('offset '));
  final fields = line.split(' ');
  return Offset(double.parse(fields[1]), double.parse(fields[2]));
}

Future<void> shift(bool down) async {
  await bind.sessionHandleFlutterKeyEvent(
    sessionId: gFFI.sessionId,
    character: '',
    usbHid: PhysicalKeyboardKey.shiftLeft.usbHidUsage & 0xffff,
    lockModes: 0,
    downOrUp: down,
  );
  await Future<void>.delayed(settle);
}

Future<void> captureTarget(String label) async {
  final window =
      trace.readAsLinesSync().singleWhere((s) => s.startsWith('window '));
  final id = int.parse(window.split(' ').last);
  expect(id, greaterThan(0));
  final file = '${results.parent.path}/$label.png';
  final capture =
      await Process.run('/usr/sbin/screencapture', ['-x', '-o', '-l$id', file]);
  expect(capture.exitCode, 0, reason: capture.stderr.toString());
  expect(File(file).lengthSync(), greaterThan(0));
}

Future<Offset> wheel(Listener input, Offset delta, String label) async {
  final start = position();
  final lines = trace.readAsLinesSync().length;
  input.onPointerSignal!(PointerScrollEvent(scrollDelta: delta));
  await Future<void>.delayed(
      Platform.environment['REPLAY'] == 'true' ? replaySettle : settle);
  final events =
      trace.readAsLinesSync().skip(lines).where((s) => s.startsWith('wheel '));
  final movement = position() - start;
  record('$label input=$delta app=${events.toList()} moved=$movement');
  return movement;
}

void expectAxis(Offset moved, Axis axis) {
  final x = axis == Axis.horizontal;
  expect(x ? moved.dx : moved.dy, isNot(0));
  expect(x ? moved.dy : moved.dx, 0);
}

Future<bool> exercise(Listener input, String mode) async {
  final id = gFFI.sessionId;
  await bind.sessionSetKeyboardMode(sessionId: id, value: mode);
  expect(await bind.sessionGetKeyboardMode(sessionId: id), mode);
  final normal = await wheel(input, horizontal, '$mode plain-x');
  expectAxis(normal, Axis.horizontal);
  await shift(true);
  late final Offset forward;
  late final Offset backward;
  try {
    final converted = await wheel(input, vertical, '$mode shift-y');
    expectAxis(converted, Axis.horizontal);
    if (mode == kKeyMapMode) await captureTarget('before');
    forward = await wheel(input, horizontal, '$mode shift-x');
    if (mode == kKeyMapMode) await captureTarget('forward');
    backward = await wheel(input, -horizontal, '$mode shift-minus-x');
    if (mode == kKeyMapMode) await captureTarget('backward');
  } finally {
    await shift(false);
  }
  final released = await wheel(input, vertical, '$mode released-y');
  expectAxis(released, Axis.vertical);
  if (forward == Offset.zero && backward == Offset.zero) return false;
  expectAxis(forward, Axis.horizontal);
  expectAxis(backward, Axis.horizontal);
  expect(forward, normal);
  expect(backward, -normal);
  return true;
}

Future<List<Offset>> replay(
    Listener input, String controller, String label) async {
  final root = Platform.environment['RUNNER_TEMP'];
  final rows = File('$root/$controller.events').readAsLinesSync();
  final moves = <Offset>[];
  var pressed = false;
  try {
    for (final row in rows) {
      final parts = row.split(' ');
      if (parts.first == 'shift') {
        pressed = bool.parse(parts[1]);
        record('$label $row');
        await shift(pressed);
        continue;
      }
      expect(parts.first, 'wheel');
      expect(bool.parse(parts[3]), pressed);
      final delta = Offset(double.parse(parts[1]), double.parse(parts[2]));
      moves.add(await wheel(input, delta, '$label shift=$pressed'));
    }
  } finally {
    if (pressed) await shift(false);
  }
  expect(pressed, isFalse);
  expect(moves, hasLength(4));
  return moves;
}

Future<void> verifyLinear(Listener input) async {
  final id = gFFI.sessionId;
  await bind.sessionSetKeyboardMode(sessionId: id, value: kKeyMapMode);
  expect(await bind.sessionGetKeyboardMode(sessionId: id), kKeyMapMode);
  final samples = <String, List<Offset>>{};
  for (final host in ['off', 'on']) {
    if (host == 'on') {
      File('$directory/enable-linear').createSync();
      final ready = File('$directory/linear-active');
      await ready.parent
          .watch()
          .firstWhere((_) => ready.existsSync())
          .timeout(const Duration(seconds: 95));
    }
    for (final controller in ['off', 'on']) {
      final label = 'controller=$controller receiver=$host';
      samples[label] = await replay(input, controller, label);
    }
  }
  checkSamples(samples);
}

void checkSamples(Map<String, List<Offset>> samples) {
  final losses = <String>[];
  final plain = samples.values.first.first.dy.abs();
  for (final MapEntry(key: label, value: moves) in samples.entries) {
    expectAxis(moves.first, Axis.vertical);
    expect(moves.last, -moves.first, reason: label);
    if (label.endsWith('receiver=on')) {
      expect(moves.first.dy.abs(), greaterThan(plain),
          reason: 'LinearMouse must affect receiver vertical input');
    }
    if (moves[1] == Offset.zero && moves[2] == Offset.zero) {
      losses.add(label);
    } else {
      expectAxis(moves[1], Axis.horizontal);
      expect(moves[2], -moves[1], reason: label);
    }
  }
  record('Lost both Shift notches: $losses');
  expect(
      losses,
      Platform.environment['CASE'] == 'fix'
          ? isEmpty
          : equals([
              'controller=on receiver=off',
              'controller=on receiver=on',
            ]));
}

Future<void> verify(Listener input) async {
  await bind.mainInit(
      appDir: Platform.environment['RUNNER_TEMP']!, customClientConfig: '');
  final session = DirectSession();
  await session.connect();
  try {
    record('Direct macOS session established');
    File('$directory/connected').createSync();
    await waitUntil(
        () => trace.existsSync() && trace.readAsLinesSync().contains('ready'),
        'AppKit target');
    await Future<void>.delayed(settle);
    if (Platform.environment['REPLAY'] == 'true') {
      await verifyLinear(input);
      return;
    }
    final lost = <String>[];
    const modes = [kKeyLegacyMode, kKeyMapMode, kKeyTranslateMode];
    for (final mode in modes) {
      if (!await exercise(input, mode)) lost.add(mode);
    }
    record('Modes losing Shift + horizontal wheel: $lost');
    final variant = Platform.environment['CASE'];
    expect(variant, isIn(['release', 'master', 'fix']));
    expect(lost, variant == 'fix' ? isEmpty : equals(modes));
  } finally {
    await session.close();
  }
}

void main() {
  testWidgets('macOS Shift + wheel moves the remote AppKit document',
      (tester) async {
    isTest = true;
    final library = DynamicLibrary.open(Platform.environment['LIBRARY']!);
    platformFFI
        .setBindingForTesting(RustdeskImpl.raw(RustdeskPlatform(library)));
    await initGlobalFFI();
    await tester.pumpWidget(RawPointerMouseRegion(
        inputModel: gFFI.inputModel, child: const SizedBox.expand()));
    final input = tester.widget<Listener>(find
        .descendant(
            of: find.byType(RawPointerMouseRegion),
            matching: find.byType(Listener))
        .first);
    final passed = await tester.runAsync(() async {
      await verify(input);
      return true;
    });
    expect(passed, isTrue);
  }, timeout: const Timeout(Duration(seconds: 150)));
}
