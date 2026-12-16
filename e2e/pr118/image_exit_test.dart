import 'package:flutter/gestures.dart';
import 'package:flutter_test/flutter_test.dart'
    hide isLinux, isMacOS, isWindows, isAndroid, isIOS, isWeb, isMobile;

import 'pr118_desktop_test.dart' as desktop;
import 'package:flutter_hbb/desktop/pages/remote_page.dart';

const _image = Offset(160, 52);
const _toolbar = Offset(160, 28);
const _toolbarHeight = 40.0;

class _Capture extends desktop.ScrollCapture {
  final grabs = <bool>[];
  @override
  String mainGetInputSource({dynamic hint}) => 'Input source 1';
  @override
  void sessionEnterOrLeave(
          {required SessionID sessionId, required bool enter, dynamic hint}) =>
      grabs.add(enter);
  @override
  Future<void> setCurSessionId(
      {required SessionID sessionId, dynamic hint}) async {}
  @override
  String getLocalFlutterOption({required String k, dynamic hint}) => '';
}

class _Session extends desktop.Session {
  @override
  final bool closed = false;
  @override
  late final CanvasModel canvasModel = CanvasModel(WeakReference(this));
  @override
  late final CursorModel cursorModel = CursorModel(WeakReference(this));
}

// Use the page callbacks without opening the real session in initState.
class _WindowedPage extends _RemotePageState {
  @override
  final RemotePage widget;
  _WindowedPage(this.widget, _Session session) : super(widget.id) {
    _ffi = session;
  }
}

Future<TestGesture> _showImage(
    WidgetTester tester, _WindowedPage page, VoidCallback enterToolbar) async {
  await tester.pumpWidget(Directionality(
    textDirection: TextDirection.ltr,
    child: Focus(
      focusNode: page._rawKeyFocusNode,
      autofocus: isWindows,
      onFocusChange: isMacOS ? (_) => page._onMacOSFocusChange() : null,
      child: Stack(fit: StackFit.expand, children: [
        page._buildRawPointerMouseRegion(const ColoredBox(color: Colors.black),
            page.enterView, page.leaveView),
        Positioned(
          top: 0,
          left: 0,
          right: 0,
          height: _toolbarHeight,
          child: MouseRegion(
            onEnter: (_) => enterToolbar(),
            child: const ColoredBox(color: Colors.blue),
          ),
        ),
      ]),
    ),
  ));
  await tester.pump();
  final mouse = await tester.createGesture(kind: PointerDeviceKind.mouse);
  await mouse.addPointer(location: _image);
  await tester.pump();
  expect(page._rawKeyFocusNode.hasFocus, isTrue);
  return mouse;
}

Future<void> _flick(WidgetTester tester, _Capture capture, TestGesture mouse,
    {required bool early, required bool exit, required bool legacy}) async {
  final touch = await tester.createGesture(kind: PointerDeviceKind.trackpad);
  await touch.panZoomStart(_image);
  await touch.panZoomUpdate(_image,
      pan: desktop.highResolutionFlick, timeStamp: desktop.frame);
  Future<void> release() => touch.panZoomEnd(timeStamp: desktop.frame * 2);
  if (!early) {
    await release();
    await tester.pump(desktop.frame * 3);
  }
  final events = capture.scroll;
  expect(events.length, early ? 1 : greaterThan(1));
  expect(events.last.$3, isPositive);
  final count = events.length;
  if (exit) await mouse.moveTo(_toolbar);
  await tester.pump();
  if (exit && !legacy) expect(events.skip(count), [(events.first.$1, 0, 0)]);
  if (early) await release();
  await tester.pump(desktop.timeForFling);
  if (exit && !legacy) {
    expect(events.skip(count), [(events.first.$1, 0, 0)]);
  } else {
    expect(events.skip(count).first.$3, isPositive);
    expect(events.where((e) => e.$3 == 0), hasLength(legacy ? 0 : 1));
  }
}

void main() {
  for (final scenario in [
    'fling',
    'early exit',
    'smooth',
    'legacy',
    'no exit',
    if (isMacOS) 'active grab' else 'keyboard disabled',
  ]) {
    testWidgets('image to toolbar with $scenario', (tester) async {
      final capture = _Capture();
      platformFFI.setBindingForTesting(capture);
      final smooth = scenario == 'smooth';
      final legacy = scenario == 'legacy';
      final exit = scenario != 'no exit';
      final capability = smooth
          ? kPlatformAdditionsSupportsSmoothScroll
          : kPlatformAdditionsSupportsHighResolutionScroll;
      final session = _Session();
      session.ffiModel.pi
        ..platform = kPeerPlatformLinux
        ..platformAdditions = {if (!legacy) capability: true};
      final page = _WindowedPage(
          RemotePage(id: session.id, toolbarState: ToolbarState()), session);
      addTearDown(() => removeSharedStates(session.id));
      addTearDown(() => session.inputModel.waitLastFlingDone());
      session.canvasModel.initializeEdgeScrollFallback(tester);
      if (scenario == 'keyboard disabled') {
        session.ffiModel.updatePermission({'keyboard': 'false'}, session.id);
      }
      stateGlobal.isFocused.value = true;
      var entries = 0;
      final mouse = await _showImage(tester, page, () => entries++);
      if (isMacOS && scenario != 'active grab') {
        page.onWindowBlur();
        await tester.pump();
        page.onWindowFocus();
        await tester.pump();
        expect(capture.grabs, [true, false]);
      }
      await _flick(tester, capture, mouse,
          early: smooth || scenario == 'early exit',
          exit: exit,
          legacy: legacy);
      expect(entries, exit ? 1 : 0);
      if (isMacOS) expect(capture.grabs, [true, false]);
      if (isWindows) expect(page._rawKeyFocusNode.hasFocus, isTrue);
      await mouse.removePointer();
    });
  }
}
