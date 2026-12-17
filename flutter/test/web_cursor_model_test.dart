@TestOn('browser')

import 'dart:convert';
import 'dart:js' as js;
import 'dart:typed_data';

import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/models/model.dart';
import 'package:flutter_hbb/web/custom_cursor.dart' as web;
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:uuid/uuid.dart';

const _size = 32;
const _hotX = 6;
const _hotY = 10;
const _linuxTile = [
  [126, 126, 126, 126],
  [121, 121, 121, 131],
  [9, 9, 9, 246],
  [0, 0, 0, 254],
];
const _straightTile = [
  [120, 60, 30, 128]
];

class _Session extends Fake implements FFI {
  @override
  String id = 'web-cursor';
  @override
  final sessionId = const Uuid().v4obj();
  @override
  late final ffiModel = FfiModel(WeakReference(this));
  @override
  late final cursorModel = CursorModel(WeakReference(this));

  Future<void> receive(String id, List<List<int>> tile,
      {int hotX = _hotX, int hotY = _hotY}) {
    final pixels = Uint8List.fromList([
      for (var y = 0; y < _size; y++)
        for (var x = 0; x < _size; x++)
          ...tile[((y % 2) * 2 + x % 2) % tile.length],
    ]);
    return ffiModel.handleCursorData(id, hotX, hotY, _size, _size, pixels);
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  late _Session session;
  late List<Map<String, dynamic>> cssCursors;

  setUp(() {
    session = _Session();
    cssCursors = [];
    js.context['setByName'] = js.allowInterop((String name, String value) {
      expect(name, 'cursor');
      if (value != 'auto') {
        cssCursors.add(jsonDecode(value) as Map<String, dynamic>);
      }
    });
  });
  tearDown(() {
    session.cursorModel.clear();
    js.context.deleteProperty('setByName');
  });

  Future<Map<String, dynamic>> display(double scale) async {
    final model = session.cursorModel;
    final cursor = web.buildCursorOfCache(model, scale, model.cache)
        as web.FlutterCustomMemoryImageCursor;
    final previous = cssCursors.length;
    await web.CursorManager.instance.setSystemCursor(cursor.key);
    expect(cssCursors, hasLength(previous + 1));
    return cssCursors.last;
  }

  void expectCursor(Map<String, dynamic> css,
      {required int size,
      required (int, int) hotspot,
      required List<int> pixel}) {
    final image =
        img.decodePng(base64Decode((css['url'] as String).split(',').last))!;
    expect((image.width, image.height), (size, size));
    expect((css['hotx'], css['hoty']), hotspot);
    expect(image.getPixel(0, 0).toList(), pixel);
  }

  test('Linux cursor keeps its translucent edge through resize and ID replay',
      () async {
    session.ffiModel.pi.platform = kPeerPlatformLinux;
    await session.receive('1', _linuxTile);
    expectCursor(await display(1),
        size: _size, hotspot: (_hotX, _hotY), pixel: [255, 255, 255, 126]);
    final resized = await display(0.5);
    expectCursor(resized,
        size: _size ~/ 2,
        hotspot: (_hotX ~/ 2, _hotY ~/ 2),
        pixel: [86, 86, 86, 189]);

    await session.receive('2', _straightTile);
    expect((await display(0.5))['url'], isNot(resized['url']));
    final replay = {'id': '1'};
    session.ffiModel.updateLastCursorId(replay);
    session.ffiModel.handleCursorId(replay);
    expect(await display(0.5), resized);
  });

  test('rounded hotspot remains inside the shrunk CSS raster', () async {
    session.ffiModel.pi.platform = kPeerPlatformWindows;
    await session.receive('3', _straightTile, hotX: _size - 1, hotY: _size - 1);
    final css = await display(0.5);
    expect((css['hotx'], css['hoty']), (_size ~/ 2 - 1, _size ~/ 2 - 1));
  });

  test('Windows cursor keeps straight-alpha color', () async {
    session.ffiModel.pi.platform = kPeerPlatformWindows;
    await session.receive('1', _straightTile);
    expectCursor(await display(1),
        size: _size, hotspot: (_hotX, _hotY), pixel: _straightTile.single);
  });
}
