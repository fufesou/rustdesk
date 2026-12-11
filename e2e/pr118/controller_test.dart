import 'dart:async';
import 'dart:convert';
import 'dart:ffi';
import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/common/widgets/remote_input.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/model.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

import 'scroll_target.dart';

String setting(String name) => Platform.environment['PR118_$name']!;

const smooth = 'supports_smooth_scroll';
const targetLoginTimeout = Duration(seconds: 15);
const testTimeout = Duration(seconds: 55);
const closeTimeout = Duration(seconds: 5);

class RemoteSession {
  final FFI ffi;
  final String address;
  late final StreamSubscription<EventToUI> subscription;
  final loggedIn = Completer<void>();
  final direct = Completer<bool>();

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
}

void main() {
  testWidgets('RustDesk direct scroll to the native desktop target',
      (tester) async {
    isTest = true;
    final library = DynamicLibrary.open(setting('LIBRARY'));
    platformFFI.setBindingForTesting(RustdeskImpl(library));
    await initGlobalFFI();
    await tester.pumpWidget(RawPointerMouseRegion(
        inputModel: gFFI.inputModel, child: const SizedBox.expand()));
    final listener = tester.widget<Listener>(find
        .descendant(
            of: find.byType(RawPointerMouseRegion),
            matching: find.byType(Listener))
        .first);
    await tester.runAsync(() async {
      final session = RemoteSession(gFFI, setting('ADDRESS'));
      await bind.mainInit(appDir: setting('HOME'), customClientConfig: '');
      session.start(File(setting('PASSWORD_FILE')).readAsStringSync().trim());
      try {
        await session.loggedIn.future.timeout(targetLoginTimeout,
            onTimeout: () {
          throw StateError('Missing the native peer_info login event');
        });
        expect(session.direct.isCompleted, isTrue,
            reason: 'Missing the native connection_ready event');
        expect(await session.direct.future, isTrue);
        final peer = gFFI.ffiModel.pi;
        expect(peer.platform, 'Linux');
        expect(peer.isWayland, setting('BACKEND') == 'installed-wayland');
        final highResolutionExpected = setting('MODE') == 'high-resolution';
        if (highResolutionExpected) {
          final timer = Stopwatch()..start();
          while (peer.platformAdditions[highResolution] != true &&
              timer.elapsed < capabilityWait) {
            await Future<void>.delayed(capabilityPoll);
          }
        }
        expect(peer.platformAdditions[highResolution] ?? false,
            highResolutionExpected);
        expect(peer.platformAdditions[smooth] ?? false, isFalse);
        print(
            'Peer ${peer.version}: ${setting('MODE')}, direct ${setting('BACKEND')}');
        final target = ScrollTarget(listener, File(setting('TARGET')));
        if (setting('CHECKS') == 'regressions') {
          await target.checkRelease(Directory(setting('GUEST_DIR')));
        }
        await target.checkDirections();
        if (setting('CHECKS') == 'regressions') {
          await target.checkControls(gFFI);
          await target.checkCapabilityWithdrawal(
              gFFI, Directory(setting('GUEST_DIR')));
        }
      } finally {
        gFFI.inputModel.waitLastFlingDone();
        await session.close();
      }
    });
    expect(tester.takeException(), isNull);
  }, timeout: const Timeout(testTimeout));
}
