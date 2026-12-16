import 'dart:convert';
import 'dart:io';

import 'package:flutter/gestures.dart';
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
