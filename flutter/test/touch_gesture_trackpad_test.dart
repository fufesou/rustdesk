import 'package:flutter/widgets.dart';
import 'package:flutter_hbb/common/widgets/gestures.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  testWidgets('a touch-only canvas ignores two-finger trackpad scrolling',
      (tester) async {
    final updates = <Offset>[];
    final gesture = CustomTouchGestureRecognizer(
        supportedDevices: kTouchBasedDeviceKinds)
      ..onTwoFingerScaleUpdate = (event) => updates.add(event.focalPointDelta);
    addTearDown(gesture.dispose);
    await tester.pumpWidget(Listener(
      behavior: HitTestBehavior.opaque,
      onPointerPanZoomStart: gesture.addPointerPanZoom,
    ));

    const scroll = Offset(0, 100);
    const speed = 1000.0;
    await tester.trackpadFlingFrom(Offset.zero, scroll, speed);
    await tester.pumpAndSettle();
    expect(updates, isEmpty);
  });
}
