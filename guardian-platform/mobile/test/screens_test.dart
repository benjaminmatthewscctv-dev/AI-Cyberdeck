// Smoke test for the main screens: they must lay out at a phone size without overflow, for an owner, a
// verifier and an unlinked phone, in light and dark. Set SHOTS=<dir> to also save a PNG of each screen.
import 'dart:io';
import 'dart:ui' as ui;
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/api.dart';
import 'package:security_center/calls.dart';
import 'package:security_center/circle.dart';
import 'package:security_center/home_tab.dart';
import 'package:security_center/messages.dart';
import 'package:security_center/theme.dart';

final _now = DateTime.now().millisecondsSinceEpoch / 1000;

Map<String, dynamic> _dash() => {
  'node': 'home-pc',
  'week': [for (var i = 6; i >= 0; i--) {'day': DateTime.now().subtract(Duration(days: i)).toIso8601String().substring(0, 10),
      'checked': 900 + i * 37, 'stopped': [3, 0, 7, 2, 5, 1, 4][i], 'held': i == 2 ? 1 : 0, 'calls': i == 0 ? 1 : 0}],
  'totals': {'checked': 12840, 'stopped': 22, 'held': 1, 'scam_calls': 1, 'numbers_reported': 3, 'warnings': 6},
  'pending_holds': 1,
  'tactics': [{'tag': 'urgency', 'label': 'Pressure to act now', 'n': 9}, {'tag': 'asked_gift_cards', 'label': 'Asked for gift cards', 'n': 5},
              {'tag': 'automated_caller', 'label': 'Caller was a recording or an AI voice agent', 'n': 3}],
  'recent': [{'ts': _now - 400, 'device': "Mom's phone", 'label': 'Scam call', 'status': 'blocked', 'score': 90},
             {'ts': _now - 7200, 'device': "Mom's iPad", 'label': 'Fake sign-in or payment page', 'status': 'pending', 'score': 88}],
  'circle': {'verifiers': 1, 'members': 2, 'open_requests': 1},
  'devices': [],
};

Map<String, dynamic> _view(String role) => {
  'me': {'id': role == 'owner' ? 1 : 2, 'name': role == 'owner' ? "Mom's phone" : 'Ben', 'role': role},
  'members': [{'id': 1, 'name': "Mom's phone", 'role': 'owner', 'last_seen': _now - 60, 'you': role == 'owner'},
              {'id': 2, 'name': 'Ben Matthews', 'role': 'verifier', 'last_seen': _now - 5000, 'you': role != 'owner'}],
  'requests': [
    {'id': 'a', 'ts': _now - 120, 'from': "Mom's phone", 'from_you': role == 'owner', 'kind': 'call', 'summary': 'Asking for gift cards, Told to keep this secret or stay on the line',
     'score': 90, 'alert': true, 'status': 'open', 'answered_by': null, 'answered_at': null, 'note': ''},
    {'id': 'b', 'ts': _now - 9000, 'from': "Mom's phone", 'from_you': role == 'owner', 'kind': 'site', 'summary': 'Is this link safe? https://parcel-redelivery.example',
     'score': 0, 'alert': false, 'status': 'scam', 'answered_by': 'Ben Matthews', 'answered_at': _now - 8000, 'note': 'Fake delivery page, delete the text'},
  ],
  'holds': role == 'owner' ? [] : [{'id': 7, 'ts': _now - 7200, 'device': "Mom's iPad", 'label': 'Fake sign-in or payment page',
      'domain': 'secure-paypa1-login.example', 'score': 88, 'reasons': ['Sign-in form posts to another site', 'Registered 2 days ago']}],
  'holds_waiting': 1, 'pending_invites': 0,
};

Future<void> _show(WidgetTester tester, String name, Widget child, Brightness b) async {
  tester.view.physicalSize = const Size(412, 915) * 2;
  tester.view.devicePixelRatio = 2;
  addTearDown(tester.view.reset);
  final key = GlobalKey();
  await tester.pumpWidget(RepaintBoundary(key: key, child: MaterialApp(debugShowCheckedModeBanner: false, theme: appTheme(b), builder: largerText, home: Scaffold(body: child))));
  await tester.pump(const Duration(milliseconds: 500));
  expect(tester.takeException(), isNull, reason: name);
  final dir = Platform.environment['SHOTS'];
  if (dir == null) return;
  for (var page = 0; page < 3; page++) {
    await tester.runAsync(() async {
      final img = await (key.currentContext!.findRenderObject() as RenderRepaintBoundary).toImage(pixelRatio: 2);
      final png = await img.toByteData(format: ui.ImageByteFormat.png);
      File('$dir/$name-$page.png').writeAsBytesSync(png!.buffer.asUint8List());
    });
    if (find.byType(Scrollable).evaluate().isEmpty) break;
    await tester.drag(find.byType(Scrollable).first, const Offset(0, -780));
    await tester.pump(const Duration(milliseconds: 500));
    expect(tester.takeException(), isNull, reason: '$name scrolled');
  }
}

void main() {
  setUpAll(() async {
    SharedPreferences.setMockInitialValues({});
    final dir = Platform.environment['SHOTS'];
    final root = Platform.environment['FLUTTER_ROOT'];
    if (dir == null || root == null) return;                       // real fonts only matter for the PNGs
    final fonts = Directory('$root/bin/cache/artifacts/material_fonts');
    for (final (family, file) in [('Roboto', 'Roboto-Regular.ttf'), ('Roboto', 'Roboto-Medium.ttf'), ('Roboto', 'Roboto-Bold.ttf'),
                                  ('Roboto', 'Roboto-Black.ttf'), ('MaterialIcons', 'MaterialIcons-Regular.otf')]) {
      final f = File('${fonts.path}/$file');
      if (f.existsSync()) await (FontLoader(family)..addFont(Future.value(ByteData.sublistView(f.readAsBytesSync())))).load();
    }
  });

  Api linked() => Api()..servers = ['http://127.0.0.1:9']..token = 'gd_test';
  CircleModel model(Api api, String role) => CircleModel(api)..dash = _dash()..view = _view(role)..updated = DateTime.now();
  HomeTab home(Api api, CircleModel m) => HomeTab(api: api, circle: m, calls: CallStore(), messages: MessageStore(), onOpenMessages: () {}, update: null, onUpdate: () {}, onOpenCircle: () {},
      onOpenCalls: () {}, onOpenSettings: () {}, onCheck: () {}, onAsk: () {}, onListen: () async => null);

  testWidgets('home dashboard: protected phone', (t) async { final a = linked(); await _show(t, 'home-owner', home(a, model(a, 'owner')), Brightness.light); });
  testWidgets('home dashboard: verifier with an alert, dark', (t) async { final a = linked(); await _show(t, 'home-verifier-dark', home(a, model(a, 'verifier')), Brightness.dark); });
  testWidgets('home dashboard: not linked', (t) async { final a = Api(); await _show(t, 'home-unlinked', home(a, CircleModel(a)), Brightness.light); });
  testWidgets('circle: protected phone', (t) async { final a = linked(); await _show(t, 'circle-owner', CircleTab(api: a, model: model(a, 'owner'), onJoin: () {}), Brightness.light); });
  testWidgets('circle: verifier sees requests and holds', (t) async {
    final a = linked();
    await _show(t, 'circle-verifier', CircleTab(api: a, model: model(a, 'verifier'), onJoin: () {}), Brightness.light);
    expect(find.text('Keep blocked'), findsOneWidget);
    expect(find.text('It is a scam'), findsOneWidget);
  });
  testWidgets('circle: not linked offers to join', (t) async {
    final a = Api();
    await _show(t, 'circle-unlinked', CircleTab(api: a, model: CircleModel(a), onJoin: () {}), Brightness.light);
    expect(find.text('Join with an invite code'), findsOneWidget);
  });
  testWidgets('connected apps with a flagged message', (t) async {
    final s = MessageStore()..enabled = true
      ..apps = [ConnectedApp('com.google.android.apps.googlevoice', 'Google Voice', true, true), ConnectedApp('com.whatsapp', 'WhatsApp', true, true),
                ConnectedApp('com.discord', 'Discord', false, true)]
      ..messages = [FlaggedMessage(id: 'm1', app: 'Google Voice', pkg: 'com.google.android.apps.googlevoice', at: DateTime.now().millisecondsSinceEpoch - 300000,
          score: 85, link: 'block', host: 'usps-redelivery.example', cues: ['Wording typical of scam texts and emails', 'Pressure to act right now'],
          evidence: ['package is on hold', 'click the link'], advice: 'Do not use the link or the number in the message.')];
    expect(FlaggedMessage.fromJson(s.messages.first.toJson()).summary, contains('Google Voice scored 85'));
    await _show(t, 'connected', ConnectedAppsScreen(store: s, onAsk: (_) {}), Brightness.light);
    expect(s.watching, 2);
  });
  testWidgets('calls list', (t) async {
    final s = CallStore()..calls = [
      SuspectCall(id: '1', number: '+1 256 555 0100', at: DateTime.now().millisecondsSinceEpoch - 600000, action: 'allow', category: 'unknown',
          durationSec: 184, durationFromLog: true, transcript: ['this is the irs'], score: 80, cues: ['Claims to be a government agency']),
      SuspectCall(id: '2', number: '+1 334 555 0142', at: DateTime.now().millisecondsSinceEpoch - 90000000, action: 'reject', category: 'scam'),
    ];
    await _show(t, 'calls', CallsTab(store: s, api: linked(), onTranscribe: (_) {}), Brightness.light);
    expect(find.text('+1 256 555 0100'), findsOneWidget);
  });
}
