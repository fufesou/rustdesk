import 'dart:io';

import 'package:flutter/gestures.dart';
import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';

void main() {
  final binding = WidgetsFlutterBinding.ensureInitialized();
  HardwareKeyboard.instance.addHandler((event) {
    if (event.logicalKey == LogicalKeyboardKey.shiftLeft ||
        event.logicalKey == LogicalKeyboardKey.shiftRight) {
      stdout.writeln(
        'probe shift ${event is! KeyUpEvent} ${event.synthesized}',
      );
    }
    return false;
  });
  runApp(
    Listener(
      behavior: HitTestBehavior.opaque,
      onPointerSignal: (event) {
        if (event is! PointerScrollEvent) return;
        final delta = event.scrollDelta;
        final shift = HardwareKeyboard.instance.isShiftPressed;
        stdout.writeln('probe wheel ${delta.dx} ${delta.dy} $shift');
      },
      child: const SizedBox.expand(),
    ),
  );
  binding.addPostFrameCallback((_) => stdout.writeln('probe ready'));
}
