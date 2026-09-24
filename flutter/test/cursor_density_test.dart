import 'dart:typed_data';

import 'package:flutter_hbb/models/model.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:uuid/uuid.dart';

class _Session extends Fake implements FFI {
  @override
  String id = 'density';
  @override
  final sessionId = const Uuid().v4obj();
  @override
  late final ffiModel = FfiModel(WeakReference(this));
  @override
  late final cursorModel = CursorModel(WeakReference(this));
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  test('invalid density clears the selected image until a valid shape arrives',
      () async {
    final session = _Session();
    final cursor = session.cursorModel;
    addTearDown(cursor.disposeImages);
    final pixels = Uint8List(8 * 8 * 4);
    Future<void> receive(String id, double density) async =>
        await session.ffiModel
            .handleCursorData(id, 0, 0, 8, 8, pixels, density);
    await receive('1', 0);
    expect(cursor.image, isNotNull);
    await receive('2', -1);
    expect(cursor.image, isNull);
    expect(cursor.cache, isNull);
    await receive('2', 2);
    expect(cursor.image, isNotNull);
    expect(cursor.cache?.pixelRatio, 2);
  });
}
