import 'dart:convert';
import 'dart:html' as html;
import 'dart:typed_data';

import 'package:flutter_hbb/web/cursor_image.dart';
import 'package:image/image.dart' as img;

void main() {
  final straight = decodeWebCursor(
      Uint8List.fromList([
        255,
        255,
        255,
        255,
        0,
        0,
        0,
        0,
        120,
        60,
        30,
        128,
        0,
        0,
        0,
        64,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
      ]),
      6,
      1,
      premultiplied: false);
  final linux = decodeWebCursor(
      Uint8List.fromList(
          [126, 126, 126, 126, 121, 121, 121, 131, 9, 9, 9, 246, 0, 0, 0, 254]),
      2,
      2,
      premultiplied: true);
  showCursor('straight', resizeWebCursor(straight, 3, 1), hotX: 1.6, hotY: 0);
  showCursor('linux-native', linux, hotX: 1, hotY: 1);
  showCursor('linux-shrunk', resizeWebCursor(linux, 1, 1),
      hotX: 1.6, hotY: 0.6);
}

void showCursor(String id, img.Image image,
    {required double hotX, required double hotY}) {
  final raster = encodeWebCursor(image, hotX: hotX.round(), hotY: hotY.round());
  final x = hotX.round().clamp(0, raster.width - 1);
  final y = hotY.round().clamp(0, raster.height - 1);
  final target = html.document.querySelector('#$id')!;
  target.style.cursor =
      'url("data:image/rgba;base64,${base64Encode(raster.png)}") $x $y, auto';
  target.onClick.listen((event) {
    html.document.title = 'PR 80 click $id ${event.screen.x},${event.screen.y}';
  });
}
