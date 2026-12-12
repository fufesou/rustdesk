import 'dart:convert';

import 'package:fake_async/fake_async.dart';
import 'package:flutter/gestures.dart';
import 'package:flutter_hbb/common.dart' show SessionID;
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/input_model.dart';
import 'package:flutter_hbb/models/model.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:uuid/uuid.dart';

typedef Scroll = (String, int, int);

class ScrollCapture extends Fake implements RustdeskImpl {
  final scroll = <Scroll>[];
  final scales = <int>[];

  @override
  Future<void> sessionSendMouse(
      {required SessionID sessionId, required String msg, dynamic hint}) async {
    final event = jsonDecode(msg) as Map<String, dynamic>;
    scroll.add((event['type'], int.parse(event['x']), int.parse(event['y'])));
  }

  @override
  Future<void> sessionSendPointer(
      {required SessionID sessionId, required String msg, dynamic hint}) async {
    final event = jsonDecode(msg)['v'] as Map<String, dynamic>;
    if (event['t'] == 'scale') scales.add(event['v'] as int);
  }
}

class Session extends Fake implements FFI {
  @override
  final String id = 'pr118-desktop';
  @override
  final SessionID sessionId = const Uuid().v4obj();
  @override
  final ConnType connType = ConnType.defaultConn;
  @override
  late final FfiModel ffiModel = FfiModel(WeakReference(this));
  @override
  late final InputModel inputModel = InputModel(WeakReference(this));
}

const frame = Duration(milliseconds: 16);
const pause = Duration(seconds: 1);
const timeForFling = Duration(seconds: 4);
const fractionalDrag = Offset(0, 3);
const highResolutionFlick = Offset(0, 32);
const windowsDrag = Offset(0, 32);
const pinchScale = 1.2;

Session sessionWith(String platform, Map<String, dynamic> capabilities) {
  final session = Session();
  // InputModel holds only a weak reference to the session while fling timers run.
  addTearDown(() => session.inputModel.waitLastFlingDone());
  session.ffiModel.pi
    ..platform = platform
    ..platformAdditions = capabilities;
  return session;
}

void drag(InputModel input, FakeAsync clock, Offset delta) {
  input.onPointerPanZoomStart(
      PointerPanZoomStartEvent(timeStamp: clock.elapsed));
  clock.elapse(frame);
  input.onPointerPanZoomUpdate(PointerPanZoomUpdateEvent(
    timeStamp: clock.elapsed,
    pan: delta,
    panDelta: delta,
  ));
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  late ScrollCapture capture;
  setUp(() {
    capture = ScrollCapture();
    platformFFI.setBindingForTesting(capture);
  });

  test('high-resolution wheel keeps inertia only for a large quick flick', () {
    for (final (delta, release, hasInertia) in [
      (fractionalDrag, pause, false),
      (fractionalDrag, frame, false),
      (highResolutionFlick, frame, true),
    ]) {
      capture.scroll.clear();
      fakeAsync((clock) {
        final session = sessionWith(kPeerPlatformLinux, {
          kPlatformAdditionsSupportsHighResolutionScroll: true,
        });
        final input = session.inputModel;
        drag(input, clock, delta);
        final (_, x, y) = capture.scroll.single;
        expect(x, 0);
        expect(y, greaterThan(0));
        expect(capture.scroll.single.$1, 'trackpad_high_resolution');
        clock.elapse(release);
        input.onPointerPanZoomEnd(
            PointerPanZoomEndEvent(timeStamp: clock.elapsed));
        clock.elapse(timeForFling);
        final afterRelease = capture.scroll.skip(1).where((e) => e.$3 != 0);
        expect(afterRelease, hasInertia ? isNotEmpty : isEmpty,
            reason:
                '${delta.dy} logical pixels with a ${release.inMilliseconds} ms release');
        expect(afterRelease.every((e) => e.$3 > 0), isTrue);
      });
    }
  });

  test('smooth finger sequence finishes once and adds zero fling motion', () {
    fakeAsync((clock) {
      final session = sessionWith(kPeerPlatformLinux, {
        kPlatformAdditionsSupportsSmoothScroll: true,
      });
      final input = session.inputModel;
      drag(input, clock, fractionalDrag);
      expect(capture.scroll.single.$1, 'trackpad_smooth');
      expect(capture.scroll.single.$3, greaterThan(0));
      clock.elapse(frame);
      input.onPointerPanZoomEnd(
          PointerPanZoomEndEvent(timeStamp: clock.elapsed));
      clock.elapse(timeForFling);
      expect(capture.scroll.skip(1), [('trackpad_smooth', 0, 0)]);
    });
  });

  test('non-Linux peer retains wheel detents and legacy trackpad input', () {
    fakeAsync((clock) {
      final session = sessionWith(kPeerPlatformWindows, {});
      final input = session.inputModel;
      input.onPointerSignalImage(
          const PointerScrollEvent(scrollDelta: Offset(1, 0)));
      input.onPointerSignalImage(
          const PointerScrollEvent(scrollDelta: Offset(0, -1)));
      expect(capture.scroll, [('wheel', -1, 0), ('wheel', 0, 1)]);
      drag(input, clock, windowsDrag);
      expect(capture.scroll.last.$1, 'trackpad');
      expect(capture.scroll.last.$3, greaterThan(0));
    });
  });

  test('pinch keeps the scale event and sends zero wheel motion', () {
    fakeAsync((clock) {
      final session = sessionWith(kPeerPlatformLinux, {
        kPlatformAdditionsSupportsHighResolutionScroll: true,
      });
      final input = session.inputModel;
      input.onPointerPanZoomStart(
          PointerPanZoomStartEvent(timeStamp: clock.elapsed));
      clock.elapse(frame);
      input.onPointerPanZoomUpdate(PointerPanZoomUpdateEvent(
          scale: pinchScale, timeStamp: clock.elapsed));
      clock.elapse(frame);
      input.onPointerPanZoomEnd(
          PointerPanZoomEndEvent(timeStamp: clock.elapsed));
      expect(capture.scales, [greaterThan(0), 0]);
      expect(capture.scroll, isEmpty);
    });
  });

  for (final (platform, capability) in [
    (kPeerPlatformWindows, null),
    (kPeerPlatformMacOS, null),
    (kPeerPlatformLinux, null),
    (kPeerPlatformLinux, kPlatformAdditionsSupportsHighResolutionScroll),
    (kPeerPlatformLinux, kPlatformAdditionsSupportsSmoothScroll),
  ]) {
    final mode = capability ?? 'legacy';

    InputModel startPan(FakeAsync clock) {
      final input = sessionWith(platform, {
        if (capability != null) capability: true,
      }).inputModel;
      drag(input, clock, highResolutionFlick);
      expect(capture.scroll.single.$3, greaterThan(0));
      clock.elapse(frame);
      return input;
    }

    void expectAfterInterruption(FakeAsync clock, int before) {
      clock.elapse(timeForFling);
      final after = capture.scroll.skip(before);
      if (capability == null) {
        expect(after, isNotEmpty);
        expect(after.map((event) => event.$3), everyElement(greaterThan(0)));
      } else {
        expect(after, [(capture.scroll.first.$1, 0, 0)]);
      }
    }

    test('$platform $mode pan followed by pinch and release', () {
      fakeAsync((clock) {
        final input = startPan(clock);
        final before = capture.scroll.length;
        input.onPointerPanZoomUpdate(PointerPanZoomUpdateEvent(
            scale: pinchScale, timeStamp: clock.elapsed));
        input.onPointerPanZoomEnd(
            PointerPanZoomEndEvent(timeStamp: clock.elapsed));
        expect(capture.scales, [greaterThan(0), 0]);
        expectAfterInterruption(clock, before);
      });
    });

    test('$platform $mode window loses focus during scrolling', () {
      fakeAsync((clock) {
        final input = startPan(clock);
        final smooth = capability == kPlatformAdditionsSupportsSmoothScroll;
        if (!smooth) {
          input.onPointerPanZoomEnd(
              PointerPanZoomEndEvent(timeStamp: clock.elapsed));
          clock.elapse(frame * 2);
          expect(capture.scroll.skip(1).map((event) => event.$3),
              contains(greaterThan(0)));
        }
        final before = capture.scroll.length;
        input.onWindowBlur();
        if (smooth) {
          input.onPointerPanZoomEnd(
              PointerPanZoomEndEvent(timeStamp: clock.elapsed));
        }
        expectAfterInterruption(clock, before);
      });
    });
  }
}
