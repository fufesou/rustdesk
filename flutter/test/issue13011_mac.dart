part of 'issue13011_ipad_pointer_test.dart';

const _markerSide = 32.0;
const trackpadScale = 1.25;
const trackpadDevice = 99;
const _rgbaStride = 4;
const _channelMax = 255;
const _deliveryLimit = Duration(seconds: 8);
const _loginLimit = Duration(seconds: 35);
final _macLog = File("${env['RUNNER_TEMP']}/target.txt");
final _cursorLog = File("${env['TRACE_DIR']}/mouse-order.txt");

class Sender extends RustdeskImpl {
  Sender(DynamicLibrary lib) : super.raw(RustdeskPlatform(lib));

  final scales = <int>[];
  final scroll = <int>[];
  final buttons = <String>[];

  @override
  Future<void> sessionSendPointer(
      {required SessionID sessionId, required String msg, dynamic hint}) {
    final value = jsonDecode(msg)['v'];
    if (value['t'] == 'scale') scales.add(value['v'] as int);
    return super.sessionSendPointer(sessionId: sessionId, msg: msg, hint: hint);
  }

  @override
  Future<void> sessionSendMouse(
      {required SessionID sessionId, required String msg, dynamic hint}) {
    final event = jsonDecode(msg);
    if (event['type'] == 'trackpad') scroll.add(int.parse(event['y']));
    if (event['type'] == 'down' || event['type'] == 'up') {
      buttons.add("${event['buttons']}:${event['type']}");
    }
    return super.sessionSendMouse(sessionId: sessionId, msg: msg, hint: hint);
  }
}

class DirectSession {
  final id = gFFI.sessionId;
  final ready = Completer<void>();
  late final StreamSubscription<EventToUI> events;
  bool direct = false;

  Future<void> connect(String host) async {
    await bind.mainInit(appDir: env['RUNNER_TEMP']!, customClientConfig: '');
    gFFI.id = endpoint;
    final error = bind.sessionAddSync(
        sessionId: id,
        id: endpoint,
        isFileTransfer: false,
        isViewCamera: false,
        isPortForward: false,
        isRdp: false,
        isTerminal: false,
        switchUuid: '',
        forceRelay: false,
        password:
            File("${env['TRACE_DIR']}/password").readAsStringSync().trim(),
        isSharedPassword: false,
        loginMethod: '');
    expect(error, isEmpty);
    events = bind
        .sessionStart(sessionId: id, id: endpoint)
        .listen(receive, onError: ready.completeError);
    await ready.future.timeout(_loginLimit);
    expect(direct, isTrue);
    expect(gFFI.ffiModel.pi.platform, host);
    expect(gFFI.ffiModel.pi.version, env['HOST_VERSION']);
    expect(gFFI.ffiModel.keyboard, isTrue);
    const follow = 'follow-remote-cursor';
    expect(
        bind.sessionGetToggleOptionSync(sessionId: id, arg: follow), isFalse);
    record(
        'Direct $host session, $follow off, display=${gFFI.ffiModel.rect?.size}');
    expect(gFFI.ffiModel.pi.displays.first.scale, 1);
    if (isIOS && host == kPeerPlatformMacOS) await _parkCursor();
  }

  Future<void> receive(EventToUI event) async {
    if (event is EventToUI_Rgba) {
      bind.sessionNextRgba(sessionId: id, display: event.field0);
    }
    if (event is! EventToUI_Event || event.field0 == 'close') return;
    final msg = jsonDecode(event.field0) as Map<String, dynamic>;
    if (msg['name'] == 'connection_ready') direct = msg['direct'] == 'true';
    if (msg['name'] == 'permission' && msg.containsKey('keyboard')) {
      record("Peer keyboard permission: ${msg['keyboard']}");
      expect(msg['keyboard'], 'true', reason: 'Host keyboard permission');
    }
    if (msg['name'] == 'msgbox' && msg['type'] == 'error') {
      final error = StateError('Direct session reported an error');
      if (ready.isCompleted) throw error;
      ready.completeError(error);
    }
    if (msg['name'] == 'peer_info' && !ready.isCompleted) {
      try {
        await gFFI.ffiModel.handlePeerInfo(msg, endpoint, false);
        await gFFI.ffiModel.updateCurDisplay(id);
        ready.complete();
      } catch (error, stack) {
        ready.completeError(error, stack);
      }
    }
  }

  Future<void> close() async {
    await bind.sessionClose(sessionId: id);
    // The bridge stream can wait for another native event after the session closes.
    unawaited(events.cancel());
  }
}

Future<void> _waitForMac(String label, bool Function() delivered) async {
  final elapsed = Stopwatch()..start();
  while (!delivered()) {
    if (elapsed.elapsed > _deliveryLimit) throw TimeoutException(label);
    await Future<void>.delayed(frame);
  }
}

Future<void> _parkCursor() async {
  const park = Offset(100, 100);
  final start = _cursorLog.readAsLinesSync().length;
  await gFFI.inputModel.moveMouse(park.dx, park.dy);
  await _waitForMac(
      'Direct Mac motion',
      () => _cursorLog.readAsLinesSync().skip(start).any(
          (s) => s.startsWith('move ') && s.endsWith(' ${park.dx.toInt()}')));
}

class _Marker {
  final String name;
  final Offset point;
  final Color color;

  const _Marker(this.name, this.point, this.color);

  Map<String, Object> toJson() => {
        'name': name,
        'x': point.dx,
        'y': point.dy,
        'side': _markerSide,
        'red': color.red / _channelMax,
        'green': color.green / _channelMax,
        'blue': color.blue / _channelMax,
      };

  String event(String edge) =>
      '$edge $name ${point.dx.round()} ${point.dy.round()}';
}

const _cursor = _Marker('cursor', center, Color(0xffff0000));
const _finger = _Marker('finger', Offset(200, 180), Color(0xff00ff00));
const _beforePan = _Marker('beforePan', clickPoint, Color(0xff0000ff));
const _afterPinch = _Marker('afterPinch', Offset(478, 326), Color(0xff00ffff));
final _display = gFFI.ffiModel.rect!;
final _steady = _Marker('steady', _display.center, const Color(0xffffff00));
final _afterPan = _Marker(
    'afterPan',
    Offset(
      (clickPoint.dx * _display.width / viewport.width).floorToDouble(),
      (clickPoint.dy * _display.height / viewport.height).floorToDouble(),
    ),
    const Color(0xffff00ff));

Future<void> _loadMarkers(WidgetTester tester) async {
  final targets = [
    _cursor,
    _finger,
    _steady,
    _beforePan,
    _afterPan,
    _afterPinch
  ];
  final layout = File("${env['RUNNER_TEMP']}/targets.json");
  File('${layout.path}.tmp').writeAsStringSync(jsonEncode(targets));
  File('${layout.path}.tmp').renameSync(layout.path);
  await tester.runAsync(() => _waitForMac('AppKit targets ready',
      () => _macLog.readAsLinesSync().any((s) => s.startsWith('ready '))));
  final picture = ui.PictureRecorder();
  final surface = ui.Canvas(picture);
  surface.drawRect(_display, Paint()..color = Colors.black);
  for (final target in targets) {
    surface.drawRect(
        Rect.fromCenter(
            center: target.point, width: _markerSide, height: _markerSide),
        Paint()..color = target.color);
  }
  final image = picture.endRecording();
  await gFFI.imageModel.update(
      image.toImageSync(_display.width.toInt(), _display.height.toInt()));
  image.dispose();
}

Future<void> _capture(WidgetTester tester, String name) async {
  final boundary = tester.renderObject<RenderRepaintBoundary>(
      find.byKey(const ValueKey('remote-image')));
  await tester.runAsync(() async {
    final image = await boundary.toImage();
    try {
      final bytes = (await image.toByteData(format: ui.ImageByteFormat.png))!;
      File('${results.parent.path}/$name.png').writeAsBytesSync(
          bytes.buffer.asUint8List(bytes.offsetInBytes, bytes.lengthInBytes));
    } finally {
      image.dispose();
    }
  });
}

Future<void> _expectPaint(
    WidgetTester tester, Offset at, _Marker target) async {
  final boundary = tester.renderObject<RenderRepaintBoundary>(
      find.byKey(const ValueKey('remote-image')));
  final pixel = await tester.runAsync(() async {
    final image = await boundary.toImage();
    try {
      final bytes =
          (await image.toByteData(format: ui.ImageByteFormat.rawRgba))!;
      final offset =
          (at.dy.toInt() * image.width + at.dx.toInt()) * _rgbaStride;
      return bytes.buffer
          .asUint8List(bytes.offsetInBytes + offset, _rgbaStride)
          .toList();
    } finally {
      image.dispose();
    }
  });
  final color = target.color;
  expect(pixel, [color.red, color.green, color.blue, _channelMax],
      reason: 'Expected ${target.name} under $at after painting');
  record(
      'Painted ${target.name} at $at, remote=${target.point} offset=(${canvas.x}, ${canvas.y})');
}

Future<void> _trackpadPinch(
    WidgetTester tester, Sender sender, Offset pointer) async {
  final pad = TestPointer(trackpadDevice, PointerDeviceKind.trackpad);
  final model = gFFI.ffiModel;
  canvas.update(0, 0, initialScale);
  await tester.pump();
  sender.scales.clear();
  await tester.sendEventToBinding(pad.panZoomStart(pointer));
  const halfway = (initialScale + trackpadScale) / 2;
  for (final scale in [halfway, trackpadScale]) {
    await tester.sendEventToBinding(pad.panZoomUpdate(pointer, scale: scale));
    await tester.pump(frame);
  }
  await tester.sendEventToBinding(pad.panZoomEnd());
  await tester.pump(kDoubleTapTimeout);
  record('Trackpad route=${model.pi.platform} viewOnly=${model.viewOnly} '
      'local=${canvas.scale} sent=${sender.scales}');
  if (model.viewOnly) {
    expect(sender.scales, baseline ? [0] : isEmpty);
  } else {
    expect(sender.scales, [greaterThan(0), greaterThan(0), 0]);
  }
}

class _Click {
  final _start = _macLog.readAsLinesSync().length;
  final _traceStart = _cursorLog.readAsLinesSync().length;

  // A pinch sends a standalone up that can reach AppKit after the next hover.
  // Keep the full trace, but start matching this click at its first down.
  List<String> get events => _macLog
      .readAsLinesSync()
      .skip(_start)
      .skipWhile((s) => s.startsWith('up '))
      .toList();
  Iterable<String> get edges => _cursorLog
      .readAsLinesSync()
      .skip(_traceStart)
      .where((s) => !s.startsWith('move '))
      .map((s) => s.split(' ').first);

  Future<void> check(String label, _Marker expected,
      {required bool held}) async {
    await _waitForMac(label, () => events.any((s) => s.startsWith('up ')));
    final actual = events;
    record('$label expected=${expected.name} AppKit=$actual');
    expect(actual, [expected.event('down'), expected.event('up')],
        reason: label);
    if (!held) return;
    await _waitForMac('CoreGraphics $label', () => edges.contains('up'));
    expect(edges, ['down', 'up'], reason: 'CoreGraphics $label');
  }

  // The Mac host groups consecutive downs inside this interval even if
  // the pointer moved from one view to another.
  static Future<void> separateNextClick() async {
    final ready =
        _macLog.readAsLinesSync().singleWhere((s) => s.startsWith('ready '));
    final seconds = double.parse(ready.split(' ').last);
    final interval = Duration(
        microseconds: (Duration.microsecondsPerSecond * seconds).ceil());
    await Future<void>.delayed(interval + frame);
  }
}
