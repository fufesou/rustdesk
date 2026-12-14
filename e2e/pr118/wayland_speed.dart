import 'dart:convert';
import 'dart:io';
import 'dart:ui';

import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/models/model.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

import 'scroll_target.dart';

// A 25-point drag spans 1.5 detents at default speed. Both speeds give
// integral totals, while the slow drag needs fractional units to accumulate.
const _dragPoints = 25.0;
const _defaultDetents = 1.5;
const _update = Offset(0, _dragPoints / detentGestureUpdates);

Future<void> _setSpeed(FFI ffi, int speed) async {
  await bind.sessionSetTrackpadSpeed(sessionId: ffi.sessionId, value: speed);
  await ffi.inputModel.updateTrackpadSpeed();
  expect(ffi.inputModel.trackpadSpeed, speed);
}

Future<void> checkWaylandSpeed(ScrollTarget target, FFI ffi, Directory logs,
    {required bool portal}) async {
  final name = portal ? 'portal-axis.jsonl' : 'wheel-events.txt';
  final events = File('${logs.path}/$name');
  final original = ffi.inputModel.trackpadSpeed;
  try {
    for (final speed in [kMinTrackpadSpeed, kDefaultTrackpadSpeed]) {
      await _setSpeed(ffi, speed);
      final start = portal
          ? events.readAsLinesSync().length
          : target.verticalWheel(events).length;
      await target.gesture(_update);
      await Future<void>.delayed(settle);
      if (portal) {
        _checkPortal(events.readAsLinesSync().skip(start), speed);
      } else {
        _checkWheel(target.verticalWheel(events).skip(start), speed);
      }
    }
  } finally {
    await _setSpeed(ffi, original);
  }
}

void _checkWheel(Iterable<int> motion, int speed) {
  expect(motion, hasLength(detentGestureUpdates), reason: 'uinput $speed%');
  expect(motion, everyElement(greaterThan(0)));
  final total = motion.reduce((a, b) => a + b);
  expect(total,
      _defaultDetents * wheelUnitsPerDetent * speed / kDefaultTrackpadSpeed);
  print('uinput $speed% delivered $total high-resolution units');
}

void _checkPortal(Iterable<String> lines, int speed) {
  final delta = -_update.dy * speed / kDefaultTrackpadSpeed;
  expect(
      lines.map(jsonDecode).toList(),
      [
        for (var i = 0; i < detentGestureUpdates; i++)
          {'x': 0, 'y': delta, 'finish': false},
        {'x': 0, 'y': 0, 'finish': true},
      ],
      reason: 'GNOME portal $speed%');
  print(
      'GNOME portal $speed% delivered ${delta * detentGestureUpdates} points and one finish');
}
