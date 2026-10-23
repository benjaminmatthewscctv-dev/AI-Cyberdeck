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
    return status ?? {'ready': true, 'endpoint': 'home.example.ui.com', 'endpoint_is_dns': true, 'port': 51820, 'me': null, 'service_installed': true, 'listening': true,
        'local_endpoint': '192.168.1.32:51820', 'lan_ok': true, 'lan_ok_checked': true};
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
      'consent': true, 'handshake_ms': 0, 'rx': 0, 'tx': 0, 'up_since_ms': 0, 'address': '', 'endpoint': '',
      'home_off': false, 'direct': true, 'direct_now': false, 'mode': null, 'lan_ok': true, 'local_fallback': false,
      'always_on': null, 'lockdown': null, 'always_on_live': false, 'always_on_seen_ms': 0, 'hotspot': <Map>[]};
  String? enrollError; bool consentGiven = true; bool atHome = false;
  final args = <String, dynamic>{};

  /// What HomeTunnel.evaluate would run: away → Away; home → Local network mode, or resting with "Turn off at home".
  void decide() {
    if (state['enabled'] != true) { state = {...state, 'up': false, 'mode': null, 'direct_now': false}; return; }
    final rest = atHome && state['auto'] == true && state['home_off'] == true && state['always_on'] != true;
    final mode = rest ? null : atHome && state['auto'] == true ? 'local' : 'away';
    final now = DateTime.now().millisecondsSinceEpoch;
    state = {...state, 'up': mode != null, 'mode': mode, 'home': atHome, 'direct_now': mode != null && state['direct'] == true,
        'handshake_ms': mode == null ? 0 : now - 12000, 'rx': mode == null ? 0 : 3355443, 'tx': mode == null ? 0 : 1153433,
        'up_since_ms': mode == null ? 0 : now - 60000};
  }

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
          state = {...state, 'enabled': true};
          decide();
          return {...state, 'ok': true};
        case 'disable': state = {...state, 'enabled': false, 'up': false, 'mode': null}; return state;
        case 'setAuto': state = {...state, 'auto': (call.arguments as Map)['on']}; decide(); return state;
        case 'setHomeOff': state = {...state, 'home_off': (call.arguments as Map)['on']}; decide(); return state;
        case 'setDirect': state = {...state, 'direct': (call.arguments as Map)['on']}; decide(); return state;
        case 'serverInfo': args['serverInfo'] = Map.of(call.arguments as Map); state = {...state, 'lan_ok': (call.arguments as Map)['lan_ok'] ?? true}; return null;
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
    expect(find.text('Away · through home'), findsOneWidget);                      // the mode line
    expect(find.text('Local devices: direct'), findsOneWidget);                    // on by default
    expect(find.textContaining('Last handshake: 12 s ago'), findsOneWidget);
    expect(find.textContaining('3.2 MB in'), findsOneWidget);
    await _reveal(t, find.text('Remove this phone'));
    expect(find.text('Remove this phone'), findsOneWidget);
  });

  testWidgets('at home in auto mode: Local network mode, straight to the home PC over Wi-Fi (the tunnel stays up)', (t) async {
    final fake = FakeTunnel()..atHome = true..install();
    await _show(t, HomeTunnelScreen(api: FakeApi()));
    await _tap(t, find.byKey(const ValueKey('tunnel-switch')));
    expect(fake.state['up'], true);
    expect(find.text('Local network mode · straight to the home PC over Wi-Fi'), findsOneWidget);
    expect(find.text('Local network mode'), findsOneWidget);                      // the status card title
    expect(find.text('Straight to the home PC over the Wi-Fi'), findsOneWidget);
  });

  testWidgets('"Turn off at home" rests the tunnel at home and the mode line says Off', (t) async {
    final fake = FakeTunnel()..atHome = true..install();
    fake.state = {...fake.state, 'enrolled': true, 'enabled': true};
    fake.decide();
    await _show(t, HomeTunnelScreen(api: FakeApi()));
    await _tap(t, find.byKey(const ValueKey('tunnel-home-off')));
    expect(fake.calls, contains('setHomeOff'));
    expect(fake.state['up'], false);
    await t.scrollUntilVisible(find.byKey(const ValueKey('tunnel-mode')), -200, scrollable: find.byType(Scrollable).first);   // back up top
    expect((t.widget(find.byKey(const ValueKey('tunnel-mode'))) as Text).data, 'Off');
    await _reveal(t, find.text('At home'));
    expect(find.text('At home'), findsOneWidget);
  });

  testWidgets('with Always-on VPN seen, "Turn off at home" still keeps Local network mode and says why', (t) async {
    final fake = FakeTunnel()..atHome = true..install();
    fake.state = {...fake.state, 'enrolled': true, 'enabled': true, 'home_off': true, 'always_on': true, 'lockdown': false, 'always_on_live': true};
    fake.decide();
    await _show(t, HomeTunnelScreen(api: FakeApi()));
    expect(fake.state['mode'], 'local');
    await _reveal(t, find.textContaining('so Local network mode is used at home instead'));
    expect(find.textContaining('so Local network mode is used at home instead'), findsOneWidget);
  });

  testWidgets('"Keep local devices direct" is on by default and goes to the phone; hotspot subnets are listed', (t) async {
    final fake = FakeTunnel()..install();
    fake.state = {...fake.state, 'enrolled': true, 'enabled': true, 'hotspot': [{'subnet': '192.168.43.0/24', 'direct': true}]};
    fake.decide();
    await _show(t, HomeTunnelScreen(api: FakeApi()));
    await _reveal(t, find.text('Hotspot devices: direct (192.168.43.0/24)'));
    expect(find.text('Hotspot devices: direct (192.168.43.0/24)'), findsOneWidget);
    expect(find.text('Local devices: direct'), findsOneWidget);
    final sw = find.descendant(of: find.byKey(const ValueKey('tunnel-direct')), matching: find.byType(Switch));
    await _reveal(t, sw);
    expect(t.widget<Switch>(sw).value, true);
    await _tap(t, find.byKey(const ValueKey('tunnel-direct')));
    expect(fake.calls, contains('setDirect'));
    expect(fake.state['direct'], false);
    expect(find.text('Local devices: direct', skipOffstage: false), findsNothing);
  });

  testWidgets('Always-on VPN card: the exact steps, and what Android said', (t) async {
    final fake = FakeTunnel()..install();
    fake.state = {...fake.state, 'enrolled': true, 'enabled': true};
    fake.decide();
    await _show(t, HomeTunnelScreen(api: FakeApi()));
    await _reveal(t, find.byKey(const ValueKey('tunnel-always-on')));
    expect(find.textContaining('Settings → Connections → More connection settings → VPN → Security Center ⚙ → Always-on VPN'), findsOneWidget);
    expect(find.textContaining('Always-on VPN, and Block connections without VPN.'), findsOneWidget);
    expect(find.textContaining('Not detected yet'), findsOneWidget);
    expect(find.byKey(const ValueKey('tunnel-lockdown-note'), skipOffstage: false), findsNothing);

    fake.state = {...fake.state, 'always_on': true, 'lockdown': true, 'always_on_live': true};
    await _show(t, HomeTunnelScreen(key: UniqueKey(), api: FakeApi()));
    await _reveal(t, find.byKey(const ValueKey('tunnel-always-on-state')));
    expect(find.text('Detected: Always-on VPN is on · Block connections without VPN is on'), findsOneWidget);
    await _reveal(t, find.byKey(const ValueKey('tunnel-lockdown-note')));
    expect(find.textContaining('Android (10 and newer) blocks apps from reaching anything outside the tunnel'), findsOneWidget);
  });

  testWidgets('the home PC\'s word on Local network mode is passed to the phone', (t) async {
    final fake = FakeTunnel()..install();
    fake.state = {...fake.state, 'enrolled': true};
    await _show(t, HomeTunnelScreen(api: FakeApi(status: {'ready': true, 'endpoint': 'home.example.ui.com', 'endpoint_is_dns': true,
        'local_endpoint': '192.168.1.32:51820', 'lan_ok': false, 'lan_ok_checked': true})));
    expect(fake.args['serverInfo'], {'local_endpoint': '192.168.1.32:51820', 'lan_ok': false});
  });

  testWidgets('turning it off while Always-on VPN is set says Android may switch it back on', (t) async {
    final fake = FakeTunnel()..install();
    fake.state = {...fake.state, 'enrolled': true, 'enabled': true, 'always_on': true, 'lockdown': false};
    fake.decide();
    Unlock.instance = FakeUnlock();
    await _show(t, HomeTunnelScreen(api: FakeApi()));
    await _tap(t, find.byKey(const ValueKey('tunnel-switch')));
    expect(fake.calls, contains('disable'));
    expect(find.textContaining('Android may switch it back on'), findsOneWidget);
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
    expect(find.text('Home protection · Away · through home'), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('tunnel-chip')));
    expect(opened, 1);
    fake..atHome = true..decide();
    await _show(t, Scaffold(body: HomeTunnelChip(key: UniqueKey(), onOpen: () {})));
    expect(find.text('Home protection · Local network mode · Local devices: direct'), findsOneWidget);
    for (final b in Brightness.values) {
      await _show(t, Scaffold(body: ProtectGrid(api: FakeApi(), messages: MessageStore(), open: (_) {}, status: ProtectStatus()..tunnel = TunnelState.fromMap(fake.state))), b: b);
      expect(find.text('Away from home'), findsOneWidget);
      await _show(t, HomeTunnelScreen(key: UniqueKey(), api: FakeApi(status: {'ready': true, 'endpoint': '203.0.113.7', 'endpoint_is_dns': false})), b: b);
      await _reveal(t, find.textContaining('it can change'));
      expect(find.textContaining('it can change'), findsOneWidget);
    }
  });
}
