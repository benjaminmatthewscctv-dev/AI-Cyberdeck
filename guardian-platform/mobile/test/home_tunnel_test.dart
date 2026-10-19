// Part 6 (CONTRACT-PART6.md, phone): Protect → "Home protection when away". The Android side
// ("securitycenter/tunnel", HomeTunnel.kt) is a fake channel and the home PC is a fake Api: no network, no VPN.
// Every screen must lay out at a phone size, light and dark.
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/api.dart';
import 'package:security_center/g2/home_tunnel.dart';
import 'package:security_center/g2/protect_grid.dart';
import 'package:security_center/g2/unlock.dart';
import 'package:security_center/messages.dart';
import 'package:security_center/theme.dart';

class FakeApi extends Api {
  FakeApi({this.status, this.statusError, this.removeFails = false}) { servers = ['https://guardian.home.example']; token = 'gd_test'; }
  Map<String, dynamic>? status; final String? statusError; final bool removeFails;
  final log = <String>[];
  @override Future<Map<String, dynamic>> tunnelStatus() async {
    if (statusError != null) throw ApiError(statusError!);
    return status ?? {'ready': true, 'endpoint': 'home.example.ui.com', 'endpoint_is_dns': true, 'port': 51820, 'me': null, 'service_installed': true, 'listening': true};
  }
  @override Future<void> tunnelRemove() async { log.add('remove'); if (removeFails) throw ApiError('Security Center did not answer.'); }
}

class FakeUnlock implements Unlock {
  FakeUnlock({this.answer = true});
  bool answer; int asked = 0; String? lastReason;
  @override Future<bool> confirm(BuildContext context, String reason) async { asked++; lastReason = reason; return answer; }
}

/// The fake Android side: a little state machine with the same replies as HomeTunnel.kt.
class FakeTunnel {
  final calls = <String>[];
  Map<String, dynamic> state = {'available': true, 'enrolled': false, 'enabled': false, 'auto': true, 'up': false, 'home': null, 'paused': null,
      'consent': true, 'handshake_ms': 0, 'rx': 0, 'tx': 0, 'up_since_ms': 0, 'address': '', 'endpoint': ''};
  String? enrollError; bool consentGiven = true; bool atHome = false;

  void install() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(HomeTunnel.channel, (call) async {
      calls.add(call.method);
      switch (call.method) {
        case 'status': return state;
        case 'enroll':
          if (enrollError != null) return {'ok': false, 'error': enrollError};
          state = {...state, 'enrolled': true, 'address': '10.66.66.2/32', 'endpoint': 'home.example.ui.com:51820'};
          return {'ok': true};
        case 'enable':
          if (!consentGiven) return {'ok': false, 'error': 'consent'};
          final now = DateTime.now().millisecondsSinceEpoch;
          state = {...state, 'enabled': true, 'up': !atHome, 'home': atHome, 'handshake_ms': atHome ? 0 : now - 12000,
              'rx': atHome ? 0 : 3355443, 'tx': atHome ? 0 : 1153433, 'up_since_ms': atHome ? 0 : now - 60000};
          return {...state, 'ok': true};
        case 'disable': state = {...state, 'enabled': false, 'up': false}; return state;
        case 'setAuto': state = {...state, 'auto': (call.arguments as Map)['on']}; return state;
        case 'forget': state = {...state, 'enrolled': false, 'enabled': false, 'up': false, 'address': '', 'endpoint': ''}; return {'ok': true};
        case 'openVpnSettings': return null;
      }
      return null;
    });
    addTearDown(() => TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(HomeTunnel.channel, null));
  }
}

Future<void> _show(WidgetTester tester, Widget child, {Brightness b = Brightness.light}) async {
  tester.view.physicalSize = const Size(412, 915) * 2;
  tester.view.devicePixelRatio = 2;
  addTearDown(tester.view.reset);
  await tester.pumpWidget(MaterialApp(debugShowCheckedModeBanner: false, theme: appTheme(b), builder: largerText, home: child));
  await tester.pump(const Duration(milliseconds: 300));
  await tester.pump(const Duration(milliseconds: 300));
  expect(tester.takeException(), isNull);
}

Future<void> _reveal(WidgetTester t, Finder f) async {
  if (f.evaluate().isEmpty) await t.scrollUntilVisible(f, 200, scrollable: find.byType(Scrollable).first);
}

Future<void> _tap(WidgetTester t, Finder f) async {
  await _reveal(t, f);
  await t.ensureVisible(f);
  await t.pump();
  await t.tap(f);
  await t.pump(const Duration(milliseconds: 300));
  await t.pump(const Duration(milliseconds: 300));
}

void main() {
  setUp(() => SharedPreferences.setMockInitialValues({}));

  testWidgets('first switch-on enrols this phone, asks Android, and shows "Connected through home"', (t) async {
    final fake = FakeTunnel()..install();
    await _show(t, HomeTunnelScreen(api: FakeApi()));
    expect(find.text('Home protection when away'), findsOneWidget);
    expect(find.text('Remove this phone', skipOffstage: false), findsNothing);   // nothing to remove before it is set up
    await _tap(t, find.byKey(const ValueKey('tunnel-switch')));
    expect(fake.calls, containsAllInOrder(['enroll', 'enable']));
    expect(find.text('Connected through home'), findsOneWidget);
    expect(find.textContaining('Last handshake: 12 s ago'), findsOneWidget);
    expect(find.textContaining('3.2 MB in'), findsOneWidget);
    await _reveal(t, find.text('Remove this phone'));
    expect(find.text('Remove this phone'), findsOneWidget);
  });

  testWidgets('at home in auto mode the tunnel rests and says so', (t) async {
    final fake = FakeTunnel()..atHome = true..install();
    await _show(t, HomeTunnelScreen(api: FakeApi()));
    await _tap(t, find.byKey(const ValueKey('tunnel-switch')));
    expect(fake.calls.last, 'status');
    expect(find.text('At home'), findsOneWidget);
  });

  testWidgets('an enrol error from the home PC is shown in its own words and nothing switches on', (t) async {
    final fake = FakeTunnel()..enrollError = 'Guardian at home did not answer. Try again when this phone can reach it.'..install();
    await _show(t, HomeTunnelScreen(api: FakeApi()));
    await _tap(t, find.byKey(const ValueKey('tunnel-switch')));
    expect(fake.calls, isNot(contains('enable')));
    expect(find.textContaining('did not answer'), findsOneWidget);
  });

  testWidgets('declining Android\'s VPN request leaves it off with one plain next step', (t) async {
    final fake = FakeTunnel()..consentGiven = false..install();
    await _show(t, HomeTunnelScreen(api: FakeApi()));
    await _tap(t, find.byKey(const ValueKey('tunnel-switch')));
    expect(fake.state['enabled'], false);
    expect(find.textContaining('Android needs your OK'), findsOneWidget);
  });

  testWidgets('turning it OFF needs the fingerprint; a failed check leaves it on', (t) async {
    final fake = FakeTunnel()..install();
    fake.state = {...fake.state, 'enrolled': true, 'enabled': true, 'up': true, 'handshake_ms': DateTime.now().millisecondsSinceEpoch - 5000};
    final unlock = FakeUnlock(answer: false);
    Unlock.instance = unlock;
    await _show(t, HomeTunnelScreen(api: FakeApi()));
    await _tap(t, find.byKey(const ValueKey('tunnel-switch')));
    expect(unlock.asked, 1);
    expect(fake.calls, isNot(contains('disable')));
    expect(find.text('Connected through home'), findsOneWidget);
    unlock.answer = true;
    await _tap(t, find.byKey(const ValueKey('tunnel-switch')));
    expect(unlock.asked, 2);
    expect(fake.calls, contains('disable'));
    expect(fake.state['enabled'], false);
  });

  testWidgets('Auto mode switch goes to the phone', (t) async {
    final fake = FakeTunnel()..install();
    fake.state = {...fake.state, 'enrolled': true};
    await _show(t, HomeTunnelScreen(api: FakeApi()));
    await _tap(t, find.byKey(const ValueKey('tunnel-auto')));
    expect(fake.calls, contains('setAuto'));
    expect(fake.state['auto'], false);
  });

  testWidgets('the home PC not being ready shows the step in plain words and blocks the switch', (t) async {
    final fake = FakeTunnel()..install();
    await _show(t, HomeTunnelScreen(api: FakeApi(status: {'ready': false, 'reason': 'WireGuard is not installed on the home PC', 'service_installed': false, 'listening': false})));
    expect(find.textContaining("WireGuard isn't on the home PC yet"), findsOneWidget);
    expect(find.textContaining('setup-tunnel.ps1'), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('tunnel-switch')));
    expect(fake.calls, isNot(contains('enroll')));
  });

  testWidgets('a router step does not block: the phone can switch on and wait for it', (t) async {
    final fake = FakeTunnel()..install();
    await _show(t, HomeTunnelScreen(api: FakeApi(status: {'ready': false, 'reason': 'router port not forwarded (handshake never seen)', 'service_installed': true, 'listening': true})));
    expect(find.textContaining("The router isn't letting the tunnel in yet"), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('tunnel-switch')));
    expect(fake.calls, containsAllInOrder(['enroll', 'enable']));
  });

  testWidgets('Remove this phone: fingerprint, tunnel down, the home PC forgets it, then the phone forgets its key', (t) async {
    final fake = FakeTunnel()..install();
    fake.state = {...fake.state, 'enrolled': true, 'enabled': true, 'up': true};
    final unlock = FakeUnlock(); Unlock.instance = unlock;
    final api = FakeApi();
    await _show(t, HomeTunnelScreen(api: api));
    await _tap(t, find.byKey(const ValueKey('tunnel-remove')));
    await _tap(t, find.widgetWithText(FilledButton, 'Remove'));
    expect(unlock.asked, 1);
    expect(fake.calls, containsAllInOrder(['disable', 'forget']));
    expect(api.log, ['remove']);
    expect(fake.state['enrolled'], false);
    expect(find.textContaining('Removed from this phone and from the home PC'), findsOneWidget);
  });

  testWidgets('no native side (iOS): says it is an Android feature, no crash', (t) async {
    final m = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    m.setMockMethodCallHandler(HomeTunnel.channel, (call) async => throw MissingPluginException());
    addTearDown(() => m.setMockMethodCallHandler(HomeTunnel.channel, null));
    await _show(t, HomeTunnelScreen(api: FakeApi()));
    expect(find.text('Available on Android phones'), findsOneWidget);
  });

  testWidgets('plain words for every server reason', (t) async {
    expect(tunnelSetupStep({'ready': true}), isNull);
    expect(tunnelSetupStep({'ready': false, 'reason': 'setup script not run', 'service_installed': false})!.blocking, true);
    expect(tunnelSetupStep({'ready': false, 'reason': 'no home address set'})!.title, contains("home's internet address"));
    expect(tunnelSetupStep({'ready': false, 'reason': 'router port not forwarded (handshake never seen)'})!.blocking, false);
    expect(tunnelSetupStep({'ready': false, 'reason': 'something new'})!.body, 'something new');
    expect(bytesWords(512), '512 B');
    expect(bytesWords(3355443), '3.2 MB');
  });

  testWidgets('Today chip shows only while it is on; Protect has the tile; phone size, light and dark', (t) async {
    final fake = FakeTunnel()..install();
    await _show(t, Scaffold(body: HomeTunnelChip(onOpen: () {})));
    expect(find.byKey(const ValueKey('tunnel-chip')), findsNothing);
    fake.state = {...fake.state, 'enrolled': true, 'enabled': true, 'up': true, 'handshake_ms': DateTime.now().millisecondsSinceEpoch - 3000};
    var opened = 0;
    await _show(t, Scaffold(body: HomeTunnelChip(key: UniqueKey(), onOpen: () => opened++)));
    expect(find.text('Home protection when away · Connected through home'), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('tunnel-chip')));
    expect(opened, 1);
    for (final b in Brightness.values) {
      await _show(t, Scaffold(body: ProtectGrid(api: FakeApi(), messages: MessageStore(), open: (_) {}, status: ProtectStatus()..tunnel = TunnelState.fromMap(fake.state))), b: b);
      expect(find.text('Away from home'), findsOneWidget);
      await _show(t, HomeTunnelScreen(key: UniqueKey(), api: FakeApi(status: {'ready': true, 'endpoint': '203.0.113.7', 'endpoint_is_dns': false})), b: b);
      expect(find.textContaining('it can change'), findsOneWidget);
    }
  });
}
