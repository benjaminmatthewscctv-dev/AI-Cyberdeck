// Part 5 (CONTRACT-PART5.md, phone): Explore → Manage → Quick actions. The status checklist, Send a test alert, Restart
// Guardian (confirm sheet, then "Back in N s" while /api/health is polled) and Settings and keys (write-only inputs,
// "Restart to apply"). The node is a fake AdminApi: no network. Every screen must lay out at a phone size.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/admin_api.dart';
import 'package:security_center/admin_tab.dart';
import 'package:security_center/api.dart';
import 'package:security_center/g2/quick_actions.dart';
import 'package:security_center/theme.dart';

class FakeApi extends Api {
  FakeApi() { servers = ['http://127.0.0.1:9']; token = 'gd_test'; }
}

class FakeAdmin extends AdminApi {
  FakeAdmin({this.restartError}) : super(FakeApi()) { server = 'http://127.0.0.1:9'; cookie = 'c'; }
  final String? restartError;
  final log = <String>[];
  final healthAnswers = <bool>[];          // consumed in order; when empty, the node is up
  int healthCalls = 0;
  bool alertSent = true;
  final settings = <Map<String, dynamic>>[
    {'key': 'NTFY_URL', 'label': 'Alert server', 'help': 'Where Guardian sends push alerts.', 'set': true, 'hint': 'ntfy.sh', 'group': 'Alerts'},
    {'key': 'NTFY_TOKEN', 'label': 'Alert server key', 'help': 'Only needed for a private topic.', 'set': false, 'hint': '', 'group': 'Alerts'},
    {'key': 'UNIFI_API_KEY', 'label': 'Router key', 'help': 'Lets Guardian check the router settings.', 'set': true, 'hint': '', 'group': 'Router'},
  ];

  @override Future<void> load() async {}
  @override Future<List<Map<String, dynamic>>> quickStatus() async => [
    {'id': 'server', 'title': 'Guardian server', 'ok': true, 'detail': 'Up for 3 hours'},
    {'id': 'notifications', 'title': 'Alerts to phones', 'ok': false, 'detail': 'No test sent yet', 'action': 'test-alert'},
    {'id': 'extension', 'title': 'Browser extension', 'ok': false, 'detail': 'No browser linked in 7 days', 'action': {'id': 'link-browser', 'label': 'How to link'}},
    {'id': 'unifi', 'title': 'Router checks', 'ok': null, 'detail': 'Optional: not set up', 'action': {'id': 'settings'}},
  ];
  @override Future<List<Map<String, dynamic>>> quickSettings() async => [for (final s in settings) {...s}];
  @override Future<Map<String, dynamic>> setQuickSetting(String key, String value) async {
    log.add('set:$key:${value.isEmpty ? 'cleared' : 'len${value.length}'}');
    final i = settings.indexWhere((s) => s['key'] == key);
    settings[i] = {...settings[i], 'set': value.isNotEmpty};
    return {'ok': true, 'key': key, 'set': value.isNotEmpty, 'restart_needed': true};
  }
  @override Future<Map<String, dynamic>> quickTestAlert() async { log.add('test-alert'); return alertSent ? {'sent': true} : {'sent': false, 'error': 'No alert server is set'}; }
  @override Future<Map<String, dynamic>> quickRestart() async {
    log.add('restart');
    if (restartError != null) throw ApiError(restartError!);
    return {'restarting': true, 'back_in_s': 15};
  }
  @override Future<bool> health() async { healthCalls++; return healthAnswers.isEmpty ? true : healthAnswers.removeAt(0); }
}

Future<void> _show(WidgetTester tester, Widget child, {Brightness b = Brightness.light, double height = 915}) async {
  tester.view.physicalSize = Size(412, height) * 2;
  tester.view.devicePixelRatio = 2;
  addTearDown(tester.view.reset);
  await tester.pumpWidget(MaterialApp(debugShowCheckedModeBanner: false, theme: appTheme(b), builder: largerText, home: child));
  await tester.pump(const Duration(milliseconds: 500));
  expect(tester.takeException(), isNull);
}

void main() {
  setUp(() => SharedPreferences.setMockInitialValues({}));

  testWidgets('Manage asks for the admin sign-in first; Quick actions opens on its own', (t) async {
    final admin = FakeAdmin();
    await _show(t, Scaffold(body: AdminTab(api: admin.api)));
    // AdminTab makes its own AdminApi from prefs; this checks the entry is there and the screen opens from it
    expect(find.text('Sign in'), findsOneWidget);   // no session in empty prefs
    await _show(t, QuickActionsScreen(admin: admin));
    expect(find.text('Quick actions'), findsWidgets);
  });

  testWidgets('Manage lists Quick actions first once signed in', (t) async {
    SharedPreferences.setMockInitialValues({'admin_server': 'http://127.0.0.1:9', 'admin_cookie': 'c'});
    await _show(t, Scaffold(body: AdminTab(api: FakeApi())));
    await t.pump(const Duration(milliseconds: 200));
    expect(find.text('Quick actions'), findsOneWidget);
    expect(t.getTopLeft(find.text('Quick actions')).dy, lessThan(t.getTopLeft(find.text('Router checks')).dy));
  });

  for (final b in Brightness.values) {
    testWidgets('checklist with dots, details and actions · ${b.name}', (t) async {
      await _show(t, QuickActionsScreen(admin: FakeAdmin()), b: b);
      expect(find.text('Guardian server'), findsOneWidget);
      expect(find.text('Up for 3 hours'), findsOneWidget);
      expect(find.text('1 of 4 ready'), findsOneWidget);
      expect(find.text('How to link'), findsOneWidget);
      expect(find.text('Open settings'), findsOneWidget);
      expect(find.text('Send a test alert'), findsWidgets);
      expect(find.text('Restart Guardian'), findsOneWidget);
      expect(find.text('Settings and keys'), findsOneWidget);
    });
  }

  test('status colours and action kinds', () {
    expect(checkColor(true), Risk.ok);
    expect(checkColor(false), Risk.caution);
    expect(checkColor(null), isNull);
    expect(actionOf('test-alert').kind, 'test-alert');
    expect(actionOf({'id': 'restart'}).label, 'Restart Guardian');
    expect(actionOf({'kind': 'settings', 'label': 'Add the key'}).label, 'Add the key');
    expect(actionOf('link-browser').kind, 'link');
    expect(actionOf(null).kind, '');
    expect(actionOf('something-new').kind, '');
    // the shapes quicksetup.py sends
    expect(actionOf({'kind': 'test_alert', 'label': 'Send a test alert'}).kind, 'test-alert');
    expect(actionOf({'kind': 'settings', 'key': 'NTFY_URL', 'label': 'Add the alert address'}).label, 'Add the alert address');
    expect(actionOf({'kind': 'link_browser', 'label': 'Link this browser'}), (kind: 'link', label: 'How to link'));
    expect(actionOf({'kind': 'open', 'href': '/admin#sentinel', 'label': 'Open Sentinel'}).kind, '');
  });

  testWidgets('Send a test alert says whether it went out', (t) async {
    final admin = FakeAdmin();
    await _show(t, QuickActionsScreen(admin: admin));
    await t.tap(find.text('Send a test alert').first);
    await t.pump(const Duration(milliseconds: 300));
    expect(admin.log, ['test-alert']);
    expect(find.textContaining('Test alert sent'), findsOneWidget);
    for (var i = 0; i < 6; i++) { await t.pump(const Duration(seconds: 1)); }   // the first message goes away
    await t.pumpAndSettle();
    expect(find.textContaining('Test alert sent'), findsNothing);
    admin.alertSent = false;
    await t.tap(find.text('Send a test alert').first);
    await t.pump(const Duration(milliseconds: 300));
    expect(admin.log, ['test-alert', 'test-alert']);
    expect(find.textContaining('No alert server is set'), findsOneWidget);
    for (var i = 0; i < 6; i++) { await t.pump(const Duration(seconds: 1)); }
  });

  testWidgets('Restart: cancel sends nothing', (t) async {
    final admin = FakeAdmin();
    await _show(t, QuickActionsScreen(admin: admin));
    await t.tap(find.text('Restart Guardian'));
    await t.pumpAndSettle();
    expect(find.text('Restart Guardian?'), findsOneWidget);
    await t.tap(find.text('Cancel'));
    await t.pumpAndSettle();
    expect(admin.log, isEmpty);
  });

  testWidgets('Restart: confirm, "Back in N s", polls health until the PC answers again', (t) async {
    final admin = FakeAdmin()..healthAnswers.addAll([false, false, false]);
    await _show(t, QuickActionsScreen(admin: admin));
    await t.tap(find.text('Restart Guardian'));
    await t.pumpAndSettle();
    await t.tap(find.text('Restart now'));
    await t.pump();
    await t.pump(const Duration(milliseconds: 400));
    expect(admin.log, ['restart']);
    expect(find.text('Back in 15 s'), findsOneWidget);
    await t.pump(const Duration(seconds: 1));
    expect(find.text('Back in 14 s'), findsOneWidget);
    for (var i = 0; i < 8; i++) { await t.pump(const Duration(seconds: 1)); }
    expect(admin.healthCalls, greaterThanOrEqualTo(3));                 // asked every 2 s from 3 s on
    expect(find.text('Guardian is back'), findsOneWidget);              // up again after being down
    await t.tap(find.text('Done'));
    await t.pumpAndSettle();
    expect(find.text('Guardian is back'), findsNothing);
  });

  testWidgets('Restart: an old process still answering is not "back" until the time is up', (t) async {
    final admin = FakeAdmin();                                           // health always true
    await _show(t, Scaffold(body: Builder(builder: (c) => Center(child: FilledButton(onPressed: () => showModalBottomSheet<void>(context: c,
        builder: (_) => RestartProgress(admin: admin, backIn: 15)), child: const Text('go'))))));
    await t.tap(find.text('go'));
    await t.pump(const Duration(milliseconds: 400));
    for (var i = 0; i < 10; i++) { await t.pump(const Duration(seconds: 1)); }
    expect(find.text('Guardian is back'), findsNothing);
    for (var i = 0; i < 6; i++) { await t.pump(const Duration(seconds: 1)); }
    expect(find.text('Guardian is back'), findsOneWidget);
  });

  testWidgets('Restart: gives up calmly when the PC never answers', (t) async {
    final admin = FakeAdmin()..healthAnswers.addAll(List.filled(200, false));
    await _show(t, Scaffold(body: Builder(builder: (c) => Center(child: FilledButton(onPressed: () => showModalBottomSheet<void>(context: c,
        builder: (_) => RestartProgress(admin: admin, backIn: 15, giveUpAfter: 30)), child: const Text('go'))))));
    await t.tap(find.text('go'));
    await t.pump(const Duration(milliseconds: 400));
    for (var i = 0; i < 31; i++) { await t.pump(const Duration(seconds: 1)); }
    expect(find.text('Guardian has not answered yet'), findsOneWidget);
    final calls = admin.healthCalls;
    await t.pump(const Duration(seconds: 5));
    expect(admin.healthCalls, calls);                                    // stopped asking
  });

  testWidgets('Restart: the node refusing (not Windows) is said plainly', (t) async {
    final admin = FakeAdmin(restartError: 'Restart from here only works on the Windows PC.');
    await _show(t, QuickActionsScreen(admin: admin));
    await t.tap(find.text('Restart Guardian'));
    await t.pumpAndSettle();
    await t.tap(find.text('Restart now'));
    await t.pump(const Duration(milliseconds: 400));
    expect(find.text('Restart from here only works on the Windows PC.'), findsOneWidget);
    expect(find.textContaining('Back in'), findsNothing);
    await t.pump(const Duration(seconds: 5));
  });

  for (final b in Brightness.values) {
    testWidgets('Settings and keys: set / not set, host hint, groups · ${b.name}', (t) async {
      await _show(t, QuickSettingsScreen(admin: FakeAdmin()), b: b, height: 2400);
      expect(find.text('Alerts'), findsOneWidget);
      expect(find.text('Router'), findsOneWidget);
      expect(find.text('Set · ntfy.sh'), findsOneWidget);
      expect(find.text('Not set'), findsOneWidget);
      expect(find.text('Set'), findsOneWidget);
      expect(find.text('Restart Guardian to apply'), findsNothing);
    });
  }

  testWidgets('Settings and keys: inputs are write-only and a save asks for a restart', (t) async {
    final admin = FakeAdmin();
    await _show(t, QuickSettingsScreen(admin: admin), height: 2400);
    // every input starts empty and hidden, whatever is already set
    for (final k in ['NTFY_URL', 'NTFY_TOKEN', 'UNIFI_API_KEY']) {
      final f = t.widget<TextField>(find.byKey(ValueKey('setting-$k')));
      expect(f.controller!.text, isEmpty);
      expect(f.obscureText, isTrue);
      expect(f.enableSuggestions, isFalse);
    }
    // Save with nothing typed does nothing
    await t.tap(find.text('Save').at(1));
    await t.pump(const Duration(milliseconds: 300));
    expect(admin.log, isEmpty);

    await t.enterText(find.byKey(const ValueKey('setting-NTFY_TOKEN')), '  tk_made_up_test_value  ');
    await t.tap(find.text('Save').at(1));
    await t.pump(const Duration(milliseconds: 300));
    expect(admin.log, ['set:NTFY_TOKEN:len21']);                       // trimmed, sent once
    expect(t.widget<TextField>(find.byKey(const ValueKey('setting-NTFY_TOKEN'))).controller!.text, isEmpty);   // not kept
    expect(find.text('tk_made_up_test_value'), findsNothing);
    expect(find.text('Restart Guardian to apply'), findsOneWidget);
    expect(find.text('Not set'), findsNothing);

    // the banner's button runs the same confirm + restart
    await t.tap(find.text('Restart to apply'));
    await t.pumpAndSettle();
    expect(find.text('Restart Guardian?'), findsOneWidget);
    await t.tap(find.text('Restart now'));
    await t.pump(const Duration(milliseconds: 400));
    expect(admin.log.last, 'restart');
    for (var i = 0; i < 16; i++) { await t.pump(const Duration(seconds: 1)); }
    expect(find.text('Guardian is back'), findsOneWidget);
    await t.tap(find.text('Done'));
    await t.pumpAndSettle();
    expect(find.text('Restart Guardian to apply'), findsNothing);
  });

  testWidgets('Settings and keys: Clear asks first, then sends an empty value', (t) async {
    final admin = FakeAdmin();
    await _show(t, QuickSettingsScreen(admin: admin), height: 2400);
    await t.tap(find.text('Clear').first);
    await t.pumpAndSettle();
    expect(find.text('Clear Alert server?'), findsOneWidget);
    await t.tap(find.text('Cancel'));
    await t.pumpAndSettle();
    expect(admin.log, isEmpty);
    await t.tap(find.text('Clear').first);
    await t.pumpAndSettle();
    await t.tap(find.widgetWithText(FilledButton, 'Clear'));
    await t.pumpAndSettle();
    expect(admin.log, ['set:NTFY_URL:cleared']);
    expect(find.text('Restart Guardian to apply'), findsOneWidget);
  });
}
