import 'package:flutter/services.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

import 'macos_16869.dart';

const burstCount = 5;
const targetStartup = Duration(seconds: 3);

extension ModifierChecks on Observer {
  Future<void> single(
      String mode, MapEntry<String, PhysicalKeyboardKey> input) async {
    final name = input.key;
    final right = rightModifiers[name] == input.value;
    final keyName = right ? 'Right $name' : name;
    // On macOS 26 a right-hand flagsChanged event can set the left keyState bit.
    // Verify the side from the window's event keycodes and check both bits on release.
    final heldKey = right ? anyOf(name, keyName) : equals(name);
    final label = '$mode $keyName';
    await mouse(-pointerOffset);
    if (right) await observeWindow();
    final start = await read('$label start');
    expect(start['hid'], '');
    expect(start['session'], '');
    await key(input.value, true);
    late Map<String, dynamic> moved;
    try {
      final down = await read('$label down');
      expect(down['session'], name);
      expect(down['sessionKeys'], heldKey);
      if (right) expect(down['modifierEvents'], [keyName]);
      await mouse(pointerOffset);
      moved = await read('$label held after pointer movement');
      expect(moved['x'], greaterThan(start['x'] as int));
      expect(moved['session'], name);
      expect(moved['hid'], name);
      expect(moved['sessionKeys'], heldKey);
      expect(moved['hidKeys'], heldKey);
    } finally {
      await key(input.value, false);
    }
    final up = await read('$label released with pointer stationary');
    checkStationary(moved, up);
    if (right) expect(up['modifierEvents'], [keyName, keyName]);
    if (mode == kKeyMapMode && name == 'Cmd') {
      await screenshot(up['window'] as int);
    }
    checkUp(label, up);
    await mouse(-pointerOffset);
    final cleared = await read('$label next move');
    expect(cleared['hid'], '');
    expect(cleared['hidKeys'], '');
  }

  Future<void> shortcut({required bool releaseCmdFirst}) async {
    final remaining = releaseCmdFirst ? 'Shift' : 'Cmd';
    final label = 'Cmd+Shift+G keeping $remaining';
    await key(cmd, true);
    await key(shift, true);
    await mouse(pointerOffset);
    await key(letter, true);
    final combo = await read('Cmd+Shift+G');
    await key(letter, false);
    await key(releaseCmdFirst ? cmd : shift, false);
    final partial = await read(label);
    await key(releaseCmdFirst ? shift : cmd, false);
    final up = await read('$label then releasing both');
    checkStationary(combo, up);
    expect(combo['g'], true);
    expect(combo['session'], 'Cmd+Shift');
    expect(combo['hid'], 'Cmd+Shift');
    expect(partial['g'], false);
    expect(up['g'], false);
    expect(partial['session'], remaining);
    expect(partial['sessionKeys'], remaining);
    if (partial['hid'] != remaining || partial['hidKeys'] != remaining) {
      stuck.add(label);
    }
    checkUp('$label then releasing both', up);
    await mouse(-pointerOffset);
  }

  Future<void> clicks() async {
    await key(shift, true);
    await mouse(-pointerOffset, type: 'down', modifier: 'shift');
    final modified = await read('Shift click');
    await mouse(-pointerOffset, type: 'up', modifier: 'shift');
    final firstUp = await read('First click released with Shift held');
    await key(shift, false);
    expect(firstUp['leftDown'], false);
    expect(firstUp['hid'], 'Shift');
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
      expect((await read('G released with lock mask $locks'))['g'], false);
      expect(state['g'], true);
      expect(state['caps'], locks == capsLockBit);
    }
  }

  Future<void> privacy(bool enabled) async {
    final id = gFFI.sessionId;
    await bind.sessionTogglePrivacyMode(
        sessionId: id, implKey: 'privacy_mode_impl_macos', on: enabled);
    await waitUntil(
        () =>
            bind.sessionGetToggleOptionSync(
                sessionId: id, arg: 'privacy-mode') ==
            enabled,
        'Privacy mode did not switch to $enabled');
    record('Privacy mode confirmed $enabled');
  }

  Future<void> independentShift() async {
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
  }

  Future<void> privacyKeys() async {
    try {
      await privacy(true);
      expect((await read('Privacy before G'))['g'], false);
      await key(letter, true);
      final down = await read('Privacy G down');
      await key(letter, false);
      expect(down['g'], true);
      expect((await read('Privacy G up'))['g'], false);
      await single('Privacy mode', modifiers.entries.first);
    } finally {
      await privacy(false);
    }
  }

  Future<void> sides({required bool right}) async {
    final keys = right ? rightModifiers : modifiers;
    for (final mode in [kKeyMapMode, kKeyTranslateMode]) {
      await setMode(mode);
      for (final modifier in keys.entries) {
        // The macOS 1.5.5 controller reserves right Option in Translate mode.
        if (mode == kKeyTranslateMode &&
            modifier.value == PhysicalKeyboardKey.altRight) {
          continue;
        }
        await single(mode, modifier);
      }
    }
    if (right) return;
    await setMode(kKeyMapMode);
    await shortcut(releaseCmdFirst: false);
    await shortcut(releaseCmdFirst: true);
  }

  Future<void> legacyText() async {
    await setMode(kKeyLegacyMode);
    await observeWindow();
    await key(letter, true);
    await key(letter, false);
    final after = await read('Legacy text g');
    // Legacy injects a Unicode string event for plain text.
    expect(after['deliveries'], ['g']);
    expect(after['g'], false);
  }

  Future<void> afterShift({required bool click}) async {
    await setMode(kKeyMapMode);
    await mouse(-pointerOffset);
    final start = await observeWindow();
    await key(shift, true);
    await mouse(pointerOffset);
    final moved = await read('Shift held before immediate input');
    final held = await observeWindow();
    await key(shift, false, pause: false);
    if (click) {
      await mouse(pointerOffset, type: 'down', pause: false);
      await mouse(pointerOffset, type: 'up');
    } else {
      await key(letter, true, pause: false);
      await key(letter, false);
    }
    final label = click ? 'Immediate plain click' : 'Immediate plain g';
    final after = await read(label);
    expect(moved['x'], greaterThan(start['x'] as int));
    expect(moved['hid'], 'Shift');
    checkStationary(moved, held);
    expect(held['hid'], 'Shift');
    expect(held['session'], 'Shift');
    checkStationary(held, after);
    expect(
        after['deliveries'], click ? ['left down', 'left up'] : ['g', 'G up']);
    expect(after['leftDown'], false);
    expect(after['g'], false);
    checkUp(label, after);
  }

  Future<void> rapidShortcuts() async {
    await setMode(kKeyMapMode);
    final start = await observeWindow();
    const pair = ['Cmd+Shift+G', 'Cmd+Shift+G up'];
    for (var i = 0; i < burstCount; i++) {
      await key(cmd, true, pause: false);
      await key(shift, true, pause: false);
      await mouse(i.isEven ? pointerOffset : -pointerOffset, pause: false);
      await key(letter, true, pause: false);
      await key(letter, false, pause: false);
      await key(shift, false, pause: false);
      await key(cmd, false, pause: false);
    }
    final after = await readUntil(
        'Rapid Cmd+Shift+G',
        (state) =>
            state['deliveries'].length >= pair.length * burstCount &&
            state['session'] == '');
    expect(after['downs'] - start['downs'], burstCount);
    expect(after['ups'] - start['ups'], burstCount);
    expect(after['moves'], greaterThan(start['moves'] as int));
    expect(after['deliveries'], [for (var i = 0; i < burstCount; i++) ...pair]);
    expect(after['g'], false);
    checkUp('Rapid Cmd+Shift+G', after);
  }

  Future<void> controls() async {
    await setMode(kKeyMapMode);
    await independentShift();
    await privacyKeys();
    await clicks();
    await caps();
    await key(cmd, true);
    await key(PhysicalKeyboardKey.tab, true);
    final switcher = await read('Cmd+Tab');
    await key(PhysicalKeyboardKey.tab, false);
    await key(cmd, false);
    expect(switcher['session'], 'Cmd');
    expect(switcher['tab'], true);
    final up = await read('Cmd+Tab released');
    expect(up['tab'], false);
    checkUp('Cmd+Tab', up);
  }

  Future<void> run() async {
    await Future<void>.delayed(targetStartup);
    await read('focus');
    await mouse(-pointerOffset);
    expect((await read('Positioned'))['overTarget'], true);
    await mouse(-pointerOffset, type: 'down');
    await mouse(-pointerOffset, type: 'up');
    expect((await read('Ready'))['leftDown'], false);
    if (suite == 'controls') {
      await controls();
    } else if (suite == 'delivery') {
      await afterShift(click: false);
      await afterShift(click: true);
      await legacyText();
    } else if (suite == 'rapid') {
      await rapidShortcuts();
    } else {
      expect(suite, isIn(['modifiers', 'right']));
      await sides(right: suite == 'right');
    }
    record('Stale HID state after release: $stuck');
    expect(stuck, isEmpty,
        reason: 'A key-up must not require a later mouse event');
  }
}

void main() {
  macRunnerTest(
    'macOS direct input including modifier release ($suite)',
    () => exerciseSession((observer) => observer.run()),
  );
}
