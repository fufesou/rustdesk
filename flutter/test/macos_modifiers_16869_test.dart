import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

import 'macos_16869.dart';

extension ModifierChecks on Observer {
  Future<void> single(String mode, MapEntry<String, PhysicalKeyboardKey> input) async {
    final name = input.key;
    final label = '$mode $name';
    await mouse(-pointerOffset);
    final start = await read('$label start');
    expect(start['hid'], '');
    expect(start['session'], '');
    await key(input.value, true);
    late Map<String, dynamic> moved;
    try {
      final down = await read('$label down');
      expect(down['session'], name);
      expect(down['sessionKeys'], name);
      await mouse(pointerOffset);
      moved = await read('$label held after pointer movement');
      expect(moved['x'], greaterThan(start['x'] as int));
      expect(moved['session'], name);
      expect(moved['hid'], name);
      expect(moved['hidKeys'], name);
    } finally {
      await key(input.value, false);
    }
    final up = await read('$label released with pointer stationary');
    expect(up['x'], moved['x']);
    expect(up['moves'], moved['moves']);
    if (mode == kKeyMapMode && name == 'Cmd') {
      await screenshot(up['window'] as int);
    }
    checkUp(label, up);
    await mouse(-pointerOffset);
    final cleared = await read('$label next move');
    expect(cleared['hid'], '');
    expect(cleared['hidKeys'], '');
  }

  Future<void> shortcut() async {
    await key(cmd, true);
    await key(shift, true);
    await mouse(pointerOffset);
    await key(letter, true);
    final combo = await read('Cmd+Shift+G');
    await key(letter, false);
    await key(shift, false);
    final partial = await read('Shift released with Cmd held');
    await key(cmd, false);
    final up = await read('Cmd+Shift+G released');
    expect(combo['g'], true);
    expect(combo['session'], 'Cmd+Shift');
    expect(up['g'], false);
    expect(partial['session'], 'Cmd');
    if (partial['hid'] != 'Cmd') stuck.add('Shift during Cmd');
    checkUp('Cmd+Shift+G', up);
    await mouse(-pointerOffset);
  }

  Future<void> clicks() async {
    await key(shift, true);
    await mouse(-pointerOffset, type: 'down', modifier: 'shift');
    final modified = await read('Shift click');
    await mouse(-pointerOffset, type: 'up', modifier: 'shift');
    await key(shift, false);
    checkUp('Shift click', await read('Shift click released'));
    await mouse(-pointerOffset, type: 'down');
    final plain = await read('Plain click');
    await mouse(-pointerOffset, type: 'up');
    final after = await read('Plain click after Shift click');
    expect(modified['leftDown'], true);
    expect(modified['hid'], 'Shift');
    expect(plain['leftDown'], true);
    expect(plain['hid'], '');
    expect(after['leftDown'], false);
  }

  Future<void> caps() async {
    for (final locks in [capsLockBit, 0]) {
      await key(letter, true, locks: locks);
      final state = await read('G with lock mask $locks');
      await key(letter, false, locks: locks);
      expect(state['g'], true);
      expect(state['caps'], locks == capsLockBit);
    }
  }

  Future<void> privacy(bool enabled) async {
    final id = gFFI.sessionId;
    await bind.sessionTogglePrivacyMode(
        sessionId: id, implKey: 'privacy_mode_impl_macos', on: enabled);
    await waitUntil(
        () => bind.sessionGetToggleOptionSync(sessionId: id, arg: 'privacy-mode') == enabled,
        'Privacy mode did not switch to $enabled');
    record('Privacy mode confirmed $enabled');
  }

  Future<void> controls() async {
    await setMode(kKeyLegacyMode);
    final start = await read('Legacy start');
    await key(letter, true);
    await key(letter, false);
    expect((await read('Legacy G'))['downs'], greaterThan(start['downs'] as int));
    await setMode(kKeyMapMode);
    await read('local-down');
    try {
      await Future<void>.delayed(settle);
      expect((await read('Independent Shift'))['hid'], 'Shift');
      await key(cmd, true);
      final both = await read('Local Shift and remote Cmd');
      await key(cmd, false);
      final after = await read('Only remote Cmd released');
      expect(both['session'], 'Cmd+Shift');
      expect(after['hid'], 'Shift');
      expect(after['session'], 'Shift');
    } finally {
      await read('local-up');
      await Future<void>.delayed(settle);
    }
    checkUp('independent input', await read('Both released'));
    try {
      await privacy(true);
      await single('Privacy mode', modifiers.entries.first);
    } finally {
      await privacy(false);
    }
    expect(stuck, isEmpty);
  }

  Future<void> run() async {
    await Future<void>.delayed(const Duration(seconds: 3));
    await read('focus');
    await mouse(-pointerOffset);
    expect((await read('Positioned'))['overTarget'], true);
    await mouse(-pointerOffset, type: 'down');
    await mouse(-pointerOffset, type: 'up');
    expect((await read('Ready'))['leftDown'], false);
    if (suite == 'controls') return controls();
    for (final mode in [kKeyMapMode, kKeyTranslateMode]) {
      await setMode(mode);
      for (final modifier in modifiers.entries) {
        await single(mode, modifier);
      }
    }
    await setMode(kKeyMapMode);
    await shortcut();
    record('Stale HID state after release: $stuck');
    expect(stuck, isEmpty, reason: 'A key-up must not require a later mouse event');
    await clicks();
    await caps();
    await key(cmd, true);
    await key(PhysicalKeyboardKey.tab, true);
    final switcher = await read('Cmd+Tab');
    await key(PhysicalKeyboardKey.tab, false);
    await key(cmd, false);
    expect(switcher['session'], 'Cmd');
    expect(switcher['tab'], true);
    checkUp('Cmd+Tab', await read('Cmd+Tab released'));
    expect(stuck, isEmpty);
  }
}

Future<void> exercise() async {
  final session = DirectSession();
  await session.connect();
  try {
    record('Authenticated direct session ready');
    final label = Platform.environment['CASE']!;
    final target = await Process.start(Platform.environment['TARGET']!, [label]);
    target.stderr.listen(stderr.add);
    try {
      await Observer(target).run();
    } finally {
      await target.stdin.close();
      expect(await target.exitCode.timeout(processTimeout), 0);
    }
  } finally {
    await session.close();
  }
}

void main() {
  macRunnerTest('macOS releases modifiers before the next pointer event', exercise);
}
