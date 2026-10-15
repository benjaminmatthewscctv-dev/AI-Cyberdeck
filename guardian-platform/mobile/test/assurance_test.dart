// Part 2 (assurance): the protection certificate, member types, coverage, courts and the launch flags. The node's
// replies are faked (no network); every screen must lay out at a phone size. Same harness as six_areas_test.dart;
// SHOTS=<dir> saves a PNG of each screen.
import 'dart:io';
import 'dart:ui' as ui;
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/admin_api.dart';
import 'package:security_center/api.dart';
import 'package:security_center/assurance.dart';
import 'package:security_center/calls.dart';
import 'package:security_center/circle.dart';
import 'package:security_center/home_tab.dart';
import 'package:security_center/messages.dart';
import 'package:security_center/theme.dart';

final _now = DateTime.now().millisecondsSinceEpoch / 1000;

Map<String, dynamic> certified() => {
  'verdict': 'CERTIFIED', 'checked_at': _now - 300, 'seal': 'a9c3f17b2e4d6081',
  'checks': [for (var i = 1; i <= 6; i++) {'id': 'C$i', 'name': ['Surfaces', 'Coverage', 'Recall', 'Courts', 'Workers', 'Backup'][i - 1], 'ok': true, 'detail': 'Fine'}],
  'failing': [],
  'coverage': {'members': [
    {'device': "Mom's phone", 'label': 'Mom', 'type': 'elder', 'covered': 11, 'applicable': 11, 'percent': 100, 'gaps': []},
    {'device': 'Ben Matthews', 'label': 'Ben', 'type': 'adult', 'covered': 9, 'applicable': 9, 'percent': 100, 'gaps': []},
  ]},
  'drill': {'ts': _now - 3600, 'planted': 6, 'found': 6, 'cured': 0, 'pass': true},
  'court': {'verified': 4, 'conditional': 1, 'refuted': 2},
};

Map<String, dynamic> incomplete() => {
  'verdict': 'PROCESS-COMPLETE', 'checked_at': _now - 300, 'seal': '0f0f0f0f0f0f0f0f',
  'checks': [
    {'id': 'C1', 'name': 'Surfaces', 'ok': false, 'detail': "Mom's phone was last seen 3 days ago"},
    {'id': 'C2', 'name': 'Coverage', 'ok': false, 'detail': 'Sam is 40% covered'},
    {'id': 'C3', 'name': 'Recall', 'ok': true, 'detail': '6 of 6 found'},
    {'id': 'C4', 'name': 'Courts', 'ok': true, 'detail': 'balanced'},
    {'id': 'C5', 'name': 'Workers', 'ok': true, 'detail': 'running'},
    {'id': 'C6', 'name': 'Backup', 'ok': true, 'detail': '2 h old'},
  ],
  'failing': [
    {'check': 'C1', 'why': "Mom's phone hasn't been seen for 3 days", 'fix': "Open the app on Mom's phone"},
    {'check': 'C2', 'why': 'Sam has no verifier', 'fix': 'Send Sam an invite from Circle'},
  ],
  'coverage': {'members': [
    {'device': "Mom's phone", 'label': 'Mom', 'type': 'elder', 'covered': 10, 'applicable': 11, 'percent': 91,
     'gaps': [{'layer': 'phone', 'text': "Mom's phone hasn't been seen for 3 days — open the app on it", 'screen': 'settings'}]},
    {'device': 'sam-phone', 'label': 'Sam', 'type': 'child', 'covered': 2, 'applicable': 5, 'percent': 40,
     'gaps': [{'layer': 'people', 'text': 'Sam has no verifier yet — send an invite from Circle', 'screen': 'circle'},
              {'layer': 'child_mode', 'text': "Turn on \"This is a child's phone\" in Settings", 'screen': 'kids'},
              {'layer': 'messages', 'text': 'Message checking is off on this phone', 'screen': 'messages'}]},
  ]},
  'drill': {'ts': _now - 90000, 'planted': 6, 'found': 5, 'cured': 1, 'pass': true},
  'court': {'verified': 2, 'conditional': 3, 'refuted': 1},
};

/// A linked phone whose node answers from canned replies.
class FakeApi extends Api {
  FakeApi({Map<String, dynamic>? card, this.fail = false}) : card = card ?? certified() { servers = ['http://127.0.0.1:9']; token = 'gd_test'; }
  Map<String, dynamic> card;
  final bool fail;
  final profiles = <String, String>{};
  Map<String, bool>? flags;

  @override Future<Map<String, dynamic>> assuranceCard() async { if (fail) throw ApiError('Security Center did not answer.'); return card; }
  @override Future<Map<String, dynamic>> members() async => {'members': [
    {'device': "Mom's phone", 'label': 'Mom', 'type': 'elder', 'role': 'owner', 'last_seen': _now - 60},
    {'device': 'Ben Matthews', 'label': 'Ben', 'type': 'adult', 'role': 'verifier', 'last_seen': _now - 5000},
    {'device': 'living-room-tv', 'label': 'Living room TV', 'type': 'guest', 'role': 'device', 'last_seen': _now - 200},
  ]};
  @override Future<Map<String, dynamic>> setMemberProfile(String device, String type, {String? label}) async { profiles[device] = type; return {'ok': true}; }
  @override Future<Map<String, dynamic>> postFlags(Map<String, bool> f) async { flags = f; return {'ok': true}; }
  @override Future<Map<String, dynamic>> circle() async => {
    'me': {'id': 1, 'name': "Mom's phone", 'role': 'owner'},
    'members': [{'id': 1, 'name': "Mom's phone", 'role': 'owner', 'last_seen': _now - 60, 'you': true},
                {'id': 2, 'name': 'Ben Matthews', 'role': 'verifier', 'last_seen': _now - 5000, 'you': false}],
    'requests': [], 'holds': [], 'holds_waiting': 0};
  @override Future<Map<String, dynamic>> dashboard() async => {};
  @override Future<Map<String, dynamic>> watchLatest() async => {'items': []};
  @override Future<Map<String, dynamic>> accountHealth() async => {'status': 'green', 'next_action': '', 'breaches': 0, 'checklist': []};
  @override Future<Map<String, dynamic>> payStatus() async => {'armed_until': null, 'reason': null};
}

class FakeAdmin extends AdminApi {
  FakeAdmin(super.api) { server = 'http://127.0.0.1:9'; cookie = 'c'; }
  int drills = 0;
  @override Future<Map<String, dynamic>> courtLedger() async => {
    'counts': {'VERIFIED': 4, 'CONDITIONAL': 1, 'REFUTED': 2},
    'ledger': [
      {'ts': _now - 100, 'category': 'phishing', 'claim': 'A text said your package is held', 'verdict': 'VERIFIED', 'basis': 'known-bad host', 'pushed': true},
      {'ts': _now - 900, 'category': 'remote_tool', 'claim': 'A remote-control tool started on DEN-PC', 'verdict': 'REFUTED',
       'basis': 'The tool is signed by Microsoft and the owner started it during a Teams call', 'pushed': false},
      {'ts': _now - 5000, 'category': 'sim', 'claim': "Mom's phone lost service", 'verdict': 'REFUTED', 'basis': 'Airplane mode was on for a flight', 'pushed': false},
    ]};
  @override Future<Map<String, dynamic>> runDrill() async { drills++; return {'ts': _now, 'planted': 6, 'found': 6, 'cured': 0, 'pass': true}; }
}

Future<void> _show(WidgetTester tester, String name, Widget child, Brightness b, {bool scaffold = false}) async {
  tester.view.physicalSize = const Size(412, 915) * 2;
  tester.view.devicePixelRatio = 2;
  addTearDown(tester.view.reset);
  final key = GlobalKey();
  await tester.pumpWidget(RepaintBoundary(key: key, child: MaterialApp(debugShowCheckedModeBanner: false, theme: appTheme(b), builder: largerText,
      home: scaffold ? Scaffold(body: child) : child)));
  await tester.pump(const Duration(milliseconds: 500));
  expect(tester.takeException(), isNull, reason: name);
  final dir = Platform.environment['SHOTS'];
  if (dir == null) return;
  for (var page = 0; page < 3; page++) {
    await tester.runAsync(() async {
      final image = await (key.currentContext!.findRenderObject() as RenderRepaintBoundary).toImage(pixelRatio: 2);
      final png = await image.toByteData(format: ui.ImageByteFormat.png);
      File('$dir/$name-$page.png').writeAsBytesSync(png!.buffer.asUint8List());
    });
    if (find.byType(Scrollable).evaluate().isEmpty) break;
    await tester.drag(find.byType(Scrollable).first, const Offset(0, -780));
    await tester.pump(const Duration(milliseconds: 500));
    expect(tester.takeException(), isNull, reason: '$name scrolled');
  }
}

Future<Finder> _reach(WidgetTester t, Finder f) async {
  await t.scrollUntilVisible(f, 200, scrollable: find.byType(Scrollable).first);
  await t.pump(const Duration(milliseconds: 300));
  return f;
}

Widget _home(FakeApi a, {void Function(String)? tab}) {
  final m = CircleModel(a)..updated = DateTime.now();
  return HomeTab(api: a, circle: m, calls: CallStore(), messages: MessageStore(), onOpenMessages: () => tab?.call('messages'), update: null, onUpdate: () {},
      onOpenCircle: () => tab?.call('circle'), onOpenCalls: () => tab?.call('calls'), onOpenSettings: () => tab?.call('settings'), onCheck: () {}, onAsk: () {}, onListen: () async => null);
}

void main() {
  setUpAll(() => SharedPreferences.setMockInitialValues({}));

  test('certificate words: green only from a CERTIFIED reply', () {
    final (t1, d1, ok1) = certificateWords(certified());
    expect(ok1, isTrue);
    expect(t1, startsWith('Protected — checked 6 ways at '));
    expect(t1, endsWith(', seal a9c3f1'));
    expect(d1, '');
    final (t2, d2, ok2) = certificateWords(incomplete());
    expect(ok2, isFalse);
    expect(t2, 'Not fully protected');
    expect(d2, "Open the app on Mom's phone");                                 // the first failing fix, in plain words
    final (t3, _, ok3) = certificateWords(null);                                // nothing from the node yet: never green
    expect(ok3, isFalse);
    expect(t3, isNot(startsWith('Protected')));
    final (t4, d4, ok4) = certificateWords({'verdict': 'PROCESS-COMPLETE'});   // missing keys: calm, not a crash
    expect(ok4, isFalse);
    expect(t4, 'Not fully protected');
    expect(d4, isNotEmpty);
    expect(certificateWords({'verdict': 'certified'}).$3, isTrue);
    expect(certificateWords({'verdict': 'CERTIFIED', 'checks': [{'id': 'C1'}]}).$1, startsWith('Protected — checked 1 ways'));
  });

  test('coverage percent tolerates counts, lists and a given percent', () {
    expect(CoverageBar.percentOf({'percent': 91.4}), 91);
    expect(CoverageBar.percentOf({'covered': 2, 'applicable': 5}), 40);
    expect(CoverageBar.percentOf({'covered': ['network', 'phone'], 'applicable': ['network', 'phone', 'people', 'devices']}), 50);
    expect(CoverageBar.percentOf({}), 0);
  });

  test('gap screens: known names open a screen or a tab, unknown ones do nothing', () {
    final a = FakeApi();
    expect(screenForGap('account_health', a), isNotNull);
    expect(screenForGap('payees', a), isNotNull);
    expect(screenForGap('computers', a), isNotNull);
    expect(screenForGap('devices', a), isNotNull);
    expect(screenForGap('kids', a), isNotNull);
    expect(screenForGap('circle', a), isNull);
    expect(tabForGap('circle'), 'circle');
    expect(tabForGap('settings'), 'settings');
    expect(tabForGap('connected_apps'), 'messages');
    expect(tabForGap('nowhere'), isNull);
  });

  testWidgets('home: certified shows the calm green line', (t) async {
    await _show(t, 'cert-home-ok', _home(FakeApi()), Brightness.light, scaffold: true);
    expect(find.text('Protection certificate'), findsOneWidget);
    expect(find.textContaining('Protected — checked 6 ways at'), findsOneWidget);
    expect(find.textContaining('seal a9c3f1'), findsOneWidget);
  });

  testWidgets('home: not certified shows amber with the first fix', (t) async {
    await _show(t, 'cert-home-amber', _home(FakeApi(card: incomplete())), Brightness.dark, scaffold: true);
    expect(find.text('Not fully protected'), findsOneWidget);
    expect(find.text("Open the app on Mom's phone"), findsOneWidget);
    expect(find.textContaining('Protected — checked'), findsNothing);
  });

  testWidgets('home: no reply from the node is never green', (t) async {
    await _show(t, 'cert-home-down', _home(FakeApi(fail: true)), Brightness.light, scaffold: true);
    expect(find.textContaining('Protected — checked'), findsNothing);
    expect(find.text('Not fully protected'), findsNothing);
    expect(find.textContaining('could not be fetched'), findsOneWidget);
  });

  testWidgets('certificate screen: six checks, coverage, gaps, drill, courts', (t) async {
    await _show(t, 'cert-screen', CertificateScreen(api: FakeApi(card: incomplete())), Brightness.light);
    expect(find.text('Not fully protected'), findsOneWidget);
    expect(await _reach(t, find.text('What to do next')), findsOneWidget);
    expect(await _reach(t, find.text('The six checks')), findsOneWidget);
    for (final id in ['C1', 'C2', 'C3', 'C4', 'C5', 'C6']) { expect(await _reach(t, find.textContaining('$id · ')), findsOneWidget, reason: id); }
    expect(await _reach(t, find.text("Mom's phone was last seen 3 days ago")), findsOneWidget);
    expect(await _reach(t, find.text('Who is covered')), findsOneWidget);
    expect(await _reach(t, find.text('40% covered')), findsOneWidget);
    expect(await _reach(t, find.textContaining('Sam has no verifier yet')), findsOneWidget);
    expect(await _reach(t, find.text('Daily drill')), findsOneWidget);
    expect(await _reach(t, find.textContaining('Planted 6, found 5, 1 caught on the second try')), findsOneWidget);
    expect(await _reach(t, find.text('Courts')), findsOneWidget);
    expect(await _reach(t, find.text('Refuted')), findsOneWidget);
  });

  testWidgets('certificate screen: a gap opens the named screen', (t) async {
    await _show(t, 'cert-gap', CertificateScreen(api: FakeApi(card: incomplete())), Brightness.light);
    await t.tap(await _reach(t, find.textContaining("Turn on \"This is a child's phone\"")), warnIfMissed: true);
    await t.pump(const Duration(milliseconds: 100));
    await t.pump(const Duration(milliseconds: 600));
    expect(find.text("Child's phone"), findsOneWidget);                        // the kids screen opened
    expect(t.takeException(), isNull);
  });

  testWidgets('certificate screen: a tab gap hands over to the app', (t) async {
    String? opened;
    await _show(t, 'cert-gap-tab', CertificateScreen(api: FakeApi(card: incomplete()), onOpenTab: (v) => opened = v), Brightness.dark);
    await t.tap(await _reach(t, find.textContaining('Sam has no verifier yet')));
    await t.pump(const Duration(milliseconds: 600));
    expect(opened, 'circle');
  });

  testWidgets('circle: each person gets a type chip and a coverage bar; the picker saves', (t) async {
    final a = FakeApi(card: incomplete());
    final m = CircleModel(a);
    await m.refresh();
    expect(m.profiles.length, 3);
    expect(m.extraProfiles.map((p) => p['label']), ['Living room TV']);
    await _show(t, 'circle-types', CircleTab(api: a, model: m, onJoin: () {}), Brightness.light, scaffold: true);
    expect(await _reach(t, find.text('Elder')), findsOneWidget);
    expect(await _reach(t, find.text('Adult')), findsOneWidget);
    expect(await _reach(t, find.text('Guest')), findsOneWidget);
    expect(await _reach(t, find.text('Living room TV')), findsOneWidget);
    expect(await _reach(t, find.text('91% covered')), findsOneWidget);
    await t.tap(await _reach(t, find.text('Elder')));
    await t.pump(const Duration(milliseconds: 600));
    expect(find.text('Who uses this phone?'), findsOneWidget);
    await t.scrollUntilVisible(find.text('Caregiver'), 200, scrollable: find.byType(Scrollable).last);   // the sheet scrolls with large text
    await t.pump(const Duration(milliseconds: 300));
    await t.tap(find.text('Caregiver'));
    await t.pump(const Duration(milliseconds: 600));
    expect(a.profiles, {"Mom's phone": 'caregiver'});
  });

  testWidgets('admin courts: counts, the refuted list with basis, run a drill', (t) async {
    final admin = FakeAdmin(FakeApi());
    var said = '';
    await _show(t, 'courts', ListView(padding: const EdgeInsets.all(16), children: [CourtsSection(admin: admin, say: (m) => said = m)]), Brightness.light, scaffold: true);
    expect(find.text('Courts'), findsOneWidget);
    expect(find.text('4'), findsOneWidget);
    expect(find.text('Refuted (2)'), findsOneWidget);
    expect(find.textContaining('Airplane mode was on'), findsOneWidget);
    expect(find.textContaining('signed by Microsoft'), findsOneWidget);
    await t.tap(find.text('Run a drill now'));
    await t.pump(const Duration(milliseconds: 600));
    expect(admin.drills, 1);
    expect(said, startsWith('Drill passed: 6 of 6'));
  });

  test('launch flags: every key is sent, nothing is assumed on', () async {
    final a = FakeApi();
    await postLaunchFlags(a, messages: MessageStore());
    expect(a.flags, isNotNull);
    expect(a.flags!.keys.toSet(), {'calls_on', 'messages_on', 'sim_alerts_on', 'accessibility_watch_on', 'child_mode', 'extension_on'});
    expect(a.flags!.values.any((v) => v), isFalse);                             // no native side here: everything reads as off
    final unlinked = FakeApi()..token = '';
    await postLaunchFlags(unlinked, messages: MessageStore());
    expect(unlinked.flags, isNull);                                              // an unlinked phone sends nothing
  });

  test('launch flags: child mode comes from the kids profile mirrored in prefs', () async {
    SharedPreferences.setMockInitialValues({'child_mode': true});
    final f = await gatherFlags(messages: MessageStore());
    expect(f['child_mode'], isTrue);
    expect(f['extension_on'], isFalse);
    SharedPreferences.setMockInitialValues({});
  });
}
