import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/common/widgets/remote_input.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/models/input_model.dart';
import 'package:flutter_hbb/models/state_model.dart';
import 'package:flutter_test/flutter_test.dart';

import 'macos_16869.dart';

class ControllerFocus {
  final WidgetTester tester;
  final remote = FocusNode();
  final local = FocusNode();

  ControllerFocus(this.tester);

  Future<void> focus(FocusNode node) async {
    node.requestFocus();
    await tester.pump();
    expect(node.hasPrimaryFocus, isTrue);
  }

  Future<void> run(Observer observer) async {
    expect(suite, 'focus');
    await setMode(kKeyMapMode);
    await stateGlobal.setInputSource(gFFI.sessionId, 'Input source 2');
    expect(isInputSourceFlutter, isTrue);
    try {
      await tester.pumpWidget(Stack(
        textDirection: TextDirection.ltr,
        children: [
          RawKeyFocusScope(
            focusNode: remote,
            inputModel: gFFI.inputModel,
            onFocusChange: gFFI.inputModel.enterOrLeave,
            child: const SizedBox(),
          ),
          Focus(focusNode: local, child: const SizedBox()),
        ],
      ));
      await focus(remote);
      final blurred = await loseFocus(observer);
      // Release Shift over the local widget only after sampling the host.
      await tester.sendKeyUpEvent(LogicalKeyboardKey.shiftLeft);
      await focus(remote);
      await verifyRefocus(observer, blurred);
      record('Stale HID state after release: ${observer.stuck}');
      expect(observer.stuck, isEmpty);
    } finally {
      await tester.pumpWidget(const SizedBox());
      remote.dispose();
      local.dispose();
    }
  }

  Future<Map<String, dynamic>> loseFocus(Observer observer) async {
    await mouse(-pointerOffset);
    final start = await observer.observeWindow();
    expect(start['hid'], '');
    expect(start['session'], '');
    await tester.sendKeyDownEvent(LogicalKeyboardKey.shiftLeft);
    await observer.heldModifier('Controller Shift down', 'Shift');
    await mouse(pointerOffset);
    final held = await observer.read('Shift held before controller blur');
    expect(held['x'], greaterThan(start['x'] as int));
    expect(held['hid'], 'Shift');
    expect(held['hidKeys'], 'Shift');
    expect(held['session'], 'Shift');
    expect(held['sessionKeys'], 'Shift');
    await focus(local);
    await Future<void>.delayed(settle);
    expect(HardwareKeyboard.instance.isShiftPressed, isTrue);
    final blurred =
        await observer.read('Controller blurred with Shift still down');
    observer.checkStationary(held, blurred);
    observer.checkUp('Controller blur', blurred);
    return blurred;
  }

  Future<void> verifyRefocus(
      Observer observer, Map<String, dynamic> blurred) async {
    final ready = await observer.observeWindow();
    observer.checkStationary(blurred, ready);
    await tester.sendKeyEvent(LogicalKeyboardKey.keyG);
    await Future<void>.delayed(settle);
    final typed = await observer.read('Plain g after controller refocus');
    expect(typed['deliveries'], ['g', 'G up']);
    expect(typed['g'], false);
    observer.checkUp('Typing after controller refocus', typed);
    await gFFI.inputModel.sendMouse('down', MouseButtons.left);
    await gFFI.inputModel.sendMouse('up', MouseButtons.left);
    await Future<void>.delayed(settle);
    final after = await observer.read('Plain click after controller refocus');
    observer.checkStationary(ready, after);
    expect(after['deliveries'], ['g', 'G up', 'left down', 'left up']);
    expect(after['leftDown'], false);
    observer.checkUp('Controller refocus', after);
  }
}

void main() {
  macRunnerWidgetTest(
    'macOS releases Shift on controller focus loss without disconnecting',
    (tester) => exerciseSession(ControllerFocus(tester).run),
  );
}
