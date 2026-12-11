import 'dart:async';
import 'dart:convert';

import 'package:flutter/widgets.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:uuid/uuid.dart';

const address = String.fromEnvironment('PR118_ADDRESS');
const password = String.fromEnvironment('PR118_PASSWORD');
const receiver = String.fromEnvironment('PR118_RECEIVER', defaultValue: 'wire');
const loginTimeout = Duration(seconds: 15);
const motion = (2, -3);
const guestMotion = (241, -361);
const scrollTypes = ['trackpad_high_resolution', 'trackpad_smooth'];

Future<UuidValue> openSession() async {
  final session = const Uuid().v4obj();
  final result = bind.sessionAddSync(
    sessionId: session,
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
  if (result.isNotEmpty) {
    throw StateError('Mobile RustDesk rejected the session');
  }
  final login = Completer<void>();
  bind.sessionStart(sessionId: session, id: address).listen((event) {
    if (event is! EventToUI_Event || login.isCompleted) return;
    if (event.field0 == 'close') {
      login.completeError(StateError('Mobile session closed before login'));
      return;
    }
    final message = jsonDecode(event.field0) as Map<String, dynamic>;
    if (message['name'] == 'peer_info') login.complete();
    if (message['name'] == 'msgbox' && message['type'] == 'error') {
      login.completeError(StateError('Mobile native login failed'));
    }
  });
  await login.future.timeout(loginTimeout);
  return session;
}

Future<void> sendScroll(UuidValue session, String reverse) async {
  await bind.sessionSetReverseMouseWheel(sessionId: session, value: reverse);
  final (x, y) = receiver == 'wire' ? motion : guestMotion;
  final types = receiver == 'wire' ? scrollTypes : [scrollTypes.first];
  for (final type in types) {
    await bind.sessionSendMouse(
        sessionId: session,
        msg: jsonEncode({'type': type, 'x': '$x', 'y': '$y'}));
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
  final session = await openSession();
  await sendScroll(session, '');
  await sendScroll(session, 'Y');
}
