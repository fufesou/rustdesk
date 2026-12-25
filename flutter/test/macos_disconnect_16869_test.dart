import 'dart:ffi';
import 'dart:io';

import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

import 'macos_modifiers_16869_test.dart' hide main;
import 'runner_mouse_test.dart' show DirectSession;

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
  await bind.mainInit(appDir: Platform.environment['RUNNER_TEMP']!, customClientConfig: '');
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
  testWidgets(
    'macOS releases a held modifier on disconnect without a pointer move',
    (tester) async {
      isTest = true;
      final library = DynamicLibrary.open(Platform.environment['LIBRARY']!);
      platformFFI.setBindingForTesting(RustdeskImpl.raw(RustdeskPlatform(library)));
      await initGlobalFFI();
      final success = await tester.runAsync(() async {
        await exerciseDisconnect();
        return true;
      });
      expect(success, isTrue);
    },
    timeout: const Timeout(Duration(seconds: 90)),
  );
}
