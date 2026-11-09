// Part 9 / P3 "Production readiness" check. Every main screen is pumped the way the oldest, least-sighted person in
// the family would see it: the largest Android text size (200%), on a small phone, in light and in dark. Each screen
// is scrolled top to bottom and must lay out with no overflow or build error, show no test-only or developer words,
// give every tappable thing a name and a 48dp target, and stand still when "reduce motion" is on. The node is faked:
// nothing touches the network.
import 'dart:async';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:package_info_plus/package_info_plus.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/api.dart';
import 'package:security_center/caller_id.dart';
import 'package:security_center/calls.dart';
import 'package:security_center/circle.dart';
import 'package:security_center/g2/ambient_pulse_shield.dart';
import 'package:security_center/g2/family.dart';
import 'package:security_center/g2/first_run.dart';
import 'package:security_center/g2/identity.dart';
import 'package:security_center/g2/intervention_card.dart';
import 'package:security_center/g2/levels.dart';
import 'package:security_center/g2/money_hub.dart';
import 'package:security_center/g2/money_model.dart';
import 'package:security_center/g2/protect_grid.dart';
import 'package:security_center/g2/shell.dart';
import 'package:security_center/g2/today.dart';
import 'package:security_center/g2/ui.dart';
import 'package:security_center/g2/unlock.dart';
import 'package:security_center/messages.dart';
import 'package:security_center/settings_tab.dart';
import 'package:security_center/theme.dart';
import 'package:security_center/updater.dart';

final _now = DateTime.now().millisecondsSinceEpoch / 1000;

/// The home node, faked. [offline] makes every faked call fail the way a switched-off PC does.
class FakeApi extends Api {
  final bool offline;
  FakeApi({this.offline = false, bool linked = true}) {
    if (linked) { servers = ['https://guardian.home.example']; token = 'gd_test'; }
  }
  Future<Map<String, dynamic>> _r(Map<String, dynamic> v) async {
    if (offline) throw ApiError('Security Center did not answer.');
    return v;
  }

  @override Future<Map<String, dynamic>> circle() => _r(_view());
  @override Future<Map<String, dynamic>> dashboard() => _r({'node': 'home-pc', 'recent': []});
  @override Future<Map<String, dynamic>> members() => _r({'members': []});
  @override Future<Map<String, dynamic>> caregiverLog() => _r({'log': []});
  @override Future<Map<String, dynamic>> assuranceCard() => _r({'verdict': 'CERTIFIED', 'checked_at': _now - 600, 'checks': [for (var i = 1; i <= 6; i++) {'id': 'C$i', 'ok': true}]});
  @override Future<Map<String, dynamic>> payStatus() => _r({'armed_until': null});
  @override Future<Map<String, dynamic>> safewordStatus() => _r({'set': true});
  @override Future<Map<String, dynamic>> accountHealth() => _r({'status': 'amber', 'checklist': []});
  @override Future<Map<String, dynamic>> computers() => _r({'computers': []});
  @override Future<Map<String, dynamic>> devices() => _r({'devices': [{'ip': '192.168.1.40', 'label': 'Living room TV', 'light': 'amber'}]});
  @override Future<Map<String, dynamic>> trailStatus() => _r({'configured': true, 'aliases': 3});
  @override Future<Map<String, dynamic>> scamwatchLookalikes() => _r({'lookalikes': [{'status': 'blocked'}]});
  @override Future<Map<String, dynamic>> tunnelStatus() => _r({'enabled': false});
  @override Future<Map<String, dynamic>> exposure({String? member, String? presence}) => _r({'identifiers': [], 'findings': []});
  @override Future<Map<String, dynamic>> identitySummary() => _r({'score': 62, 'parts': [
    {'id': 'vault', 'label': 'Identity vault filled in', 'done': true}, {'id': 'freezes', 'label': 'Credit frozen', 'done': false, 'detail': '1 of 6 frozen'}],
    'step_up_enrolled': true, 'freezes': {'frozen': 1, 'total': 6}});
  @override Future<Map<String, dynamic>> identityKeys() => _r({'keys': []});
  @override Future<Map<String, dynamic>> identitySettings() => _r({'let_family_check': true, 'enrolled': true});
  @override Future<Map<String, dynamic>> shieldCatalog() => _r({'excluded': []});
  @override Future<Map<String, dynamic>> kidsProfile() => _r({'child': false});
  @override Future<Map<String, dynamic>> drillConsent(bool on) => _r({'ok': true});
  @override Future<Map<String, dynamic>> purchasesPending() => _r({'pending': [
    _p('r1', 'Riverside Electronics', 649, 'confirm', 'pending', 'shopping', reasons: ['Over your \$500 limit for a single purchase', 'First time at this shop']),
    _p('r3', 'Gift card kiosk, Corner Pharmacy', 500, 'family', 'pending', 'gift_cards', member: 'Grandma Rose', reasons: ['Gift cards are how most scammers ask to be paid'])]});
  @override Future<Map<String, dynamic>> purchases({String? member, int days = 30, int limit = 100}) => _r({'purchases': [
    _p('h1', 'Corner Grocery', 42.18, 'notify', 'approved', 'groceries', ago: 7200),
    _p('h3', 'secure-parcel-fees.example', 3.99, 'block', 'declined', 'other', ago: 30000, reasons: ['This site copies a delivery company'])]});
  @override Future<Map<String, dynamic>> purchasePolicy({String? member}) => _r({'member_type': 'adult', 'auto_under': 100, 'confirm_over': 500, 'family_over': 2500});
  @override Future<Map<String, dynamic>> budget({String? member}) => _r({'month': '2026-11', 'total': {'limit': 1860, 'spent': 1478.5}, 'envelopes': [
    {'category': 'groceries', 'limit': 500, 'spent': 410.2}, {'category': 'dining', 'limit': 200, 'spent': 182}, {'category': 'shopping', 'limit': 500, 'spent': 612}]});
  @override Future<Map<String, dynamic>> budgetInsights({String? member}) => _r({});
  @override Future<Map<String, dynamic>> cards() => _r({'cards': [{'id': 'c1', 'label': 'Everyday', 'last4': '4821', 'controls': {'per_txn_max': 300}}]});
  @override Future<Map<String, dynamic>> agents() => _r({'agents': []});
  @override Future<Map<String, dynamic>> advisorInsights({String? member}) => _r({
    'briefing': 'Groceries is at 82% with 13 days to go. Dining is nearly used up, so a dinner out this week will ask for a quick OK.',
    'insights': ['You have paid StreamFlix and two other video services this month: about \$41 together.']});
}

Map<String, dynamic> _p(String id, String merchant, num amount, String level, String status, String category,
    {num ago = 300, List<String> reasons = const [], String? member}) => {
  'request_id': id, 'merchant': {'name': merchant}, 'amount': amount, 'currency': 'USD', 'level': level, 'decision': status, 'category': category,
  'ts': _now - ago, 'reasons': reasons, if (member != null) 'member_label': member, 'actor': {'kind': 'human', 'name': member ?? 'Sarah'},
  if (status == 'pending') 'expires_at': _now + 1200,
};

Map<String, dynamic> _view() => {
  'me': {'id': 1, 'name': "Sarah's phone", 'role': 'owner'},
  'members': [
    {'id': 1, 'name': "Sarah's phone", 'role': 'owner', 'last_seen': _now - 30, 'you': true},
    {'id': 2, 'name': 'Grandma Rose', 'role': 'owner', 'last_seen': _now - 400},
    {'id': 3, 'name': 'Daniel Carter', 'role': 'verifier', 'last_seen': _now - 5000},
  ],
  'requests': [
    {'id': 'a', 'ts': _now - 120, 'from': 'Grandma Rose', 'from_you': false, 'kind': 'call', 'summary': 'Asking for gift cards, told to keep it secret', 'score': 90, 'alert': true, 'status': 'open'},
    {'id': 'q', 'ts': _now - 700, 'from': 'Grandma Rose', 'from_you': false, 'kind': 'message', 'summary': 'A text says my parcel is held. Is this real?', 'score': 0, 'alert': false, 'status': 'open'},
  ],
  'holds': [], 'holds_waiting': 0,
};

CircleModel _circle(Api api) => CircleModel(api)
  ..view = _view()
  ..dash = {'node': 'home-pc', 'recent': [{'ts': _now - 3600 * 3, 'device': "Grandma Rose's iPad", 'label': 'Fake sign-in page', 'status': 'blocked'}]}
  ..profiles = [
    {'device': "Sarah's phone", 'label': 'Sarah', 'type': 'adult', 'you': true},
    {'device': 'Grandma Rose', 'label': 'Grandma Rose', 'type': 'elder'},
    {'device': 'Daniel Carter', 'label': 'Daniel', 'type': 'adult'},
  ]
  ..coverage = [{'device': "Sarah's phone", 'percent': 100}, {'device': 'Grandma Rose', 'percent': 91}]
  ..updated = DateTime.now();

Future<MoneyModel> _money(WidgetTester t, Api api) async {
  final m = MoneyModel(api);
  await t.runAsync(() => m.refresh());
  return m;
}

CallStore _calls() => CallStore()..calls = [
  SuspectCall(id: '1', number: '+1 256 555 0100', at: DateTime.now().millisecondsSinceEpoch - 3600000 * 4, action: 'reject', category: 'scam'),
  SuspectCall(id: '2', number: '+1 334 555 0142', at: DateTime.now().millisecondsSinceEpoch - 3600000 * 26, action: 'allow', category: 'unknown',
      durationSec: 184, durationFromLog: true, transcript: ['this is the irs'], score: 80, cues: ['Claims to be a government agency']),
];

MessageStore _messages() => MessageStore()..enabled = true
  ..apps = [ConnectedApp('com.google.android.apps.messaging', 'Messages', true, true), ConnectedApp('com.whatsapp', 'WhatsApp', true, true)]
  ..messages = [FlaggedMessage(id: 'm1', app: 'Messages', pkg: 'com.google.android.apps.messaging', at: DateTime.now().millisecondsSinceEpoch - 3600000 * 6,
      score: 85, link: 'block', host: 'usps-redelivery.example', cues: ['Pressure to act right now'], evidence: [], advice: 'Do not use the link.')];

class _FakeUnlock implements Unlock {
  @override Future<bool> confirm(BuildContext context, String reason) async => true;
}

/// Words that must never reach a person in a production build.
final _forbidden = RegExp(r'\bTODO\b|lorem|ipsum|placeholder|testing[- ]phase|\bdebug\b|developer|sandbox|Guardian 2\b|Exception|Error:|StackTrace|null\b|undefined|NaN',
    caseSensitive: false);

const _small = Size(360, 780);     // a small phone; everything larger has more room

/// Everything wrong on the screen under test, collected so one run lists every problem, not just the first.
final _problems = <String>{};

void _collectErrors() {
  final keep = FlutterError.onError;
  FlutterError.onError = (d) {
    final s = d.toString();
    final where = RegExp(r'(\w+):file:///[^\s]*/(lib/[^\s]+)').firstMatch(s);
    if (d.exception is! TestFailure) _problems.add('${d.exceptionAsString().split('\n').first} at ${where == null ? '?' : '${where.group(1)} ${where.group(2)}'}');
    keep?.call(d);                                 // the test binding still sees it (and fails a test that does not look)
  };
  addTearDown(() => FlutterError.onError = keep);
}

void _expectClean(String what) {
  final list = _problems.toList()..sort();
  expect(list, isEmpty, reason: '$what:\n  ${list.join('\n  ')}');
}

/// Pump [child] the way the app does (theme + [largerText]) with the system text size at [scale].
Future<void> _pump(WidgetTester t, Widget child, {required Brightness b, double scale = 2.0, Size size = _small, bool reduceMotion = false}) async {
  t.view.physicalSize = size * 2;
  t.view.devicePixelRatio = 2;
  t.platformDispatcher.textScaleFactorTestValue = scale;
  t.platformDispatcher.accessibilityFeaturesTestValue = FakeAccessibilityFeatures(disableAnimations: reduceMotion);
  addTearDown(t.view.reset);
  addTearDown(t.platformDispatcher.clearTextScaleFactorTestValue);
  addTearDown(t.platformDispatcher.clearAccessibilityFeaturesTestValue);
  _collectErrors();
  await t.pumpWidget(MaterialApp(key: UniqueKey(), debugShowCheckedModeBanner: false, theme: appTheme(Brightness.light), darkTheme: appTheme(Brightness.dark),
      themeMode: b == Brightness.dark ? ThemeMode.dark : ThemeMode.light, builder: largerText, home: child));
  for (var i = 0; i < 6; i++) { await t.pump(const Duration(milliseconds: 200)); }
}

/// No overflow or build error, and nothing a person should not read, on every part of every scrollable.
Future<void> _walk(WidgetTester t, String what) async {
  await t.pump();                                  // let a finished page transition drop the old page
  await t.pump(const Duration(milliseconds: 50));
  _clean(t, what);
  // The page body: the first vertical scrollable (found again each step, in case the page rebuilt it).
  ScrollableState? body() {
    for (final e in find.byType(Scrollable).evaluate()) {
      final st = (e as StatefulElement).state as ScrollableState;
      if (st.mounted && st.position.axis == Axis.vertical) return st;
    }
    return null;
  }
  for (var i = 0; i < 40; i++) {
    final st = body();
    if (st == null || st.position.pixels >= st.position.maxScrollExtent) break;
    st.position.jumpTo((st.position.pixels + 500).clamp(0, st.position.maxScrollExtent).toDouble());
    await t.pump(const Duration(milliseconds: 100));
    _clean(t, '$what (scrolled)');
  }
  body()?.position.jumpTo(0);
  await t.pump(const Duration(milliseconds: 100));
  _expectClean(what);
}

void _clean(WidgetTester t, String what) {
  t.takeException();                             // already listed above, with where it came from
  for (final w in t.widgetList<Text>(find.byType(Text))) {
    final s = w.data ?? w.textSpan?.toPlainText() ?? '';
    if (_forbidden.hasMatch(s)) _problems.add('shows "$s"');
  }
  // Squeezed text: a sentence crushed into a sliver beside a badge or a button wraps a word per line. That is not an
  // overflow error, but nobody can read it, so it fails the check too.
  for (final p in t.renderObjectList<RenderParagraph>(find.byType(RichText))) {
    final words = p.text.toPlainText().trim();
    if (!p.attached || !p.hasSize || words.length < 14 || !words.contains(' ')) continue;
    final em = (p.text.style?.fontSize ?? 14) * p.textScaler.scale(1);
    if (p.size.width < em * 5) _problems.add('squeezes "${words.length > 50 ? '${words.substring(0, 50)}…' : words}" into ${p.size.width.round()}px');
  }
}

/// Scroll [f] into view on the page body, then tap it.
Future<void> _tapIn(WidgetTester t, Finder f) async {
  await t.scrollUntilVisible(f, 200, scrollable: find.byType(Scrollable).first);
  await t.pump();
  await t.tap(f);
}

/// Every tappable thing has a name and a 48dp target (Android's own guidelines).
Future<void> _a11y(WidgetTester t, String what) async {
  final handle = t.ensureSemantics();
  await expectLater(t, meetsGuideline(androidTapTargetGuideline), reason: '$what: 48dp targets');
  await expectLater(t, meetsGuideline(labeledTapTargetGuideline), reason: '$what: every button has a name');
  await expectLater(t, meetsGuideline(textContrastGuideline), reason: '$what: text contrast (WCAG AA)');
  handle.dispose();
}

Widget _shell(int index, Widget page, {bool money = false}) => GuardianShell(index: index, onSelect: (_) {},
    pages: [for (var i = 0; i < 4; i++) i == index ? page : const SizedBox.shrink()],
    tabs: money ? moneyTabs(waiting: 1, family: 2) : guardianTabs(family: 2));

void main() {
  setUpAll(() {
    PackageInfo.setMockInitialValues(appName: 'Security Center', packageName: 'com.example.securitycenter', version: '0.2.0', buildNumber: '14', buildSignature: '');
    Unlock.instance = _FakeUnlock();
  });
  setUp(() {
    _problems.clear();
    SharedPreferences.setMockInitialValues({});
    final m = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    for (final ch in ['securitycenter/watch', 'securitycenter/callerid', 'securitycenter/calls', 'securitycenter/messages', 'securitycenter/tunnel']) {
      m.setMockMethodCallHandler(MethodChannel(ch), (c) async => null);
    }
    m.setMockMethodCallHandler(SystemChannels.platform, (c) async => null);
  });

  // ------------------------------------------------------------------------------------------- the words
  test('failures read as plain words: the offline line, the node\'s own message, never an exception', () {
    expect(plainError(ApiError('Security Center did not answer.')), kOfflineLine);
    expect(plainError(ApiError('Neither Security Center node answered.')), kOfflineLine);
    expect(plainError(const SocketException('Connection refused')), kOfflineLine);
    expect(plainError(TimeoutException('x')), kOfflineLine);
    expect(plainError(ApiError('Only a verifier can approve this.', status: 403)), 'Only a verifier can approve this.');
    expect(plainError(ApiError('Server error 500', status: 500)), isNot(contains('500')));
    expect(plainError(const FormatException('Unexpected character')), isNot(contains('Format')));
    expect(plainError(StateError('Bad state: no element')), isNot(contains('Bad state')));
    expect(plainError(ApiError("[{'loc': ['body'], 'msg': 'field required'}]", status: 422)), isNot(contains('loc')));
    expect(isOffline(kOfflineLine), isTrue);
    expect(kOfflineLine, "Guardian at home isn't answering right now. Your internet still works.");
  });

  // ------------------------------------------------------------------------------------------- every main screen
  for (final b in [Brightness.light, Brightness.dark]) {
    final tag = '${b.name}, text 200%';

    testWidgets('Today · $tag', (t) async {
      final api = FakeApi();
      final money = await _money(t, api);
      await _pump(t, _shell(0, TodayTab(api: api, circle: _circle(api), money: money, calls: _calls(), messages: _messages(),
          open: (_) {}, onListen: () {}, onCheck: () {}, onAsk: () {})), b: b);
      await t.scrollUntilVisible(find.byType(InterventionCard).first, 300, scrollable: find.byType(Scrollable).first);
      expect(find.byType(InterventionCard), findsWidgets);
      await _walk(t, 'Today');
      await _a11y(t, 'Today');
    });

    testWidgets('Today, not linked · $tag', (t) async {
      final api = FakeApi(linked: false);
      await _pump(t, _shell(0, TodayTab(api: api, circle: CircleModel(api), money: MoneyModel(api), calls: CallStore(), messages: MessageStore(),
          open: (_) {}, onListen: () {}, onCheck: () {}, onAsk: () {})), b: b);
      expect(find.text('Set up this phone'), findsOneWidget);
      await _walk(t, 'Today unlinked');
    });

    testWidgets('Protect · $tag', (t) async {
      final api = FakeApi();
      await _pump(t, _shell(1, ProtectGrid(api: api, messages: _messages(), open: (_) {},
          status: ProtectStatus()..accounts = 'amber'..armed = false..safeword = true..callsOn = true..installGuard = true..devicesAmber = 1)), b: b);
      expect(find.byType(AmbientPulseShield), findsOneWidget);
      await _walk(t, 'Protect');
      await _a11y(t, 'Protect');
    });

    testWidgets('Money · $tag', (t) async {
      final api = FakeApi();
      final money = await _money(t, api);
      await _pump(t, _shell(0, MoneyHub(money: money, open: (_) {}), money: true), b: b);
      await _walk(t, 'Money');
      await _a11y(t, 'Money');
    });

    testWidgets('Family · $tag', (t) async {
      final api = FakeApi();
      final money = await _money(t, api);
      await _pump(t, _shell(2, FamilyTab(api: api, circle: _circle(api), money: money, open: (_) {})), b: b);
      await _walk(t, 'Family');
      await _a11y(t, 'Family');
    });

    testWidgets('Circle · $tag', (t) async {
      final api = FakeApi();
      await _pump(t, Scaffold(appBar: AppBar(), body: CircleTab(api: api, model: _circle(api), onJoin: () {})), b: b);
      await _walk(t, 'Circle');
      await _a11y(t, 'Circle');
    });

    testWidgets('Settings · $tag', (t) async {
      final api = FakeApi();
      await _pump(t, Scaffold(appBar: AppBar(), body: SettingsTab(api: api, callerId: CallerId(api), messages: _messages(), onOpenMessages: () {},
          onOpenCorrections: () {}, onSaved: () {}, updater: Updater(api), onCheck: () async {})), b: b);
      expect(find.text('Settings'), findsOneWidget);
      await _walk(t, 'Settings');
      await _a11y(t, 'Settings');
    });

    testWidgets('Identity · $tag', (t) async {
      final api = FakeApi();
      await _pump(t, Scaffold(appBar: AppBar(), body: IdentityHub(api: api, open: (_) {})), b: b);
      await _walk(t, 'Identity');
      await _a11y(t, 'Identity');
    });

    testWidgets('Calls · $tag', (t) async {
      final api = FakeApi();
      await _pump(t, Scaffold(appBar: AppBar(title: const Text('Calls')), body: CallsTab(store: _calls(), api: api, onTranscribe: (_) {}, onAsk: (_) {}, onWhoIs: (_) {})), b: b);
      await t.scrollUntilVisible(find.text('+1 256 555 0100'), 300, scrollable: find.byType(Scrollable).first);
      expect(find.text('+1 256 555 0100'), findsWidgets);
      await _walk(t, 'Calls');
      await _a11y(t, 'Calls');
    });

    testWidgets('First run, every step · $tag', (t) async {
      final api = FakeApi(linked: false);
      final turnedOn = <String>[];
      final protections = [
        for (final (id, title) in [('calls', 'Stop scam calls'), ('messages', 'Check my messages'), ('sim', 'SIM swap alerts')])
          SetupProtection(id: id, title: title, icon: Icons.shield_outlined, what: 'What $title does, in one plain sentence for the person.',
              isOn: () async => turnedOn.contains(id), turnOn: () async { turnedOn.add(id); return true; }),
      ];
      await _pump(t, FirstRunScreen(api: api, protections: protections, link: (_) async {
        api.servers = ['https://guardian.home.example']; api.token = 'gd_test'; return true;
      }), b: b);
      await _walk(t, 'First run: welcome');
      await _a11y(t, 'First run: welcome');
      await _tapIn(t, find.text('Get started')); await t.pump(const Duration(milliseconds: 400));
      await t.pump(); expect(find.text('Where is my code?'), findsOneWidget);
      await _walk(t, 'First run: link');
      await _tapIn(t, find.text('Enter my pairing code')); await t.pump(const Duration(milliseconds: 400));
      expect(find.text('Turn on protections'), findsOneWidget);
      await _walk(t, 'First run: protections');
      await _a11y(t, 'First run: protections');
      await _tapIn(t, find.widgetWithText(FilledButton, 'Turn on').first); await t.pump(const Duration(milliseconds: 300));
      expect(turnedOn, ['calls']);
      await _tapIn(t, find.text('Next')); await t.pump(const Duration(milliseconds: 400));
      expect(find.text('Guardian is looking out for you'), findsOneWidget);
      expect(find.textContaining('1 of 3 protections on'), findsOneWidget);
      await _walk(t, 'First run: done');
      await _tapIn(t, find.text('Start using Guardian')); await t.pump(const Duration(milliseconds: 400));
      expect((await SharedPreferences.getInstance()).getBool(kFirstRunPref), isTrue);
    });
  }

  // ------------------------------------------------------------------------------------------- offline, first run, motion
  testWidgets('Guardian at home not answering: Today, Protect and Identity say so plainly, with a way to try again', (t) async {
    final api = FakeApi(offline: true);
    final circle = CircleModel(api);
    await t.runAsync(() => circle.refresh());
    final money = await _money(t, api);
    await _pump(t, _shell(0, TodayTab(api: api, circle: circle, money: money, calls: CallStore(), messages: MessageStore(),
        open: (_) {}, onListen: () {}, onCheck: () {}, onAsk: () {})), b: Brightness.light);
    expect(find.text(kOfflineLine), findsOneWidget);
    expect(find.text('Try again'), findsOneWidget);
    await _walk(t, 'Today offline');

    await _pump(t, _shell(1, ProtectGrid(api: api, messages: MessageStore(), open: (_) {})), b: Brightness.dark);
    await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
    await t.pump(const Duration(milliseconds: 300));
    expect(find.text(kOfflineLine), findsOneWidget);
    await _walk(t, 'Protect offline');

    await _pump(t, Scaffold(body: IdentityHub(api: api, open: (_) {})), b: Brightness.light);
    await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
    await t.pump(const Duration(milliseconds: 300));
    await t.scrollUntilVisible(find.text('Try again'), 200, scrollable: find.byType(Scrollable).first);
    expect(find.text(kOfflineLine), findsOneWidget);
    await _walk(t, 'Identity offline');
  });

  testWidgets('first run is offered once on a fresh install, never to a phone that is already linked', (t) async {
    SharedPreferences.setMockInitialValues({});
    expect(await FirstRunScreen.due(FakeApi(linked: false)), isTrue);
    await FirstRunScreen.markDone();
    expect(await FirstRunScreen.due(FakeApi(linked: false)), isFalse);
    SharedPreferences.setMockInitialValues({});
    expect(await FirstRunScreen.due(FakeApi()), isFalse);                 // an update on a linked phone: a returning user
    expect(await FirstRunScreen.due(FakeApi(linked: false)), isFalse);    // ...and it stays done after unlinking
  });

  testWidgets('reduce motion: the ambient shield and the loading cards stand still', (t) async {
    final shield = Column(children: [
      const AmbientPulseShield(state: ShieldState.calm, title: 'Guardian is watching', detail: 'Nothing needs you right now.'),
      Skeleton.card(),
    ]);
    await _pump(t, Scaffold(body: shield), b: Brightness.light, scale: 1, reduceMotion: true);
    expect(t.hasRunningAnimations, isFalse);
    await _pump(t, Scaffold(body: shield), b: Brightness.light, scale: 1);
    expect(t.hasRunningAnimations, isTrue);                                // and it does breathe when motion is allowed
  });

  testWidgets('the level colours keep their text readable in both themes', (t) async {
    for (final b in [Brightness.light, Brightness.dark]) {
      await _pump(t, Scaffold(body: Column(children: [for (final l in Level.values) LevelBadge(l)])), b: b, scale: 1);
      final handle = t.ensureSemantics();
      await expectLater(t, meetsGuideline(textContrastGuideline), reason: 'level badges, ${b.name}');
      handle.dispose();
    }
  });
}
