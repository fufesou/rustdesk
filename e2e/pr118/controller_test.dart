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

import 'gesture_boundaries.dart';
import 'scroll_target.dart';
import 'wayland_speed.dart';

String setting(String name) => Platform.environment['PR118_$name']!;

const smooth = 'supports_smooth_scroll';
const targetLoginTimeout = Duration(seconds: 15);
const portalLoginTimeout = Duration(seconds: 30);
const testTimeout = Duration(seconds: 55);
const closeTimeout = Duration(seconds: 5);
const clickTimeout = Duration(seconds: 2);
const inertiaSample = Duration(milliseconds: 200);
const legacyPortalBackends = {'kde-portal', 'cosmic-portal'};
const portalBackends = {'gnome-portal', ...legacyPortalBackends};
// Keep the pointer clear of the RustDesk windows in the Wayland guest.
const waylandTarget = Offset(0.1, 0.8);

class NativeController extends RustdeskImpl {
  final smoothMotion = <(int, int)>[];
  int highResolutionMotion = 0;

  NativeController(DynamicLibrary library)
      : super.raw(RustdeskPlatform(library));

  @override
  Future<void> sessionSendMouse(
      {required SessionID sessionId, required String msg, dynamic hint}) {
    final event = jsonDecode(msg) as Map<String, dynamic>;
    if (event['type'] == 'trackpad_smooth') {
      smoothMotion.add((int.parse(event['x']), int.parse(event['y'])));
    } else if (event['type'] == 'trackpad_high_resolution' &&
        (event['x'] != '0' || event['y'] != '0')) {
      highResolutionMotion++;
    }
    return super.sessionSendMouse(sessionId: sessionId, msg: msg, hint: hint);
  }
}

class RemoteSession {
  final FFI ffi;
  final String address;
  late final StreamSubscription<EventToUI> subscription;
  final loggedIn = Completer<void>();
  final direct = Completer<bool>();
  var receivedPeerInfo = false;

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
        receivedPeerInfo = true;
        try {
          await ffi.ffiModel.handlePeerInfo(message, address, false);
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
          loggedIn.completeError(
              StateError('Native controller login failed: ${message['text']}'));
        }
    }
  }

  Future<void> close() async {
    await bind.sessionClose(sessionId: ffi.sessionId).timeout(closeTimeout);
    // The bridge's receive port can outlive the native session-close request.
    unawaited(subscription.cancel());
  }

  Future<void> checkPeer() async {
    final backend = setting('BACKEND');
    final loginTimeout =
        portalBackends.contains(backend) || backend == 'installed-wayland'
            ? portalLoginTimeout
            : targetLoginTimeout;
    await loggedIn.future.timeout(loginTimeout, onTimeout: () {
      throw StateError(receivedPeerInfo
          ? 'The native peer_info event did not finish updating the controller'
          : 'Missing the native peer_info login event');
    });
    expect(direct.isCompleted, isTrue,
        reason: 'Missing the native connection_ready event');
    expect(await direct.future, isTrue);
    final peer = ffi.ffiModel.pi;
    final mode = setting('MODE');
    expect(peer.platform, 'Linux');
    expect(peer.isWayland,
        portalBackends.contains(backend) || backend == 'installed-wayland');
    if (mode == 'high-resolution') {
      final timer = Stopwatch()..start();
      while (peer.platformAdditions[highResolution] != true &&
          timer.elapsed < capabilityWait) {
        await Future<void>.delayed(capabilityPoll);
      }
    }
    if (legacyPortalBackends.contains(backend)) {
      expect(peer.platformAdditions[highResolution], false);
      expect(peer.platformAdditions[smooth], false);
    } else {
      expect(peer.platformAdditions[highResolution] ?? false,
          mode == 'high-resolution');
      expect(peer.platformAdditions[smooth] ?? false, mode == 'smooth');
    }
    print('Peer ${peer.version}: $mode, direct $backend');
  }
}

Future<void> moveToWaylandTarget() async {
  final display = gFFI.ffiModel.pi.displays.single;
  await bind.sessionSendMouse(
      sessionId: gFFI.sessionId,
      msg: jsonEncode({
        'type': 'move',
        'x': '${(display.x + display.width * waylandTarget.dx).round()}',
        'y': '${(display.y + display.height * waylandTarget.dy).round()}',
      }));
  await Future<void>.delayed(settle);
}

Future<void> checkPortalGesture(
    ScrollTarget target, NativeController native, bool interrupted) async {
  await target.checkPortal(
    Directory(setting('PORTAL_DIR')),
    cutTransport: interrupted
        ? () => Process.killPid(int.parse(setting('PORTAL_PROXY_PID')))
        : null,
  );
  expect(native.smoothMotion, hasLength(interrupted ? 1 : 2));
  expect(native.smoothMotion.first, isNot((0, 0)));
  if (interrupted) {
    print('Controller sent one nonzero scroll before transport loss');
  } else {
    expect(native.smoothMotion.last, (0, 0));
  }
}

Future<void> checkPortalSteps(ScrollTarget target, String backend) async {
  final events = File('${setting('PORTAL_DIR')}/portal-axis.jsonl');
  for (final (axis, delta) in [
    (0, const Offset(0, detentGesturePoints)),
    (1, const Offset(detentGesturePoints, 0)),
  ]) {
    for (final direction in [-1, 1]) {
      final before = events.readAsLinesSync().length;
      await target.gesture(delta * direction.toDouble());
      final steps = events.readAsLinesSync().skip(before).map(jsonDecode);
      final label = '$backend axis $axis for gesture direction $direction';
      expect(steps, isNotEmpty, reason: label);
      expect(steps.every((event) {
        final count = event['steps'];
        return event['axis'] == axis &&
            count is int &&
            count.sign == -direction;
      }), isTrue, reason: label);
      print('$label: ${steps.length} discrete updates');
    }
  }
}

Future<void> checkPortalWheel(ScrollTarget target) async {
  final events = File('${setting('PORTAL_DIR')}/portal-axis.jsonl');
  for (final (axis, unit) in [
    (0, const Offset(0, 1)),
    (1, const Offset(1, 0))
  ]) {
    for (final direction in [-1, 1]) {
      final before = events.readAsLinesSync().length;
      final pixels = await target.motion(1 - axis, () {
        target.listener.onPointerSignal!(
            PointerScrollEvent(scrollDelta: unit * direction.toDouble()));
      });
      final steps = events.readAsLinesSync().skip(before).map(jsonDecode);
      final label = 'Ordinary wheel portal axis $axis, direction $direction';
      expect(
          steps,
          [
            {'axis': axis, 'steps': direction}
          ],
          reason: label);
      print('$label: one discrete step, GTK moved $pixels px');
    }
  }
}

Future<void> checkNativeInertia(
    ScrollTarget target, NativeController native) async {
  final before = target.position()[1];
  final input = target.listener;
  final time = target.time;
  final firstEvent = native.smoothMotion.length;
  input.onPointerPanZoomStart!(
      PointerPanZoomStartEvent(timeStamp: time.elapsed));
  for (var update = 1; update <= detentGestureUpdates; update++) {
    await Future<void>.delayed(tick);
    input.onPointerPanZoomUpdate!(PointerPanZoomUpdateEvent(
      timeStamp: time.elapsed,
      pan: flickDrag * update.toDouble(),
      panDelta: flickDrag,
    ));
  }
  await Future<void>.delayed(tick);
  input.onPointerPanZoomEnd!(PointerPanZoomEndEvent(timeStamp: time.elapsed));
  await Future<void>.delayed(inertiaSample);
  final early = target.position()[1];
  await Future<void>.delayed(inertiaSample);
  final late = target.position()[1];
  expect((early - before) * (late - early), greaterThan(0),
      reason: 'GTK kept moving in the gesture direction after release');
  final events = native.smoothMotion.skip(firstEvent).toList();
  expect(events, hasLength(detentGestureUpdates + 1));
  expect(events.take(detentGestureUpdates), everyElement(isNot((0, 0))));
  expect(events.last, (0, 0));
  print('Native GTK inertia: scroll position $early → $late after release');
}

Future<void> checkFlickClick(
    ScrollTarget target, NativeController native) async {
  final input = target.listener;
  final time = target.time;
  final clicks = File('${target.samples.path}.clicks');
  final beforeClicks = clicks.readAsLinesSync().length;
  final canvas = gFFI.canvasModel;
  final clickPosition = Offset(
          CanvasModel.leftToEdge + canvas.x, CanvasModel.topToEdge + canvas.y) +
      gFFI.ffiModel.rect!.size.center(Offset.zero) * canvas.scale;

  input.onPointerPanZoomStart!(
      PointerPanZoomStartEvent(timeStamp: time.elapsed));
  await Future<void>.delayed(tick);
  final updateTime = time.elapsed;
  input.onPointerPanZoomUpdate!(PointerPanZoomUpdateEvent(
      timeStamp: updateTime, pan: flickDrag, panDelta: flickDrag));
  final duringDrag = native.highResolutionMotion;
  await Future<void>.delayed(tick);
  input.onPointerPanZoomEnd!(
      PointerPanZoomEndEvent(timeStamp: updateTime + tick));
  final wait = Stopwatch()..start();
  while (native.highResolutionMotion == duringDrag && wait.elapsed < settle) {
    await Future<void>.delayed(tick);
  }
  final beforeClick = native.highResolutionMotion;
  expect(beforeClick, greaterThan(duringDrag), reason: 'Inertia started');
  input.onPointerDown!(PointerDownEvent(
      kind: PointerDeviceKind.mouse,
      buttons: kPrimaryMouseButton,
      position: clickPosition));
  input.onPointerUp!(
      PointerUpEvent(kind: PointerDeviceKind.mouse, position: clickPosition));
  wait.reset();
  while (clicks.readAsLinesSync().length == beforeClicks &&
      wait.elapsed < clickTimeout) {
    await Future<void>.delayed(capabilityPoll);
  }
  await Future<void>.delayed(settle);
  expect(clicks.readAsLinesSync(), hasLength(beforeClicks + 1),
      reason: 'GTK received one primary click during the fling');
  expect(native.highResolutionMotion, beforeClick,
      reason: 'The controller sent no further motion after the click');
  print('GTK received one click and the controller stopped sending inertia');
}

Future<void> checkTarget(ScrollTarget target, String backend) async {
  if (backend == 'installed-wayland') {
    await target.checkInstalledWayland(
        Directory(setting('GUEST_DIR')), setting('CHECKS') == 'kernel');
    return;
  }
  if (portalBackends.contains(backend) &&
      (setting('MODE') == 'legacy' || setting('CHECKS') == 'compatibility')) {
    await checkPortalSteps(target, backend);
    if (legacyPortalBackends.contains(backend)) return;
    if (setting('CHECKS') == 'portal') {
      await target.checkDiscreteFlick(Directory(setting('PORTAL_DIR')));
    }
    await checkPortalWheel(target);
    return;
  }
  await target.checkDirections();
}

void main() {
  testWidgets('RustDesk direct scroll to the native desktop target',
      (tester) async {
    isTest = true;
    final library = DynamicLibrary.open(setting('LIBRARY'));
    final backend = setting('BACKEND');
    final smoothPortal = backend == 'gnome-portal' &&
        setting('MODE') == 'smooth' &&
        setting('CHECKS') == 'portal';
    final regressions = setting('CHECKS') == 'regressions';
    final kernel = setting('CHECKS') == 'kernel';
    final native = smoothPortal || regressions || kernel
        ? NativeController(library)
        : null;
    platformFFI.setBindingForTesting(native ?? RustdeskImpl(library));
    await initGlobalFFI();
    await tester.pumpWidget(RawPointerMouseRegion(
        inputModel: gFFI.inputModel, child: const SizedBox.expand()));
    final listener = tester.widget<Listener>(find
        .descendant(
            of: find.byType(RawPointerMouseRegion),
            matching: find.byType(Listener))
        .first);
    await tester.runAsync(() async {
      final interrupted = Platform.environment['PR118_PHASE'] == 'interrupted';
      final session = RemoteSession(gFFI, setting('ADDRESS'));
      await bind.mainInit(appDir: setting('HOME'), customClientConfig: '');
      session.start(File(setting('PASSWORD_FILE')).readAsStringSync().trim());
      try {
        await session.checkPeer();
        if (backend == 'installed-wayland') {
          expect(File('${setting('GUEST_DIR')}/portal-approved').existsSync(),
              isTrue,
              reason: 'The guest accepted fresh screen sharing consent');
        }
        final target = ScrollTarget(listener, File(setting('TARGET')));
        if (gFFI.ffiModel.pi.isWayland) await moveToWaylandTarget();
        if (smoothPortal) {
          await checkPortalGesture(target, native!, interrupted);
          if (interrupted) return;
          await checkPortalWheel(target);
        }
        if (regressions) {
          await target.checkRelease(Directory(setting('GUEST_DIR')));
          await checkFlickClick(target, native!);
        }
        await checkTarget(target, backend);
        if (smoothPortal) await checkNativeInertia(target, native!);
        if (smoothPortal || kernel) {
          final logs =
              Directory(setting(smoothPortal ? 'PORTAL_DIR' : 'GUEST_DIR'));
          await checkWaylandSpeed(target, gFFI, logs, portal: smoothPortal);
          if (smoothPortal) await checkPortalPinch(target, logs);
          if (kernel) {
            await checkWheelOrder(
                target, logs, () => native!.highResolutionMotion);
          }
        }
        if (regressions) {
          await target.checkControls(gFFI);
          await target.checkCapabilityWithdrawal(
              gFFI, Directory(setting('GUEST_DIR')));
        }
      } finally {
        if (!interrupted) gFFI.inputModel.waitLastFlingDone();
        await session.close();
      }
    });
    expect(tester.takeException(), isNull);
  }, timeout: const Timeout(testTimeout));
}
