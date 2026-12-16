import 'dart:convert';
import 'dart:ffi';
import 'dart:io';

import 'package:flutter_hbb/common.dart' show gFFI, initGlobalFFI, isTest;
import 'package:flutter_hbb/consts.dart' show kSmoothScrollUnitsPerPoint;
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/model.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

import 'pr118_controller_test.dart' show RemoteSession, setting, testTimeout;
import 'scroll_target.dart' show capabilityWait, settle, tick;

const _finish = {'x': 0, 'y': 0, 'finish': true};
const _marker = {'axis': 0, 'steps': 1};

Future<void> _waitForConnections(int port, int count) async {
  final timer = Stopwatch()..start();
  while (timer.elapsed < capabilityWait) {
    final result = await Process.run(
        'ss', ['-Htn', 'state', 'established', 'sport', '=', ':$port']);
    expect(result.exitCode, 0, reason: 'Checking direct host connections');
    if (const LineSplitter().convert(result.stdout as String).length == count) {
      return;
    }
    await Future<void>.delayed(tick);
  }
  fail('Expected $count established connections to the direct host');
}

Future<void> _send(RemoteSession viewer, double points,
    {bool marker = false}) async {
  final units = (points * kSmoothScrollUnitsPerPoint).round();
  await bind.sessionSendMouse(
      sessionId: viewer.ffi.sessionId,
      msg: jsonEncode({
        'type': marker ? 'wheel' : 'trackpad_smooth',
        'x': '0',
        'y': marker ? '-1' : '$units',
      }));
}

class _Portal {
  final File log;
  final int start;
  final expected = <Map<String, Object>>[];

  _Portal(this.log) : start = log.readAsLinesSync().length;

  List<dynamic> _events() =>
      log.readAsLinesSync().skip(start).map(jsonDecode).toList();

  Future<void> observe(List<Map<String, Object>> next) async {
    expected.addAll(next);
    final timer = Stopwatch()..start();
    while (
        _events().length < expected.length && timer.elapsed < capabilityWait) {
      await Future<void>.delayed(tick);
    }
    expect(_events(), expected);
  }
}

Future<void> _handoff(
    _Portal portal, RemoteSession previous, RemoteSession current) async {
  const first = 0.75;
  const second = -1.5;
  await _send(previous, first);
  await portal.observe([
    {'x': 0, 'y': -first, 'finish': false}
  ]);
  await _send(current, second);
  await portal.observe([
    _finish,
    {'x': 0, 'y': -second, 'finish': false}
  ]);
  // The ordinary wheel event on A's stream proves its late finish reached
  // the host before A closed, without claiming the enhanced sequence.
  await _send(previous, 0);
  await _send(previous, 0, marker: true);
  await portal.observe([_marker]);
  print(
      'Two direct viewers: A motion, finish, B motion. Late A finish ignored.');
}

Future<void> _checkViewers() async {
  final address = setting('ADDRESS');
  final endpoint = Uri.parse('tcp://$address');
  final password = File(setting('PASSWORD_FILE')).readAsStringSync().trim();
  // The native client keys sessions by address. The default port and the
  // explicit port reach the same host using two independent connections.
  final current = RemoteSession(gFFI, address)..start(password);
  try {
    await current.checkPeer();
    final portal = _Portal(File('${setting('PORTAL_DIR')}/portal-axis.jsonl'));
    final previous = RemoteSession(FFI(null), endpoint.host)..start(password);
    try {
      await previous.checkPeer();
      await _waitForConnections(endpoint.port, 2);
      await _handoff(portal, previous, current);
    } finally {
      await previous.close();
    }
    await _waitForConnections(endpoint.port, 1);
    await Future<void>.delayed(settle);
    const continued = -0.5;
    await _send(current, continued);
    await portal.observe([
      {'x': 0, 'y': -continued, 'finish': false}
    ]);
    await _send(current, 0);
    await portal.observe([_finish]);
    await Future<void>.delayed(settle);
    await portal.observe([]);
    print('A disconnected. B continued scrolling and finished exactly once.');
  } finally {
    await current.close();
  }
}

void main() {
  testWidgets('GNOME portal preserves the new viewer on handoff and disconnect',
      (tester) async {
    isTest = true;
    final library = DynamicLibrary.open(setting('LIBRARY'));
    platformFFI.setBindingForTesting(RustdeskImpl(library));
    await initGlobalFFI();
    await tester.runAsync(() async {
      await bind.mainInit(appDir: setting('HOME'), customClientConfig: '');
      await _checkViewers();
    });
    expect(tester.takeException(), isNull);
  }, timeout: const Timeout(testTimeout));
}
