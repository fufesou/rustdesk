import 'dart:io';

import 'package:flutter_hbb/consts.dart';
import 'package:flutter_test/flutter_test.dart';

import 'macos_16869.dart';

const disconnectDelay = Duration(seconds: 3);

Future<void> disconnectWithShiftHeld(Observer observer) async {
  final session = DirectSession();
  await session.connect();
  late Map<String, dynamic> held;
  try {
    record('Authenticated direct session ready');
    await setMode(kKeyMapMode);
    await mouse(-pointerOffset);
    final before = await observer.read('Before Shift');
    expect(before['hid'], '');
    expect(before['session'], '');
    await key(shift, true);
    await mouse(pointerOffset);
    held = await observer.read('Shift held before disconnect');
    expect(held['x'], greaterThan(before['x'] as int));
    expect(held['hid'], 'Shift');
    expect(held['session'], 'Shift');
    expect(held['hidKeys'], 'Shift');
    expect(held['sessionKeys'], 'Shift');
  } finally {
    await session.close();
  }
  await Future<void>.delayed(disconnectDelay);
  final after = await observer.read('After disconnect without a Shift key-up');
  await observer.screenshot(after['window'] as int);
  expect(after['moves'], held['moves']);
  expect(after['x'], held['x']);
  observer.checkUp('Disconnect with Shift held', after);
  expect(observer.stuck, isEmpty);
}

Future<void> exerciseDisconnect() async {
  final label = Platform.environment['CASE']!;
  final target = await Process.start(Platform.environment['TARGET']!, [label]);
  target.stderr.listen(stderr.add);
  try {
    await disconnectWithShiftHeld(Observer(target));
  } finally {
    await target.stdin.close();
    expect(await target.exitCode.timeout(processTimeout), 0);
  }
}

void main() {
  macRunnerTest(
    'macOS releases a held modifier on disconnect without a pointer move',
    exerciseDisconnect,
  );
}
