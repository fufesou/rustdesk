import 'dart:async';
import 'dart:convert';
import 'dart:ffi';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

const address = '127.0.0.1:21118';
const loginTimeout = Duration(seconds: 42);
const traceTimeout = Duration(seconds: 14);
const pollInterval = Duration(milliseconds: 10);
const suiteTimeout = Timeout(Duration(seconds: 150));
final suite = Platform.environment['RUSTDESK_E2E_16869'];

const settle = Duration(milliseconds: 300);
const processTimeout = Duration(seconds: 10);
const hidUsageMask = 0xffff;
const pointerOffset = 100;
const capsLockBit = 1 << 1;
const cmd = PhysicalKeyboardKey.metaLeft;
const shift = PhysicalKeyboardKey.shiftLeft;
const letter = PhysicalKeyboardKey.keyG;
const modifiers = {
  'Cmd': cmd,
  'Shift': shift,
  'Ctrl': PhysicalKeyboardKey.controlLeft,
  'Option': PhysicalKeyboardKey.altLeft,
};
const rightModifiers = {
  'Cmd': PhysicalKeyboardKey.metaRight,
  'Shift': PhysicalKeyboardKey.shiftRight,
  'Ctrl': PhysicalKeyboardKey.controlRight,
  'Option': PhysicalKeyboardKey.altRight,
};
final results = File(Platform.environment['RESULTS']!);

void record(String message) {
  results.writeAsStringSync('$message\n', mode: FileMode.append, flush: true);
}

Future<void> key(PhysicalKeyboardKey code, bool down,
    {int locks = 0, bool pause = true}) async {
  await bind.sessionHandleFlutterKeyEvent(
    sessionId: gFFI.sessionId,
    character: '',
    usbHid: code.usbHidUsage & hidUsageMask,
    lockModes: locks,
    downOrUp: down,
  );
  if (pause) await Future<void>.delayed(settle);
}

Future<void> mouse(int offset,
    {String type = '', String? modifier, bool pause = true}) async {
  final display = gFFI.ffiModel.pi.displays.first;
  await bind.sessionSendMouse(
    sessionId: gFFI.sessionId,
    msg: jsonEncode({
      'type': type,
      'x': (display.x + display.width / 2 + offset).round().toString(),
      'y': (display.y + display.height / 2).round().toString(),
      if (type.isNotEmpty) 'buttons': 'left',
      if (modifier != null) modifier: 'true',
    }),
  );
  if (pause) await Future<void>.delayed(settle);
}

Future<void> setMode(String mode) async {
  final id = gFFI.sessionId;
  await bind.sessionSetKeyboardMode(sessionId: id, value: mode);
  expect(await bind.sessionGetKeyboardMode(sessionId: id), mode);
}

Future<void> privacy(bool enabled) async {
  final id = gFFI.sessionId;
  await bind.sessionTogglePrivacyMode(
      sessionId: id, implKey: 'privacy_mode_impl_macos', on: enabled);
  await waitUntil(
      () =>
          bind.sessionGetToggleOptionSync(sessionId: id, arg: 'privacy-mode') ==
          enabled,
      'Privacy mode did not switch to $enabled');
  record('Privacy mode confirmed $enabled');
}

class Observer {
  final Process target;
  final StreamIterator<String> lines;
  final stuck = <String>[];

  Observer(this.target)
      : lines = StreamIterator(
          target.stdout.transform(utf8.decoder).transform(const LineSplitter()),
        );

  Future<Map<String, dynamic>> read(String label) async {
    target.stdin.writeln(label);
    if (!await lines.moveNext().timeout(processTimeout)) {
      throw StateError('AppKit target closed at $label');
    }
    record('$label ${lines.current}');
    return jsonDecode(lines.current) as Map<String, dynamic>;
  }

  Future<Map<String, dynamic>> readUntil(
      String label, bool Function(Map<String, dynamic>) ready) async {
    final elapsed = Stopwatch()..start();
    while (true) {
      final state = await read(label);
      if (ready(state)) return state;
      if (elapsed.elapsed > traceTimeout) throw TimeoutException(label);
      await Future<void>.delayed(settle);
    }
  }

  Future<Map<String, dynamic>> heldModifier(String label, String name,
          {bool right = false}) =>
      readUntil(
          label,
          (state) =>
              state['session'] == name &&
              state['sessionKeys'] != '' &&
              (!right || state['modifierEvents'].isNotEmpty));

  Future<Map<String, dynamic>> observeWindow(
      {bool includeModifiers = false}) async {
    await readUntil('focus', (state) => state['focused'] == true);
    final start = await read(includeModifiers ? 'observe-keys' : 'observe');
    expect(start['focused'], true);
    expect(start['overTarget'], true);
    return start;
  }

  void checkStationary(
      Map<String, dynamic> before, Map<String, dynamic> after) {
    for (final field in ['moves', 'x', 'y']) {
      expect(after[field], before[field], reason: field);
    }
  }

  Future<void> screenshot(int window) async {
    final path = '${results.parent.path}/release.png';
    await Future<void>.delayed(settle);
    final capture = await Process.run('/usr/sbin/screencapture', [
      '-x',
      '-o',
      '-l$window',
      path,
    ]);
    expect(capture.exitCode, 0, reason: capture.stderr.toString());
    expect(File(path).lengthSync(), greaterThan(0));
  }

  void checkUp(String label, Map<String, dynamic> state) {
    expect(state['session'], '', reason: label);
    expect(state['sessionKeys'], '', reason: label);
    if (state['hid'] != '' || state['hidKeys'] != '') stuck.add(label);
  }
}

class DirectSession {
  final ready = Completer<void>();
  final sessionId = gFFI.sessionId;
  late final StreamSubscription<EventToUI> subscription;
  bool direct = false;
  bool received = false;

  Future<void> connect() async {
    gFFI.id = address;
    final error = bind.sessionAddSync(
        sessionId: sessionId,
        id: address,
        isFileTransfer: false,
        isViewCamera: false,
        isPortForward: false,
        isRdp: false,
        isTerminal: false,
        switchUuid: '',
        forceRelay: false,
        password: File("${Platform.environment['TRACE_DIR']!}/password")
            .readAsStringSync()
            .trim(),
        isSharedPassword: false,
        connToken: null,
        loginMethod: '');
    expect(error, isEmpty);
    subscription = bind
        .sessionStart(sessionId: sessionId, id: address)
        .listen(receive, onError: ready.completeError);
    await ready.future.timeout(loginTimeout);
    expect(direct, isTrue);
    expect(gFFI.ffiModel.pi.version, Platform.environment['HOST_VERSION']);
    expect(gFFI.ffiModel.pi.platform, 'Mac OS');
  }

  Future<void> receive(EventToUI event) async {
    if (event is EventToUI_Rgba) {
      bind.sessionNextRgba(sessionId: sessionId, display: event.field0);
    }
    if (event is! EventToUI_Event || event.field0 == 'close') return;
    final msg = jsonDecode(event.field0) as Map<String, dynamic>;
    if (msg['name'] == 'connection_ready') direct = msg['direct'] == 'true';
    if (msg['name'] == 'peer_info' && !received) {
      received = true;
      try {
        await gFFI.ffiModel.handlePeerInfo(msg, address, false);
        await gFFI.ffiModel.updateCurDisplay(sessionId);
        ready.complete();
      } catch (error, stack) {
        ready.completeError(error, stack);
      }
    }
    if (msg['name'] == 'msgbox' &&
        msg['type'] == 'error' &&
        !ready.isCompleted) {
      ready.completeError(StateError('Login refused'));
    }
  }

  Future<void> close() async {
    await bind.sessionClose(sessionId: sessionId);
    // The 1.5.5 bridge can wait for another receive-port event after sessionClose.
    unawaited(subscription.cancel());
  }
}

Future<void> waitUntil(bool Function() condition, String what) async {
  final elapsed = Stopwatch()..start();
  while (!condition()) {
    if (elapsed.elapsed > traceTimeout) throw TimeoutException(what);
    await Future<void>.delayed(pollInterval);
  }
}

Future<void> exerciseSession(Future<void> Function(Observer) run) async {
  final session = DirectSession();
  await session.connect();
  try {
    record('Authenticated direct session ready');
    final label = Platform.environment['CASE']!;
    final target =
        await Process.start(Platform.environment['TARGET']!, [label]);
    target.stderr.listen(stderr.add);
    try {
      await run(Observer(target));
    } finally {
      await target.stdin.close();
      expect(await target.exitCode.timeout(processTimeout), 0);
    }
  } finally {
    await session.close();
  }
}

void macRunnerTest(String description, Future<void> Function() exercise) {
  macRunnerWidgetTest(description, (_) => exercise());
}

void macRunnerWidgetTest(
    String description, Future<void> Function(WidgetTester) exercise) {
  testWidgets(
    description,
    (tester) async {
      isTest = true;
      final library = DynamicLibrary.open(Platform.environment['LIBRARY']!);
      platformFFI
          .setBindingForTesting(RustdeskImpl.raw(RustdeskPlatform(library)));
      await initGlobalFFI();
      final success = await tester.runAsync(() async {
        await bind.mainInit(
            appDir: Platform.environment['RUNNER_TEMP']!,
            customClientConfig: '');
        await exercise(tester);
        record('Completed $suite');
        return true;
      });
      expect(success, isTrue);
    },
    skip: suite == null,
    timeout: suiteTimeout,
  );
}
