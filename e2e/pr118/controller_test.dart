import 'dart:async';
import 'dart:convert';
import 'dart:ffi';
import 'dart:io';

import 'package:flutter/gestures.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/common/widgets/remote_input.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/model.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

String setting(String name) => Platform.environment['PR118_$name']!;

const highResolution = 'supports_high_resolution_scroll';
const smooth = 'supports_smooth_scroll';
const targetLoginTimeout = Duration(seconds: 15);
const testTimeout = Duration(seconds: 55);
const closeTimeout = Duration(seconds: 5);
const tick = Duration(milliseconds: 16);
const held = Duration(milliseconds: 1000);
const settle = Duration(milliseconds: 250);
const detentGesturePoints = 16.0;
const detentGestureUpdates = 4;

class RemoteSession {
  final FFI ffi;
  final String address;
  late final StreamSubscription<EventToUI> subscription;
  final loggedIn = Completer<void>();
  final direct = Completer<bool>();

  RemoteSession(this.ffi, this.address);

  void start(String password) {
    final id = ffi.sessionId;
    ffi.id = address;
    final error = bind.sessionAddSync(
      sessionId: id,
      id: address,
      isFileTransfer: false,
      isViewCamera: false,
      isPortForward: false,
      isRdp: false,
      isTerminal: false,
      switchUuid: '',
      forceRelay: false,
      password: password,
      isSharedPassword: false,
      connToken: null,
      loginMethod: '',
    );
    expect(error, isEmpty, reason: 'Native controller rejected the session');
    subscription = bind.sessionStart(sessionId: id, id: address).listen(
          onEvent,
          onError: loggedIn.completeError,
        );
  }

  Future<void> onEvent(EventToUI event) async {
    if (event is EventToUI_Rgba) {
      bind.sessionNextRgba(sessionId: ffi.sessionId, display: event.field0);
    }
    if (event is! EventToUI_Event || event.field0 == 'close') return;
    final message = jsonDecode(event.field0) as Map<String, dynamic>;
    switch (message['name']) {
      case 'connection_ready':
        if (!direct.isCompleted) direct.complete(message['direct'] == 'true');
      case 'peer_info':
        if (loggedIn.isCompleted) return;
        try {
          final additions = message['platform_additions'] as String? ?? '';
          ffi.ffiModel.pi
            ..version = message['version'] as String
            ..platform = message['platform'] as String
            ..platformAdditions = additions.isEmpty
                ? {}
                : jsonDecode(additions) as Map<String, dynamic>;
          loggedIn.complete();
        } catch (error, stack) {
          loggedIn.completeError(error, stack);
        }
      case 'sync_platform_additions':
      case 'sync_peer_info':
      case 'permission':
        await ffi.ffiModel.startEventListener(ffi.sessionId, address)(message);
      case 'msgbox':
        if (message['type'] == 'error' && !loggedIn.isCompleted) {
          loggedIn.completeError(StateError('Native controller login failed'));
        }
    }
  }

  Future<void> close() async {
    await bind.sessionClose(sessionId: ffi.sessionId).timeout(closeTimeout);
    // The bridge's receive port can outlive the native session-close request.
    unawaited(subscription.cancel());
  }
}

class ScrollTarget {
  final File samples = File(setting('TARGET'));
  final Listener listener;
  final Stopwatch time = Stopwatch()..start();

  ScrollTarget(this.listener);

  List<double> position() =>
      samples.readAsStringSync().trim().split(',').map(double.parse).toList();

  Future<double> motion(int axis, void Function() send) async {
    final before = position()[axis];
    send();
    await Future<void>.delayed(settle);
    return position()[axis] - before;
  }

  Future<void> gesture(Offset delta) async {
    listener.onPointerPanZoomStart!(
        PointerPanZoomStartEvent(timeStamp: time.elapsed));
    for (var sample = 1; sample <= detentGestureUpdates; sample++) {
      await Future<void>.delayed(tick);
      listener.onPointerPanZoomUpdate!(PointerPanZoomUpdateEvent(
        timeStamp: time.elapsed,
        pan: delta * sample.toDouble(),
        panDelta: delta,
      ));
    }
    // Give the target time to apply the drag before interrupting legacy inertia.
    await Future<void>.delayed(settle);
    listener
        .onPointerPanZoomEnd!(PointerPanZoomEndEvent(timeStamp: time.elapsed));
    listener.onPointerPanZoomStart!(
        PointerPanZoomStartEvent(timeStamp: time.elapsed));
  }

  Future<double> gestureMotion(int axis, Offset delta) async {
    final before = position()[axis];
    await gesture(delta);
    return position()[axis] - before;
  }

  Future<void> checkDirections() async {
    for (final (axis, step) in [(0, Offset(1, 0)), (1, Offset(0, 1))]) {
      final down = await motion(axis, () {
        listener.onPointerSignal!(PointerScrollEvent(scrollDelta: step));
      });
      final up = await motion(axis, () {
        listener.onPointerSignal!(PointerScrollEvent(scrollDelta: -step));
      });
      expect(down, greaterThan(0), reason: 'ordinary wheel axis $axis');
      expect(up, lessThan(0), reason: 'reverse wheel axis $axis');
      final delta = step * detentGesturePoints;
      final positive = await gestureMotion(axis, delta);
      final negative = await gestureMotion(axis, -delta);
      expect(positive * negative, lessThan(0), reason: 'trackpad axis $axis');
      print('Axis $axis: wheel $down/$up, trackpad $positive/$negative');
    }
  }
}

void main() {
  testWidgets('RustDesk direct scroll to the native desktop target',
      (tester) async {
    isTest = true;
    final library = DynamicLibrary.open(setting('LIBRARY'));
    platformFFI.setBindingForTesting(RustdeskImpl(library));
    await initGlobalFFI();
    await tester.pumpWidget(RawPointerMouseRegion(
        inputModel: gFFI.inputModel, child: const SizedBox.expand()));
    final listener = tester.widget<Listener>(find
        .descendant(
            of: find.byType(RawPointerMouseRegion),
            matching: find.byType(Listener))
        .first);
    await tester.runAsync(() async {
      final session = RemoteSession(gFFI, setting('ADDRESS'));
      await bind.mainInit(appDir: setting('HOME'), customClientConfig: '');
      session.start(File(setting('PASSWORD_FILE')).readAsStringSync().trim());
      try {
        await session.loggedIn.future.timeout(targetLoginTimeout,
            onTimeout: () {
          throw StateError('Missing the native peer_info login event');
        });
        expect(session.direct.isCompleted, isTrue,
            reason: 'Missing the native connection_ready event');
        expect(await session.direct.future, isTrue);
        final peer = gFFI.ffiModel.pi;
        expect(peer.platform, 'Linux');
        expect(peer.isWayland, isFalse);
        expect(peer.platformAdditions[highResolution] ?? false,
            setting('MODE') == 'high-resolution');
        expect(peer.platformAdditions[smooth] ?? false, isFalse);
        print('Peer ${peer.version}: ${setting('MODE')}, direct X11');
        await ScrollTarget(listener).checkDirections();
      } finally {
        gFFI.inputModel.waitLastFlingDone();
        await session.close();
      }
    });
    expect(tester.takeException(), isNull);
  }, timeout: const Timeout(testTimeout));
}
