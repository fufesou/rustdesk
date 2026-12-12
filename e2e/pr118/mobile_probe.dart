import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:uuid/uuid.dart';

const address = String.fromEnvironment('PR118_ADDRESS');
const backend = String.fromEnvironment('PR118_MOBILE_BACKEND');
const portal = backend == 'gnome-portal';
const guestAddress = portal ? '10.0.2.2:21118' : '10.0.2.2:21119';
const password = String.fromEnvironment('PR118_PASSWORD');
const loginTimeout = Duration(seconds: 15);
const wheelTimeout = Duration(seconds: 20);
const guestCapability =
    portal ? 'supports_smooth_scroll' : 'supports_high_resolution_scroll';
const motion = (2, -3);
const guestMotion = (241, -361);
const portalMotion = (240, -360);
const scrollTypes = ['trackpad_high_resolution', 'trackpad_smooth'];

bool advertisesWheel(Map<String, dynamic> event) {
  final encoded = event['platform_additions'] as String?;
  if (encoded == null || encoded.isEmpty) return false;
  final additions = jsonDecode(encoded) as Map<String, dynamic>;
  return additions[guestCapability] == true;
}

Future<UuidValue> openSession(String endpoint, {required bool guest}) async {
  final session = const Uuid().v4obj();
  final result = bind.sessionAddSync(
    sessionId: session,
    id: endpoint,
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
  if (result.isNotEmpty) {
    throw StateError('Mobile RustDesk rejected the session');
  }
  final login = Completer<void>();
  final wheel = Completer<void>();
  bind.sessionStart(sessionId: session, id: endpoint).listen((event) {
    if (event is! EventToUI_Event) return;
    if (event.field0 == 'close') {
      if (!login.isCompleted) {
        login.completeError(StateError('Mobile session closed before login'));
      }
      return;
    }
    final message = jsonDecode(event.field0) as Map<String, dynamic>;
    if (guest && !wheel.isCompleted && advertisesWheel(message)) {
      wheel.complete();
    }
    if (login.isCompleted) return;
    if (message['name'] == 'peer_info') login.complete();
    if (message['name'] == 'msgbox' && message['type'] == 'error') {
      login.completeError(StateError('Mobile native login failed'));
    }
  });
  await login.future.timeout(loginTimeout);
  if (guest) {
    debugPrint('PR118 Linux wheel logged in; waiting for the capability');
    await wheel.future.timeout(wheelTimeout);
    debugPrint('PR118 Linux wheel capability advertised');
  }
  return session;
}

Future<void> sendScroll(UuidValue session, String reverse, bool guest) async {
  await bind.sessionSetReverseMouseWheel(sessionId: session, value: reverse);
  final (x, y) = guest ? (portal ? portalMotion : guestMotion) : motion;
  final types =
      guest ? [portal ? scrollTypes.last : scrollTypes.first] : scrollTypes;
  final events = [
    for (final type in types) (type, x, y),
    if (!guest) ...[('wheel', -1, 0), ('wheel', 0, 1)],
  ];
  for (final (type, dx, dy) in events) {
    await bind.sessionSendMouse(
        sessionId: session,
        msg: jsonEncode({'type': type, 'x': '$dx', 'y': '$dy'}));
  }
  if (guest && portal) {
    await bind.sessionSendMouse(
        sessionId: session, msg: '{"type":"trackpad_smooth","x":"0","y":"0"}');
  }
}

Future<void> probe(String endpoint, {required bool guest}) async {
  final label = guest ? 'Linux wheel' : 'wire';
  try {
    final session = await openSession(endpoint, guest: guest);
    debugPrint('PR118 $label login complete');
    await sendScroll(session, '', guest);
    await sendScroll(session, 'Y', guest);
    debugPrint('PR118 $label motion submitted');
  } catch (error) {
    debugPrint('PR118 $label failed with ${error.runtimeType}');
    rethrow;
  }
}

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  runApp(const Directionality(
      textDirection: TextDirection.ltr,
      child: Center(child: Text('Trackpad input test'))));
  if (address.isEmpty || password.isEmpty) {
    throw StateError('The mobile test needs a direct address and password');
  }
  await platformFFI.init(kAppTypeMain);
  await probe(address, guest: false);
  if (Platform.isAndroid) await probe(guestAddress, guest: true);
}
