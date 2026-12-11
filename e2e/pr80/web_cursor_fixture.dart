import 'dart:convert';
import 'dart:html' as html;

import 'package:flutter_hbb/web/cursor_image.dart';
import 'package:image/image.dart' as img;

void main() {
  const hotX = 2;
  const hotY = 0;
  final image = img.Image(width: 6, height: 1, numChannels: 4)
    ..setPixelRgba(0, 0, 255, 255, 255, 255)
    ..setPixelRgba(2, 0, 120, 60, 30, 128)
    ..setPixelRgba(3, 0, 0, 0, 0, 64);
  final raster =
      encodeWebCursor(resizeWebCursor(image, 3, 1), hotX: hotX, hotY: hotY);
  final target = html.document.querySelector('#target')!;
  target.style.cursor =
      'url("data:image/rgba;base64,${base64Encode(raster.png)}") $hotX $hotY, auto';
  target.onClick.listen((event) {
    html.document.title = 'PR 80 click ${event.screen.x},${event.screen.y}';
  });
}
