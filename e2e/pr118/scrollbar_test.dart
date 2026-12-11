import 'dart:ffi' show DynamicLibrary;
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_hbb/common.dart' show gFFI, initGlobalFFI, isTest;
import 'package:flutter_hbb/common/widgets/remote_input.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/desktop/pages/remote_page.dart' show ImagePaint;
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/model.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:get/get.dart' show RxBool;
import 'package:provider/provider.dart';

import 'pr118_controller_test.dart' show RemoteSession, setting, testTimeout;
import 'scroll_target.dart' show capabilityPoll, capabilityWait, highResolution;

const pan = Offset(96, 72);
const pointer = Offset(64, 48);
const customScale = '150';
const layoutWait = Duration(milliseconds: 400);

Widget remoteImage(FFI ffi) => MaterialApp(
      home: MultiProvider(
        providers: [
          ChangeNotifierProvider.value(value: ffi.canvasModel),
          ChangeNotifierProvider.value(value: ffi.imageModel),
        ],
        child: ImagePaint(
          ffi: ffi,
          id: ffi.id,
          zoomCursor: RxBool(false),
          cursorOverImage: RxBool(false),
          keyboardEnabled: RxBool(true),
          remoteCursorMoved: RxBool(false),
        ),
      ),
    );

Future<void> setView(FFI ffi, String style) async {
  final sessionId = ffi.sessionId;
  if (style == kRemoteViewStyleCustom) {
    await bind.sessionSetFlutterOption(
        sessionId: sessionId, k: kCustomScalePercentKey, v: customScale);
  }
  await bind.sessionSetViewStyle(sessionId: sessionId, value: style);
  await bind.sessionSetScrollStyle(
      sessionId: sessionId, value: kRemoteScrollStyleBar);
  await ffi.canvasModel.updateScrollStyle();
  await ffi.canvasModel.updateViewStyle(refreshMousePos: false);
}

Map<String, dynamic>? mappedPointer(FFI ffi) =>
    ffi.inputModel.processEventToPeer(
      {'type': 'mousemove', 'buttons': 0},
      pointer + Offset(CanvasModel.leftToEdge, CanvasModel.topToEdge),
      moveCanvas: false,
    );

Future<void> disableWheel(FFI ffi) async {
  final guest = Directory(setting('GUEST_DIR'));
  File('${guest.path}/disable-wheel').writeAsStringSync('disable\n');
  final deadline = Stopwatch()..start();
  final peer = ffi.ffiModel.pi;
  while (peer.platformAdditions[highResolution] == true &&
      deadline.elapsed < capabilityWait) {
    await Future<void>.delayed(capabilityPoll);
  }
  expect(File('${guest.path}/wheel-disabled').existsSync(), isTrue);
  expect(peer.platformAdditions[highResolution], isFalse);
}

void main() {
  testWidgets('Live wheel capability preserves scrollbar and pointer mapping',
      (tester) async {
    isTest = true;
    final library = DynamicLibrary.open(setting('LIBRARY'));
    platformFFI.setBindingForTesting(RustdeskImpl(library));
    await initGlobalFFI();
    final ffi = gFFI;
    final style = setting('VIEW');
    await tester.pumpWidget(RawPointerMouseRegion(
        inputModel: ffi.inputModel, child: const SizedBox.expand()));
    RemoteSession? session;
    try {
      final ready = await tester.runAsync(() async {
        await bind.mainInit(appDir: setting('HOME'), customClientConfig: '');
        final remote = RemoteSession(ffi, setting('ADDRESS'));
        remote.start(File(setting('PASSWORD_FILE')).readAsStringSync().trim());
        session = remote;
        await remote.checkPeer();
        return true;
      });
      if (ready == null) return;
      final configured = await tester.runAsync(() async {
        await setView(ffi, style);
        return true;
      });
      if (configured == null) return;
      await tester.pumpWidget(remoteImage(ffi));
      await tester.pump(layoutWait);
      final canvas = ffi.canvasModel;
      expect(canvas.viewStyle.style, style);
      expect(canvas.scrollStyle, ScrollStyle.scrollbar);
      expect(
          canvas.scrollHorizontal.hasClients &&
              canvas.scrollVertical.hasClients,
          isTrue,
          reason: 'The native display must overflow both canvas axes');
      canvas.pushScrollPositionToUI(pan.dx, pan.dy);
      await tester.pump();
      (double, double) offsets() =>
          (canvas.scrollHorizontal.offset, canvas.scrollVertical.offset);
      expect(offsets(), (pan.dx, pan.dy));
      final before = mappedPointer(ffi);
      final display = ffi.ffiModel.pi.displays.single;
      expect(int.parse(before!['x']),
          closeTo(display.x + (pointer.dx + pan.dx) / canvas.scale, 1));
      expect(int.parse(before['y']),
          closeTo(display.y + (pointer.dy + pan.dy) / canvas.scale, 1));
      await tester.runAsync(() => disableWheel(ffi));
      await tester.pump(layoutWait);
      await tester.pump();
      expect(offsets(), (pan.dx, pan.dy));
      expect(mappedPointer(ffi), before);
      print(
          'View $style retained scrollbar offsets ${offsets()} and pointer mapping');
    } finally {
      final remote = session;
      if (remote != null) await tester.runAsync(remote.close);
    }
  }, timeout: const Timeout(testTimeout));
}
