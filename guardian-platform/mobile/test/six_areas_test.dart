// The six protection areas' phone screens: they must lay out at a phone size without overflow, with the node's
// replies faked (no network). Same harness as screens_test.dart; SHOTS=<dir> saves a PNG of each.
import 'dart:io';
import 'dart:typed_data';
import 'dart:ui' as ui;
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/account_health.dart';
import 'package:security_center/api.dart';
import 'package:security_center/calls.dart';
import 'package:security_center/check.dart';
import 'package:security_center/circle.dart';
import 'package:security_center/computers_screen.dart';
import 'package:security_center/devices_screen.dart';
import 'package:security_center/docs_screens.dart';
import 'package:security_center/home_tab.dart';
import 'package:security_center/kids.dart';
import 'package:security_center/messages.dart';
import 'package:security_center/photo_check.dart';
import 'package:security_center/protect_screen.dart';
import 'package:security_center/theme.dart';

final _now = DateTime.now().millisecondsSinceEpoch / 1000;

/// A linked phone whose node answers from canned replies.
class FakeApi extends Api {
  FakeApi() { servers = ['http://127.0.0.1:9']; token = 'gd_test'; }
  bool armed = true;
  final cleared = <String>[];
  final ticked = <String, bool>{};

  @override Future<Map<String, dynamic>> checkImage(List<int> jpegBytes, String kind, {String? hint}) async => {
    'score': 88, 'level': 'danger', 'category': 'delivery', 'kind': kind,
    'reasons': ['Says a package is held and gives 24 hours', 'The link goes to a site registered 3 days ago'],
    'advice': 'Delete the text. If you are expecting a parcel, look it up on the carrier\'s own app.',
    'extracted': {'text': 'USPS: your package is held at our facility. Confirm your address within 24 hours: http://usps-redeliver.example', 'sender': '+1 (305) 555-0199',
                  'links': ['http://usps-redeliver.example'], 'phones': [], 'amounts': [], 'urgency': 80},
    'report_to_carrier': {'to': '7726', 'body': 'USPS: your package is held…'},
  };
  @override Future<Map<String, dynamic>> payees() async => {'payees': [
    {'id': 1, 'name': 'Alabama Power', 'phone': '800-245-2244', 'account_last4': '4821', 'note': ''},
    {'id': 2, 'name': 'Rocket Mortgage', 'phone': '800-603-9001', 'account_last4': '', 'note': 'servicer since 2021'}]};
  @override Future<Map<String, dynamic>> checks() async => {'reminder': 'Write checks with a gel pen and drop them inside the post office, not a blue box.', 'checks': [
    {'id': 1, 'payee': 'Dr. Patel', 'amount': '120.00', 'date': '2026-10-02', 'cleared_amount': null, 'mismatch': false},
    {'id': 2, 'payee': 'Church', 'amount': '50.00', 'date': '2026-09-20', 'cleared_amount': '950.00', 'mismatch': true}]};
  @override Future<Map<String, dynamic>> docsSeason() async => {'tax_season': true, 'checklist': ['Get an IRS Identity Protection PIN', 'File early, before a thief can file as you', 'The IRS never calls first']};
  @override Future<Map<String, dynamic>> computers() async => {'computers': [
    {'machine': 'DESKTOP-KITCHEN', 'last_event': _now - 1200, 'last_kind': 'remote_tool', 'tool': 'AnyDesk', 'score': 85, 'cleared': false},
    {'machine': 'Ben-laptop', 'last_event': _now - 86400 * 3, 'last_kind': 'cleared', 'score': 0, 'cleared': true}]};
  @override Future<Map<String, dynamic>> computerClear(String machine) async { cleared.add(machine); return {'ok': true}; }
  @override Future<Map<String, dynamic>> payStatus() async => armed
      ? {'armed_until': _now + 3600 * 20, 'reason': 'A remote-control session was detected on a family computer in the last 24 hours'} : {'armed_until': null, 'reason': null};
  @override Future<Map<String, dynamic>> accountHealth() async => {'status': 'amber', 'next_action': 'Ask your carrier for a port-out PIN.', 'breaches': 1, 'checklist': [
    {'id': 'port_out_pin', 'text': 'Ask your carrier for a port-out PIN', 'done': false},
    {'id': 'authenticator', 'text': 'Use an authenticator app for email and bank', 'done': true},
    {'id': 'carrier_account_pin', 'text': 'Put an account PIN on your carrier account', 'done': false},
    {'id': 'email_recovery', 'text': 'Check the recovery email and phone on your main email', 'done': false},
    {'id': 'breach_password_changed', 'text': 'Change the password on the account that was in a breach', 'done': false}]};
  @override Future<Map<String, dynamic>> accountChecklist(String id, bool done) async { ticked[id] = done; return {'ok': true}; }
  @override Future<Map<String, dynamic>> kidsProfile() async => {'child': true, 'label': 'Sam', 'purchase_limit': 20};
  @override Future<Map<String, dynamic>> setKidsProfile(bool child, {String? label, num? purchaseLimit, bool? patterns}) async => {'child': child};
  @override Future<Map<String, dynamic>> kidsCard() async => {'title': 'This looks like a scam, here\'s why', 'lines': [
    'Nobody gives away free Robux. The "generator" takes your password instead.', 'A real game never asks you to pay a fee to unlock a prize.', 'Tell a parent what happened. You are not in trouble.']};
  @override Future<Map<String, dynamic>> devices() async => {'devices': [
    {'ip': '192.168.1.40', 'mac': 'aa:bb', 'vendor': 'Roku', 'label': 'Living room TV', 'last_seen': _now - 60, 'light': 'green', 'quarantined': false},
    {'ip': '192.168.1.57', 'mac': 'cc:dd', 'vendor': 'Wyze', 'label': '', 'last_seen': _now - 900, 'light': 'amber', 'anomalies': 23, 'quarantined': false},
    {'ip': '192.168.1.61', 'vendor': 'Unknown', 'label': 'Old tablet', 'last_seen': _now - 7200, 'light': 'red', 'quarantined': true}]};
  @override Future<Map<String, dynamic>> payQuestions() async => {'questions': [{'id': 'q1', 'text': 'Did someone tell you to keep this secret?'}], 'methods': ['gift_card', 'other'], 'amounts': ['under_100', '100_999']};
  @override Future<Map<String, dynamic>> safewordStatus() async => {'set': true};
  @override Future<Map<String, dynamic>> recoveryOptions() async => {'options': [{'id': 'money', 'label': 'I sent money'}]};
  @override Future<Map<String, dynamic>> circle() async => {};
  @override Future<Map<String, dynamic>> dashboard() async => {};
  @override Future<Map<String, dynamic>> watchLatest() async => {'items': []};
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

/// ListView builds lazily: scroll the first scrollable until [text] is on screen, then return its finder.
Future<Finder> _reach(WidgetTester t, String text) async {
  final f = find.text(text);
  await t.scrollUntilVisible(f, 200, scrollable: find.byType(Scrollable).first);
  await t.pump(const Duration(milliseconds: 300));
  return f;
}

Uint8List _png(int w, int h) => Uint8List.fromList(img.encodePng(img.Image(width: w, height: h)..clear(img.ColorRgb8(240, 240, 250))));

void main() {
  setUpAll(() => SharedPreferences.setMockInitialValues({}));

  test('shrinkImage caps the long side at 1600 and emits JPEG', () {
    final out = shrinkImage(_png(2400, 1200));
    final d = img.decodeJpg(out)!;
    expect(d.width, 1600);
    expect(d.height, 800);
    expect(out.length, lessThan(2400 * 1200));
    final small = img.decodeJpg(shrinkImage(_png(300, 500)))!;
    expect((small.width, small.height), (300, 500));
    final junk = Uint8List.fromList([1, 2, 3]);
    expect(shrinkImage(junk), junk);                                        // not an image: handed back untouched
  });

  test('parseWhen accepts seconds, milliseconds and ISO', () {
    expect(parseWhen(_now)!.difference(DateTime.now()).inSeconds.abs(), lessThan(5));
    expect(parseWhen(DateTime.now().millisecondsSinceEpoch)!.difference(DateTime.now()).inSeconds.abs(), lessThan(5));
    expect(parseWhen('2030-01-01T00:00:00Z')!.year, 2030);
    expect(parseWhen(null), isNull);
    expect(parseWhen(''), isNull);
  });

  testWidgets('check screen offers QR and photo', (t) async {
    await _show(t, 'check', CheckScreen(api: FakeApi()), Brightness.light);
    expect(find.text('Scan a QR code'), findsOneWidget);
    expect(find.text('Photograph it'), findsOneWidget);
  });

  testWidgets('image check: verdict, gist and report to carrier', (t) async {
    await _show(t, 'image-check', ImageCheckScreen(api: FakeApi(), bytes: _png(80, 60), kind: 'screenshot', onAsk: (_) {}), Brightness.light);
    expect(find.text('Do not act on this'), findsOneWidget);
    expect(find.textContaining('package is held'), findsWidgets);
    expect(find.text('Report to carrier (7726)'), findsOneWidget);
    expect(find.text('Ask my circle about it'), findsOneWidget);
  });

  testWidgets('image check: not linked explains itself', (t) async {
    await _show(t, 'image-check-unlinked', ImageCheckScreen(api: Api(), bytes: _png(80, 60), kind: 'letter'), Brightness.dark);
    expect(find.textContaining('Link this phone'), findsOneWidget);
    expect(find.text('Try again'), findsOneWidget);
  });

  testWidgets('protect screen shows the new sections', (t) async {
    await _show(t, 'protect', ProtectScreen(api: FakeApi()), Brightness.light);
    for (final x in ['Scan a letter or bill', 'Known payees', 'Checks I mailed', 'Scammers pretend to be the IRS now', 'Protected computers', 'Home devices']) {
      expect(await _reach(t, x), findsOneWidget, reason: x);
    }
  });

  testWidgets('known payees list', (t) async {
    await _show(t, 'payees', PayeesScreen(api: FakeApi()), Brightness.light);
    expect(find.text('Alabama Power'), findsOneWidget);
    expect(find.text('Is this payee new?'), findsOneWidget);
  });

  testWidgets('checks I mailed with a mismatch', (t) async {
    await _show(t, 'checks', ChecksScreen(api: FakeApi()), Brightness.dark);
    expect(find.text('Amount differs'), findsOneWidget);
    expect(find.text('It cleared for…'), findsOneWidget);                     // only the open one offers it
    expect(find.textContaining('gel pen'), findsOneWidget);
  });

  testWidgets('protected computers: armed banner and clear', (t) async {
    final a = FakeApi();
    await _show(t, 'computers', ProtectedComputersScreen(api: a), Brightness.light);
    expect(find.text('Payments are paused for this household'), findsOneWidget);
    expect(find.text('DESKTOP-KITCHEN'), findsOneWidget);
    final clear = await _reach(t, 'Clear');
    expect(clear, findsOneWidget);
    await t.tap(clear);
    await t.pump(const Duration(milliseconds: 300));
    expect(a.cleared, ['DESKTOP-KITCHEN']);
  });

  testWidgets('home shows the red banner and account health', (t) async {
    final a = FakeApi();
    final m = CircleModel(a)..updated = DateTime.now();
    await _show(t, 'home-armed', HomeTab(api: a, circle: m, calls: CallStore(), messages: MessageStore(), onOpenMessages: () {}, update: null, onUpdate: () {}, onOpenCircle: () {},
        onOpenCalls: () {}, onOpenSettings: () {}, onCheck: () {}, onAsk: () {}, onListen: () async => null), Brightness.light, scaffold: true);
    expect(find.text('Payments are paused'), findsOneWidget);
    expect(await _reach(t, 'Account health'), findsOneWidget);
    expect(find.text('Ask your carrier for a port-out PIN.'), findsOneWidget);
  });

  testWidgets('home without a pause shows no banner', (t) async {
    final a = FakeApi()..armed = false;
    final m = CircleModel(a);
    await _show(t, 'home-calm', HomeTab(api: a, circle: m, calls: CallStore(), messages: MessageStore(), onOpenMessages: () {}, update: null, onUpdate: () {}, onOpenCircle: () {},
        onOpenCalls: () {}, onOpenSettings: () {}, onCheck: () {}, onAsk: () {}, onListen: () async => null), Brightness.dark, scaffold: true);
    expect(find.text('Payments are paused'), findsNothing);
  });

  testWidgets('account checklist ticks through the api', (t) async {
    final a = FakeApi();
    await _show(t, 'account', AccountChecklistScreen(api: a), Brightness.light);
    expect(find.text('A few protections are still open'), findsOneWidget);
    await t.tap(find.text('Ask your carrier for a port-out PIN'));
    await t.pump(const Duration(milliseconds: 300));
    expect(a.ticked, {'port_out_pin': true});
  });

  testWidgets('kid card and child-phone panel', (t) async {
    await _show(t, 'kid-card', KidCardScreen(api: FakeApi()), Brightness.light);
    expect(find.textContaining('free Robux'), findsWidgets);
    await _show(t, 'child-panel', ChildPhonePanel(api: FakeApi()), Brightness.light, scaffold: true);
    expect(find.text("This is a child's phone"), findsOneWidget);
    expect(find.text('Sam'), findsOneWidget);
  });

  testWidgets('home devices list', (t) async {
    await _show(t, 'devices', HomeDevicesScreen(api: FakeApi()), Brightness.dark);
    expect(await _reach(t, 'Living room TV'), findsOneWidget);
    expect(await _reach(t, 'Wyze device'), findsOneWidget);                 // the list builds lazily (Part 3 added a router row above it)
    expect(find.textContaining('23 new places'), findsOneWidget);
  });
}
