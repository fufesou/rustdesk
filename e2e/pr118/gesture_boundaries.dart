import 'dart:convert';
import 'dart:io';

import 'package:flutter/gestures.dart';
import 'package:flutter_hbb/common.dart' show gFFI;
import 'package:flutter_hbb/models/model.dart' show CanvasModel;
import 'package:flutter_test/flutter_test.dart';

import 'scroll_target.dart';

const _slightScale = 1.002;
const _pinchScale = 1.2;
const _unchangedScale = 1.0;
const _mixedPan = Offset(0, 1.5);

Future<void> checkPortalPinch(ScrollTarget target, Directory logs) async {
  final events = File('${logs.path}/portal-axis.jsonl');
  final move = {'x': 0, 'y': -portalDrag.dy, 'finish': false};
  const finish = {'x': 0, 'y': 0, 'finish': true};
  final mixed = {'x': 0, 'y': -_mixedPan.dy, 'finish': false};
  for (final (label, scale, delta, resume) in const [
    ('pan control', _unchangedScale, _mixedPan, true),
    ('slight scale', _slightScale, Offset.zero, true),
    ('pinch', _pinchScale, Offset.zero, false),
    ('simultaneous pan and scale', _slightScale, _mixedPan, true),
  ]) {
    final start = events.readAsLinesSync().length;
    await _panWithScale(target, scale, delta, resume: resume);
    final calls = events.readAsLinesSync().skip(start).map(jsonDecode).toList();
    print('GNOME portal $label (scale $scale) $calls');
    if (scale == _unchangedScale) {
      expect(calls, [move, mixed, move, finish]);
    } else if (!resume) {
      expect(calls, [move, finish]);
    } else {
      // Report whether the pan split without requiring a split to persist.
      expect(
          calls,
          anyOf([
            equals([move, move, finish]),
            equals([move, finish, move, finish]),
            if (delta != Offset.zero) equals([move, mixed, move, finish]),
          ]));
      final finishes = calls.where((e) => e['finish'] == true).length;
      print('GNOME $label finishes $finishes');
    }
  }
}

Future<void> _panWithScale(ScrollTarget target, double scale, Offset delta,
    {required bool resume}) async {
  final input = target.listener;
  final time = target.time;
  input.onPointerPanZoomStart!(
      PointerPanZoomStartEvent(timeStamp: time.elapsed));
  var pan = Offset.zero;
  // Flutter reports cumulative scale. Keep it steady on the resumed pan.
  for (final (step, zoom) in [
    (portalDrag, _unchangedScale),
    (delta, scale),
    if (resume) (portalDrag, scale),
  ]) {
    await Future<void>.delayed(tick);
    pan += step;
    input.onPointerPanZoomUpdate!(PointerPanZoomUpdateEvent(
        timeStamp: time.elapsed, pan: pan, panDelta: step, scale: zoom));
  }
  await Future<void>.delayed(tick);
  input.onPointerPanZoomEnd!(PointerPanZoomEndEvent(timeStamp: time.elapsed));
  await Future<void>.delayed(settle);
}

enum _Timing { paced, immediate, queued, inertia }

enum _Marker { move, down }

const _samples = 12;
const _smallDrag = Offset(0, 1.25);
const _poll = Duration(milliseconds: 1);
const _targetLeft = 0.1;
const _targetRight = 0.2;
const _targetY = 0.8;

Future<void> checkWheelOrder(
    ScrollTarget target, Directory guest, int Function() sent) async {
  final wheel = File('${guest.path}/wheel-order.txt');
  final mouse = File('${guest.path}/mouse-order.txt');
  final path = Platform.environment['PR118_EVIDENCE']!;
  final report = File('$path/wheel-order.csv');
  report.writeAsStringSync('timing,marker,trial,submitted_before_marker,'
      'wheel_events,first_scroll_minus_marker_us,last_scroll_minus_marker_us\n');
  for (final timing in _Timing.values) {
    for (final marker in _Marker.values) {
      var late = 0;
      var tied = 0;
      for (var trial = 0; trial < _samples; trial++) {
        final start =
            (wheel.readAsLinesSync().length, mouse.readAsLinesSync().length);
        final before = sent();
        await _scroll(target, timing, sent);
        final submitted = sent() - before;
        await _mark(target, marker, trial);
        final count = sent() - before;
        expect(count, timing == _Timing.queued ? 2 : submitted);
        final times = _compare(wheel.readAsLinesSync().skip(start.$1),
            mouse.readAsLinesSync().skip(start.$2), marker,
            count: count);
        report.writeAsStringSync(
            '${timing.name},${marker.name},$trial,$submitted,$count,${times.first},${times.last}\n',
            mode: FileMode.append);
        if (times.last > 0) late++;
        if (times.last == 0) tied++;
      }
      print(
          'Kernel ${timing.name} ${marker.name} last scroll later $late/$_samples, ties $tied');
    }
  }
}

List<int> _compare(
    Iterable<String> wheel, Iterable<String> mouse, _Marker marker,
    {required int count}) {
  final pointer = mouse.map((line) => line.split(' ')).toList();
  expect(pointer.map((e) => e.first),
      marker == _Marker.move ? ['move'] : ['down', 'up']);
  final stamp = int.parse(pointer.first.last);
  expect(wheel, hasLength(count));
  expect(wheel, everyElement(startsWith('scroll ')));
  final deltas =
      wheel.map((line) => int.parse(line.split(' ').last) - stamp).toList();
  expect(deltas, orderedEquals(deltas.toList()..sort()));
  return deltas;
}

Future<void> _scroll(
    ScrollTarget target, _Timing timing, int Function() sent) async {
  final input = target.listener;
  final time = target.time;
  final before = sent();
  final fling = timing == _Timing.inertia;
  final delta = fling ? flickDrag : _smallDrag;
  input.onPointerPanZoomStart!(
      PointerPanZoomStartEvent(timeStamp: time.elapsed));
  final stamp = time.elapsed;
  input.onPointerPanZoomUpdate!(
      PointerPanZoomUpdateEvent(timeStamp: stamp, pan: delta, panDelta: delta));
  if (timing == _Timing.queued) {
    // Two updates in the same turn exercise the pending bridge send.
    input.onPointerPanZoomUpdate!(PointerPanZoomUpdateEvent(
        timeStamp: stamp, pan: delta + delta, panDelta: delta));
  }
  if (fling) await Future<void>.delayed(tick);
  input.onPointerPanZoomEnd!(
      PointerPanZoomEndEvent(timeStamp: fling ? stamp + tick : stamp));
  if (timing == _Timing.paced) await Future<void>.delayed(tick);
  if (fling) {
    final deadline = time.elapsed + settle;
    while (sent() <= before + 1 && time.elapsed < deadline) {
      await Future<void>.delayed(_poll);
    }
    expect(sent(), greaterThan(before + 1), reason: 'Inertia started');
  }
  expect(sent(), greaterThan(before), reason: 'Motion reached the bridge');
}

Future<void> _mark(ScrollTarget target, _Marker marker, int trial) async {
  final canvas = gFFI.canvasModel;
  final size = gFFI.ffiModel.rect!.size;
  // Alternate x so that Linux emits an ABS_X event on every move.
  final x = marker == _Marker.move && trial.isEven ? _targetRight : _targetLeft;
  final position = Offset(
          CanvasModel.leftToEdge + canvas.x, CanvasModel.topToEdge + canvas.y) +
      Offset(size.width * x, size.height * _targetY) * canvas.scale;
  final input = target.listener;
  if (marker == _Marker.move) {
    input.onPointerHover!(
        PointerHoverEvent(kind: PointerDeviceKind.mouse, position: position));
  } else {
    input.onPointerDown!(PointerDownEvent(
        kind: PointerDeviceKind.mouse,
        position: position,
        buttons: kPrimaryMouseButton));
    await Future<void>.delayed(tick);
    input.onPointerUp!(
        PointerUpEvent(kind: PointerDeviceKind.mouse, position: position));
  }
  await Future<void>.delayed(settle);
}
