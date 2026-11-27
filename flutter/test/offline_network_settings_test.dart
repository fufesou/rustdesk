import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_hbb/common.dart'
    show ColorThemeExtension, gFFI, globalKey, initGlobalFFI, isTest;
import 'package:flutter_hbb/common/widgets/dialog.dart';
import 'package:flutter_hbb/consts.dart' show kOptionDisableUnlockPin;
import 'package:flutter_hbb/desktop/pages/desktop_setting_page.dart'
    show UnixUnlockPinCheckbox;
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

class _SettingsBinding extends Fake implements RustdeskImpl {
  String unlockMethod = 'offline';
  bool approved = false;
  bool securityApproved = false;
  bool pinDisabled = false;
  String storedPin = '4321';

  @override
  String mainGetBuildinOption({required String key, dynamic hint}) =>
      key == kOptionDisableUnlockPin && pinDisabled ? 'Y' : '';

  @override
  String mainGetLocalOption({required String key, dynamic hint}) => '';
  @override
  String getLocalFlutterOption({required String k, dynamic hint}) => '';
  @override
  bool isDisableAb({dynamic hint}) => true;
  @override
  bool isDisableGroupPanel({dynamic hint}) => true;

  @override
  int mainMaxEncryptLen({dynamic hint}) => 128;

  @override
  String mainSetUnlockPin({required String pin, dynamic hint}) {
    storedPin = pin;
    return '';
  }

  @override
  bool mainIsInstalled({dynamic hint}) => true;

  @override
  String translate(
          {required String name, required String locale, dynamic hint}) =>
      name;

  @override
  Future<String> mainGetCommon({required String key, dynamic hint}) async {
    if (key == 'unix-unlock-pin:unlock-method') return unlockMethod;
    if (key == 'unix-unlock-pin:configured') {
      return storedPin.isNotEmpty.toString();
    }
    if (key == 'unix-unlock-pin:admin') return securityApproved.toString();
    throw StateError('Unexpected request: $key');
  }

  @override
  Future<bool> mainCheckSuperUserPermission({dynamic hint}) async => approved;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  if (Platform.isMacOS) {
    setUp(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(const MethodChannel('window_manager'),
              (call) async => call.method == 'isMinimized' ? false : null);
    });
  }

  test('Network approval does not unlock a locked Security page', () async {
    final binding = _SettingsBinding()
      ..unlockMethod = 'admin'
      ..approved = true
      ..securityApproved = false;
    platformFFI.setBindingForTesting(binding);

    expect(await authorizeUnixSettings(networkSettings: true), isTrue);
    expect(await authorizeUnixSettings(), isFalse);
    binding.securityApproved = true;
    expect(await authorizeUnixSettings(), isTrue);
    binding.securityApproved = false;
    binding.pinDisabled = true;
    expect(await authorizeUnixSettings(), isFalse);
  }, skip: !(Platform.isLinux || Platform.isMacOS));

  testWidgets(
      'offline Security and Network settings require administrator approval',
      (tester) async {
    final binding = _SettingsBinding();
    platformFFI.setBindingForTesting(binding);
    await tester.pumpWidget(MaterialApp(
      navigatorKey: globalKey,
      theme: ThemeData(extensions: [ColorThemeExtension.light]),
      home: const SizedBox(),
    ));

    expect(await authorizeUnixSettings(networkSettings: true), isFalse);
    expect(await authorizeUnixSettings(), isFalse);
    binding.approved = true;
    expect(await authorizeUnixSettings(networkSettings: true), isTrue);
    expect(await authorizeUnixSettings(), isTrue);
    await tester.pump();
    expect(find.text('Service is not running'), findsNothing);

    binding.pinDisabled = true;
    expect(await authorizeUnixSettings(), isTrue);
    binding.approved = false;
    expect(await authorizeUnixSettings(), isFalse);
  }, skip: !(Platform.isLinux || Platform.isMacOS));

  Future<void> pumpPinDialog(WidgetTester tester, _SettingsBinding binding,
      {Widget? body}) async {
    platformFFI.setBindingForTesting(binding);
    isTest = true;
    await initGlobalFFI();
    await tester.pumpWidget(MaterialApp(
      navigatorKey: globalKey,
      theme: ThemeData(extensions: [ColorThemeExtension.light]),
      home: Scaffold(body: body),
    ));
    addTearDown(gFFI.dialogManager.dismissAll);
  }

  testWidgets('macOS Security unlock requires admin approval without a daemon',
      (tester) async {
    final binding = _SettingsBinding()
      ..unlockMethod = 'local-admin'
      ..approved = true;
    await pumpPinDialog(tester, binding);

    expect(await authorizeUnixSettings(), isTrue);
    binding.approved = false;
    expect(await authorizeUnixSettings(), isFalse);
    await tester.pump();
    expect(find.text('Service is not running'), findsNothing);
  }, skip: !Platform.isMacOS);

  testWidgets('Unlock with PIN reflects setting and removing a PIN',
      (tester) async {
    final binding = _SettingsBinding()..storedPin = '';
    await pumpPinDialog(tester, binding,
        body: UnixUnlockPinCheckbox(enabled: true, onUnlockRequired: () {}));
    await tester.pumpAndSettle();
    bool? checked() => tester.widget<Checkbox>(find.byType(Checkbox)).value;
    expect(checked(), isFalse);

    await tester.tap(find.text('Unlock with PIN'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField).first, '4321');
    await tester.enterText(find.byType(TextField).last, '4321');
    await tester.tap(find.text('OK'));
    await tester.pumpAndSettle();
    expect(checked(), isTrue);

    await tester.tap(find.byType(Checkbox));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Remove'));
    await tester.pumpAndSettle();
    expect(checked(), isFalse);
  });

  testWidgets('settings authorization displays the service error',
      (tester) async {
    final binding = _SettingsBinding()
      ..unlockMethod = 'error:Authentication Required';
    await pumpPinDialog(tester, binding);
    expect(await authorizeUnixSettings(), isFalse);
    await tester.pump();
    expect(find.text('Authentication Required'), findsOneWidget);
    await tester.pump(const Duration(seconds: 3));
  });

  testWidgets('only Remove clears an installed Unix PIN', (tester) async {
    final binding = _SettingsBinding();
    await pumpPinDialog(tester, binding);
    changeUnlockPinDialog(null);
    await tester.pumpAndSettle();
    await tester.tap(find.text('OK'));
    await tester.pumpAndSettle();
    expect(binding.storedPin, '4321');

    changeUnlockPinDialog(null);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Remove'));
    await tester.pumpAndSettle();
    expect(binding.storedPin, isEmpty);

    changeUnlockPinDialog(null);
    await tester.pumpAndSettle();
    expect(find.text('Remove'), findsOneWidget);
    await tester.tap(find.text('Cancel'));
    await tester.pumpAndSettle();
  });

  testWidgets('cancel ignores a pending PIN verification', (tester) async {
    await pumpPinDialog(tester, _SettingsBinding());
    final verification = Completer<bool>();
    var verificationCalls = 0;
    final accepted = checkUnlockPinDialog((_) {
      verificationCalls++;
      return verification.future;
    });
    await tester.pumpAndSettle();
    await tester.tap(find.text('OK'));
    expect(verificationCalls, 1);
    await tester.tap(find.text('Cancel'));
    await tester.pumpAndSettle();
    expect(await accepted, isFalse);

    verification.complete(false);
    await tester.pump();
    expect(tester.takeException(), isNull);
  });
}
