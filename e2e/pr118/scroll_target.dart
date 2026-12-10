import 'dart:io';

import 'package:flutter/gestures.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/models/model.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

const highResolution = 'supports_high_resolution_scroll';
const tick = Duration(milliseconds: 16);
const held = Duration(milliseconds: 1000);
const settle = Duration(milliseconds: 250);
const detentGesturePoints = 16.0;
const detentGestureUpdates = 4;
const fineDrag = Offset(0, 3);
const wheelDown = PointerScrollEvent(scrollDelta: Offset(0, 1));
const slowTrackpad = 50;
const fastTrackpad = 150;
const viewportOffset = 40.0;
const capabilityWait = Duration(seconds: 10);
const capabilityPoll = Duration(milliseconds: 100);

class ScrollTarget {
  final File samples;
  final Listener listener;
  final Stopwatch time = Stopwatch()..start();

  ScrollTarget(this.listener, this.samples);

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
      final values =
          [down, up, positive, negative].map((v) => v.toStringAsFixed(2));
      print('Axis $axis wheel and trackpad: ${values.join(", ")}');
    }
  }

  Future<(double, double)> release(Duration gap) async {
    final initial = position()[1];
    listener.onPointerPanZoomStart!(
        PointerPanZoomStartEvent(timeStamp: time.elapsed));
    await Future<void>.delayed(tick);
    final updateTime = time.elapsed;
    listener.onPointerPanZoomUpdate!(PointerPanZoomUpdateEvent(
      timeStamp: updateTime,
      pan: fineDrag,
      panDelta: fineDrag,
    ));
    await Future<void>.delayed(gap);
    final beforeRelease = position()[1];
    listener.onPointerPanZoomEnd!(
        PointerPanZoomEndEvent(timeStamp: updateTime + gap));
    await Future<void>.delayed(settle);
    final afterRelease = position()[1];
    listener.onPointerPanZoomStart!(
        PointerPanZoomStartEvent(timeStamp: time.elapsed));
    return (beforeRelease - initial, afterRelease - beforeRelease);
  }

  Future<void> checkRelease() async {
    final (duringHold, afterHold) = await release(held);
    expect(duringHold, isNot(0),
        reason: 'fractional scroll reached the target');
    expect(afterHold, 0, reason: 'held release kept the target stationary');
    final (duringFlick, afterFlick) = await release(tick);
    expect(afterFlick * duringHold, greaterThan(0), reason: 'same direction');
    expect((duringFlick + afterFlick).abs(), greaterThan(duringHold.abs()),
        reason: 'quick release moved farther than the single drag');
    print(
        'Three-point drag: motion during hold, zero after hold, inertia after flick');
  }

  Future<void> checkControls(FFI ffi) async {
    final sessionId = ffi.sessionId;
    final normal = await motion(1, () => listener.onPointerSignal!(wheelDown));
    await bind.sessionSetReverseMouseWheel(sessionId: sessionId, value: 'Y');
    final reverse = await motion(1, () => listener.onPointerSignal!(wheelDown));
    expect(normal * reverse, lessThan(0));
    await bind.sessionSetReverseMouseWheel(sessionId: sessionId, value: '');

    const drag = Offset(0, detentGesturePoints);
    await bind.sessionSetTrackpadSpeed(
        sessionId: sessionId, value: slowTrackpad);
    await ffi.inputModel.updateTrackpadSpeed();
    final slow = await gestureMotion(1, drag);
    await bind.sessionSetTrackpadSpeed(
        sessionId: sessionId, value: fastTrackpad);
    await ffi.inputModel.updateTrackpadSpeed();
    final fast = await gestureMotion(1, drag);
    expect(slow, isNot(0));
    expect(fast.abs(), greaterThan(slow.abs()));

    await bind.sessionToggleOption(
        sessionId: sessionId, value: kOptionToggleViewOnly);
    final viewOnly = bind.sessionGetToggleOptionSync(
        sessionId: sessionId, arg: kOptionToggleViewOnly);
    expect(viewOnly, isTrue);
    ffi.ffiModel.setViewOnly(ffi.id, viewOnly);
    expect(await gestureMotion(1, drag), 0);
    expect(await motion(1, () => listener.onPointerSignal!(wheelDown)), 0);
    await bind.sessionToggleOption(
        sessionId: sessionId, value: kOptionToggleViewOnly);
    ffi.ffiModel.setViewOnly(ffi.id, false);
    print('Reverse wheel, two trackpad speeds, and view-only passed');
  }

  Future<void> checkCapabilityWithdrawal(FFI ffi, Directory guest) async {
    final canvas = ffi.canvasModel;
    final peer = ffi.ffiModel.pi;
    final layout = peer.displays.map((d) => (d.x, d.y, d.width, d.height));
    final displays = layout.toList();
    expect(displays, isNotEmpty);
    final (x, y) = (canvas.x + viewportOffset, canvas.y + viewportOffset);
    canvas.update(x, y, canvas.scale);
    File('${guest.path}/disable-wheel').writeAsStringSync('disable\n');
    final limit = time.elapsed + capabilityWait;
    while (peer.platformAdditions[highResolution] == true &&
        time.elapsed < limit) {
      await Future<void>.delayed(capabilityPoll);
    }
    expect(File('${guest.path}/wheel-disabled').existsSync(), isTrue);
    expect(peer.platformAdditions[highResolution], isFalse);
    expect(layout.toList(), displays, reason: 'same display geometry');
    expect((canvas.x, canvas.y), (x, y), reason: 'viewport stays panned');
    expect(
        await gestureMotion(1, const Offset(0, detentGesturePoints)), isNot(0));
    print(
        'XInput wheel disabled, capability withdrawn, discrete scroll received');
  }
}
