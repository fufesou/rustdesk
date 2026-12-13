import 'dart:convert';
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
const flickDrag = Offset(0, 32);
const verticalHighResolution = 'REL_WHEEL_HI_RES ';
const wheelUnitsPerDetent = 120;
const portalDrag = Offset(0, 0.75);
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

  Future<File> eventLog(Directory guest, String device) async {
    final log = File('${guest.path}/$device-events.txt');
    final deadline = time.elapsed + capabilityWait;
    while (!log.existsSync() && time.elapsed < deadline) {
      await Future<void>.delayed(capabilityPoll);
    }
    expect(log.existsSync(), isTrue, reason: 'The evdev $device is ready');
    return log;
  }

  void checkPreciseGesture(Iterable<String> events, String code, int sign) {
    final motion = events.where((line) => line.contains('_HI_RES '));
    expect(motion, isNotEmpty);
    for (final line in motion) {
      final parts = line.split(' ');
      expect(parts.first, '${code}_HI_RES');
      expect(int.parse(parts.last).sign, sign);
    }
  }

  Future<void> checkInstalledWayland(Directory guest, bool precise) async {
    File('${guest.path}/observe-mouse').createSync();
    final mouse = await eventLog(guest, 'mouse');
    final wheel = Platform.environment['PR118_MODE'] == 'high-resolution'
        ? await eventLog(guest, 'wheel')
        : null;
    for (final (axis, unit) in [(0, Offset(1, 0)), (1, Offset(0, 1))]) {
      final code = axis == 0 ? 'REL_HWHEEL' : 'REL_WHEEL';
      for (final direction in [-1, 1]) {
        final step = unit * direction.toDouble();
        final sign = axis == 0 ? direction : -direction;
        final before = mouse.readAsLinesSync().length;
        final start = wheel?.readAsLinesSync().length ?? 0;
        final pixels = await motion(axis, () {
          listener.onPointerSignal!(PointerScrollEvent(scrollDelta: step));
        });
        expect(mouse.readAsLinesSync().skip(before), ['$code $sign']);
        expect(wheel?.readAsLinesSync().length ?? 0, start);
        await gesture(step * detentGesturePoints);
        final steps = mouse.readAsLinesSync().skip(before + 1);
        final events = wheel?.readAsLinesSync().skip(start) ?? <String>[];
        if (precise) {
          expect(steps, isEmpty);
          checkPreciseGesture(events, code, -sign);
        } else {
          expect(events, isEmpty);
          expect(steps, isNotEmpty);
          expect(steps, everyElement('$code ${-sign}'));
        }
        // The ordinary wheel's GTK offset is zero in both GNOME 46 guests.
        print('$code wheel $sign, GTK moved $pixels px, '
            'trackpad ${steps.length} regular and ${events.length} wheel events');
      }
    }
  }

  Future<void> checkPortal(Directory host,
      {bool Function()? cutTransport}) async {
    expect(File('${host.path}/portal-approved').existsSync(), isTrue);
    final events = File('${host.path}/portal-axis.jsonl');
    final before = events.readAsLinesSync().length;
    List<dynamic> calls() =>
        events.readAsLinesSync().skip(before).map(jsonDecode).toList();
    final movement = {'x': 0, 'y': -portalDrag.dy, 'finish': false};
    listener.onPointerPanZoomStart!(
        PointerPanZoomStartEvent(timeStamp: time.elapsed));
    await Future<void>.delayed(tick);
    listener.onPointerPanZoomUpdate!(PointerPanZoomUpdateEvent(
      timeStamp: time.elapsed,
      pan: portalDrag,
      panDelta: portalDrag,
    ));
    if (cutTransport == null) {
      await Future<void>.delayed(tick);
      listener.onPointerPanZoomEnd!(
          PointerPanZoomEndEvent(timeStamp: time.elapsed));
    } else {
      final deadline = time.elapsed + capabilityWait;
      while (calls().isEmpty && time.elapsed < deadline) {
        await Future<void>.delayed(capabilityPoll);
      }
      expect(calls(), [movement]);
      expect(cutTransport(), isTrue, reason: 'closed the active TCP transport');
    }
    await Future<void>.delayed(held);
    expect(calls(), [
      movement,
      {'x': 0, 'y': 0, 'finish': true},
    ]);
    print('GNOME portal received fractional movement and one finish');
  }

  Future<void> checkDiscreteFlick(Directory host) async {
    expect(File('${host.path}/portal-approved').existsSync(), isTrue);
    final events = File('${host.path}/portal-axis.jsonl');
    final before = events.readAsLinesSync().length;
    final update = time.elapsed + tick;
    listener.onPointerPanZoomStart!(
        PointerPanZoomStartEvent(timeStamp: time.elapsed));
    await Future<void>.delayed(tick);
    listener.onPointerPanZoomUpdate!(PointerPanZoomUpdateEvent(
        timeStamp: update, pan: flickDrag, panDelta: flickDrag));
    await Future<void>.delayed(tick);
    listener
        .onPointerPanZoomEnd!(PointerPanZoomEndEvent(timeStamp: update + tick));
    await Future<void>.delayed(settle);
    listener.onPointerPanZoomStart!(
        PointerPanZoomStartEvent(timeStamp: time.elapsed));
    final flick =
        events.readAsLinesSync().skip(before).map(jsonDecode).toList();
    expect(flick, hasLength(greaterThan(1)));
    expect(flick.every((call) {
      final steps = call['steps'];
      return call['axis'] == 0 && steps is int && steps < 0;
    }), isTrue);
    print('GNOME portal received ${flick.length} steps from the quick fling');
  }

  List<int> verticalWheel(File wheel) => wheel
      .readAsLinesSync()
      .where((line) => line.startsWith(verticalHighResolution))
      .map((line) => int.parse(line.substring(verticalHighResolution.length)))
      .toList();

  Future<(List<int>, List<int>)> release(
      File wheel, Offset delta, Duration gap) async {
    final initial = verticalWheel(wheel).length;
    listener.onPointerPanZoomStart!(
        PointerPanZoomStartEvent(timeStamp: time.elapsed));
    await Future<void>.delayed(tick);
    final updateTime = time.elapsed;
    listener.onPointerPanZoomUpdate!(PointerPanZoomUpdateEvent(
      timeStamp: updateTime,
      pan: delta,
      panDelta: delta,
    ));
    await Future<void>.delayed(gap);
    final beforeRelease = verticalWheel(wheel).length;
    listener.onPointerPanZoomEnd!(
        PointerPanZoomEndEvent(timeStamp: updateTime + gap));
    await Future<void>.delayed(settle);
    final afterRelease = verticalWheel(wheel);
    listener.onPointerPanZoomStart!(
        PointerPanZoomStartEvent(timeStamp: time.elapsed));
    return (
      afterRelease.sublist(initial, beforeRelease),
      afterRelease.sublist(beforeRelease),
    );
  }

  Future<void> checkRelease(Directory guest) async {
    final wheel = File('${guest.path}/wheel-events.txt');
    final deadline = time.elapsed + capabilityWait;
    while (!wheel.existsSync() && time.elapsed < deadline) {
      await Future<void>.delayed(capabilityPoll);
    }
    final (duringHold, afterHold) = await release(wheel, fineDrag, held);
    expect(duringHold, hasLength(1));
    expect(
        duringHold.single.abs(), inInclusiveRange(1, wheelUnitsPerDetent - 1));
    expect(afterHold, isEmpty, reason: 'held release added no wheel motion');
    final (duringSmallFlick, afterSmallFlick) =
        await release(wheel, fineDrag, tick);
    final smallFlick = [...duringSmallFlick, ...afterSmallFlick];
    expect(smallFlick, hasLength(1),
        reason: 'quick release below one step added no wheel motion');
    expect(smallFlick.single.sign, duringHold.single.sign);
    final (duringFlick, afterFlick) = await release(wheel, flickDrag, tick);
    final flick = [...duringFlick, ...afterFlick];
    expect(flick.length, greaterThan(1), reason: 'drag followed by inertia');
    expect(
        flick.every((value) => value.sign == duringHold.single.sign), isTrue);
    print(
        'Three-point drag: ${duringHold.single} wheel units with either release; '
        'quick ${flickDrag.dy.toInt()}-point drag: ${flick.length} wheel events');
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
