// Part 3 (CONTRACT-PART3.md, Mobile section): money, mailbox, impersonation watch, drills, transparency, devices
// (offboard / SSID / consent / firmware), router checks, the install card, the voicemail flow, the caregiver role,
// STIR/SHAKEN words, lost-phone checklist items, kids pattern consent and the signed update manifest. The node's
// replies are faked (no network); every screen must lay out at a phone size. SHOTS=<dir> saves a PNG of each.
import 'dart:convert';
import 'dart:io';
import 'dart:ui' as ui;
import 'package:cryptography/cryptography.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:package_info_plus/package_info_plus.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/account_health.dart';
import 'package:security_center/accounts_extras.dart';
import 'package:security_center/admin_api.dart';
import 'package:security_center/api.dart';
import 'package:security_center/calls.dart';
import 'package:security_center/circle.dart';
import 'package:security_center/devices_screen.dart';
import 'package:security_center/drills.dart';
import 'package:security_center/install_card.dart';
import 'package:security_center/kids.dart';
import 'package:security_center/money_screen.dart';
import 'package:security_center/protect_screen.dart';
import 'package:security_center/router_screen.dart';
import 'package:security_center/theme.dart';
import 'package:security_center/transparency.dart';
import 'package:security_center/updater.dart';
import 'package:security_center/voicemail.dart';

final _now = DateTime.now().millisecondsSinceEpoch / 1000;

/// A linked phone whose node answers from canned replies. [role] is what the circle says this phone is.
class FakeApi extends Api {
  FakeApi({this.role = 'owner', this.mailConnected = false, this.mailConfigured = true}) { servers = ['http://127.0.0.1:9']; token = 'gd_test'; }
  final String role; final bool mailConnected, mailConfigured;
  final log = <String>[];
  Map<String, dynamic>? pubkeyReply;
  bool pubkeyMissing = false;

  @override Future<Map<String, dynamic>> moneyTemplates() async => {'templates': {'com.chase.sig.android': {'app': 'Chase', 'source': 'bank'}, 'com.venmo': {'app': 'Venmo', 'source': 'p2p'}},
      'atm_operators': ['Bitcoin Depot', 'Coinhub', 'CoinFlip', 'Athena', 'Bitstop']};
  @override Future<Map<String, dynamic>> moneyAuthorised() async => {'authorised': [
    {'id': 1, 'name': 'Ben Matthews', 'role': 'poa', 'added_by': "Mom's phone", 'ts': _now - 86400 * 20},
    {'id': 2, 'name': 'Rosa (home aide)', 'role': 'caregiver_card', 'added_by': 'Ben Matthews', 'ts': _now - 3600}]};
  @override Future<Map<String, dynamic>> addAuthorised(String name, String role, {String addedBy = 'phone'}) async { log.add('add:$name:$role'); return {'ok': true}; }
  @override Future<void> deleteAuthorised(dynamic id) async { log.add('del:$id'); }
  @override Future<Map<String, dynamic>> mailStatus() async => !mailConfigured ? {'configured': false, 'how': 'Add GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET to server.env on the PC.'}
      : mailConnected ? {'configured': true, 'connected': true, 'provider': 'gmail', 'events_week': 3, 'clusters_week': 0} : {'configured': true, 'connected': false};
  @override Future<Map<String, dynamic>> mailConnect(String provider) async { log.add('connect:$provider'); return {'url': 'https://accounts.example/auth?provider=$provider'}; }
  @override Future<Map<String, dynamic>> mailRecent() async => {'events_week': 3, 'clusters_week': 0, 'kinds': {'reset': 2, 'new_sign_in': 1}};
  @override Future<Map<String, dynamic>> mailDisconnect() async { log.add('disconnect'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> peopleWatch(String displayName, String town, {bool consent = true}) async { log.add('watch:$displayName:$town:$consent'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> drillScripts() async => {'scripts': [
    {'id': 'grandchild_text', 'title': 'A "grandchild in trouble" text', 'kind': 'text', 'text': 'Grandma it\'s me, I\'m in trouble and my phone broke. Please don\'t tell Mom. Can you send \$400 by Zelle?'},
    {'id': 'bank_fraud_call', 'title': 'A "bank fraud department" call', 'channel': 'call', 'how': 'Read this aloud in your best serious voice.',
     'script': 'Hello, this is the fraud department. We see a \$900 charge. To secure your funds, move them to a safe account now.',
     'tells': ['They called you', 'They want a code read back'], 'good_answer': 'Hang up and call the number on the back of the card.'},
    {'id': 'irs_letter', 'title': 'A fake IRS letter', 'kind': 'letter', 'text': 'FINAL NOTICE: pay \$2,340 within 48 hours by gift card or a warrant will be issued.'}]};
  @override Future<Map<String, dynamic>> drillConsent(bool on) async { log.add('consent:$on'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> drillStart(String script, String member) async { log.add('start:$script:$member'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> drillResult(String script, String member, String outcome) async { log.add('result:$script:$member:$outcome'); return {'ok': true, 'message': 'They asked for the family safe word. Perfect.', 'passed': true}; }
  @override Future<Map<String, dynamic>> transparency() async => {'days': 30, 'plain': ['In the last 30 days Guardian ran 29 checks for the family and sent 4 serious alerts.'],
    'blocked': {'phishing': 14, 'gaming_scams': 3, 'tv_scams': 1},
    'holds': {'approved': 2, 'denied': 5, 'expired': 1},
    'alerts': {'pushed': 4, 'refuted': 2, 'verified': 4},
    'checks': [{'kind': 'url', 'n': 22}, {'kind': 'image', 'n': 5}, {'kind': 'docs', 'n': 2}],
    'drills': {'run': 30, 'passed': 30, 'family': 1},
    'retention': [{'store': 'events', 'what': 'kind, category, score, device', 'retention': '30 days'}, {'store': 'court_ledger', 'what': 'claim, verdict, basis', 'retention': '30 days'},
                  {'store': 'Kids', 'what': 'for a message pattern only the category, app and time', 'kept_for': 'message patterns 30 days'}]};
  @override Future<Map<String, dynamic>> devices() async => {'devices': [
    {'ip': '192.168.1.57', 'vendor': 'Wyze', 'label': 'Porch camera', 'last_seen': _now - 900, 'light': 'amber', 'ssid': 'Matthews-Home', 'network': 'main',
     'gaps': ['This camera is on the main network — move it to the IoT/guest network'], 'firmware': '4.36.9.139', 'consent': true, 'default_login_works': true},
    {'ip': '192.168.1.40', 'vendor': 'Roku', 'label': 'Living room TV', 'last_seen': _now - 60, 'light': 'green', 'ssid': 'Matthews-IoT', 'network': 'iot'}]};
  @override Future<Map<String, dynamic>> offboardDevice(String ip) async { log.add('offboard:$ip'); return {'ok': true, 'checklist': ['Factory-reset it', 'Remove it from your accounts', 'Forget the Wi-Fi password on it']}; }
  @override Future<Map<String, dynamic>> deviceFirmware(String ip, String version) async { log.add('firmware:$ip:$version'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> downloadDecision(dynamic id, String decision) async { log.add('decision:$id:$decision'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> accountHealth() async => {'status': 'amber', 'next_action': 'Turn on Find My Device.', 'breaches': 0, 'checklist': [
    {'id': 'port_out_pin', 'text': 'Ask your carrier for a port-out PIN', 'done': true},
    {'id': 'passkeys_top3', 'text': 'Move these to a passkey or authenticator first: Gmail, Chase, Facebook', 'done': false},
    {'id': 'find_my_device', 'done': false}, {'id': 'screen_lock', 'done': true}, {'id': 'sim_pin', 'done': false}]};
  @override Future<Map<String, dynamic>> accountChecklist(String id, bool done) async { log.add('tick:$id:$done'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> kidsProfile() async => {'child': true, 'label': 'Sam', 'purchase_limit': 20, 'patterns_consent': false};
  @override Future<Map<String, dynamic>> setKidsProfile(bool child, {String? label, num? purchaseLimit, bool? patterns}) async { log.add('kids:$child:$patterns'); return {'child': child}; }
  @override Future<Map<String, dynamic>> kidsPatterns() async => {'patterns': [{'id': 'secrecy', 'category': 'secrecy', 'regexes': [r"don'?t tell your parents"]}]};
  @override Future<Map<String, dynamic>> kidsCard() async => {'title': 'Something in that chat is a warning sign', 'lines': ['Someone asked you to keep a secret from your parents.', 'Tell a grown-up you trust. You are not in trouble.']};
  @override Future<Map<String, dynamic>> circle() async => {
    'me': {'id': role == 'owner' ? 1 : 3, 'name': role == 'owner' ? "Mom's phone" : 'Rosa', 'role': role},
    'members': [{'id': 1, 'name': "Mom's phone", 'role': 'owner', 'last_seen': _now - 60, 'you': role == 'owner'},
                {'id': 2, 'name': 'Ben Matthews', 'role': 'verifier', 'last_seen': _now - 5000, 'you': role == 'verifier'},
                {'id': 3, 'name': 'Rosa', 'role': 'caregiver', 'last_seen': _now - 300, 'you': role == 'caregiver'}],
    'requests': [], 'holds_waiting': 1,
    'holds': [{'id': 7, 'ts': _now - 7200, 'device': "Mom's iPad", 'label': 'Fake sign-in or payment page', 'domain': 'secure-paypa1-login.example', 'score': 88, 'reasons': ['Registered 2 days ago']}]};
  @override Future<Map<String, dynamic>> dashboard() async => {};
  @override Future<Map<String, dynamic>> members() async => {'members': [{'device': 'd_mom_7f3a', 'label': "Mom's phone", 'type': 'elder', 'role': 'owner', 'last_seen': _now - 60}]};
  @override Future<Map<String, dynamic>> assuranceCard() async => {};
  @override Future<Map<String, dynamic>> caregiverLog() async => {'log': [{'ts': _now - 600, 'device': 'Rosa', 'action': 'read_payees', 'target': ''}, {'ts': _now - 60, 'device': 'Rosa', 'action': 'viewed_alert', 'target': 'scam call'}]};
  @override Future<Map<String, dynamic>> payQuestions() async => {'questions': [], 'methods': ['other'], 'amounts': ['under_100']};
  @override Future<Map<String, dynamic>> safewordStatus() async => {'set': true};
  @override Future<Map<String, dynamic>> recoveryOptions() async => {'options': [
    {'id': 'paid_card', 'label': 'I paid with a debit or credit card'}, {'id': 'estate_scams', 'label': 'Someone died and the calls started'},
    {'id': 'deed_fraud', 'label': 'I think someone is trying to take my house'}, {'id': 'sextortion', 'label': 'Someone has a private picture and wants money'}]};
  @override Future<Map<String, dynamic>> docsSeason() async => {'tax_season': false, 'checklist': []};
  @override Future<Map<String, dynamic>> appPubkey() async { if (pubkeyMissing) throw ApiError('Not Found'); return pubkeyReply ?? {}; }
  Map<String, dynamic>? latestReply;
  @override Future<Map<String, dynamic>> appLatest(String abi, {String app = 'security'}) async => latestReply ?? {'release': null, 'manifest': null};
}

class FakeAdmin extends AdminApi {
  FakeAdmin(super.api, {this.configured = true}) { server = 'http://127.0.0.1:9'; cookie = 'c'; }
  final bool configured;
  final log = <String>[];
  @override Future<void> load() async {}                                   // keep the fake session; prefs are empty in tests
  @override Future<Map<String, dynamic>> netAudit() async => !configured ? {'configured': false, 'how': 'Set UNIFI_URL and UNIFI_API_KEY on the PC.'} : {'configured': true, 'ts': _now - 3600, 'clients': 14,
    'router_checks': {'guest_isolation_on': {'ok': true, 'why': 'Guests are isolated'}, 'upnp_off': {'ok': false, 'why': 'UPnP is on', 'fix': 'Turn off UPnP in the router app'},
      'wan_admin_off': {'ok': true}, 'firmware_current': {'ok': true}, 'no_iot_port_forwards': {'ok': false, 'why': 'Port 554 is forwarded to the porch camera', 'fix': 'Delete the port forward'}}};
  @override Future<Map<String, dynamic>> deviceConsent(String ip, bool checks) async { log.add('consent:$ip:$checks'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> quarantine(String ip, bool on) async { log.add('q:$ip:$on'); return {'ok': true}; }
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

Future<void> _settle(WidgetTester t) async { await t.pump(const Duration(milliseconds: 100)); await t.pump(const Duration(milliseconds: 600)); }

void main() {
  setUpAll(() => SharedPreferences.setMockInitialValues({}));

  // ------------------------------------------------------------------ #31 signed update manifest
  test('canonical manifest: sorted keys, no spaces', () {
    expect(UpdateInfo.canonicalManifestFor(version: '0.1.0', build: 17, sha256: 'ab' * 32), '{"build":17,"sha256":"${'ab' * 32}","version":"0.1.0"}');
    final info = UpdateInfo.fromJson({'id': 1, 'version': '0.1.0', 'build': 17, 'abi': 'arm64-v8a', 'sha256': 'AB' * 32, 'url': '/x', 'size': 1, 'signature': 'zz'});
    expect(info.canonicalManifest, '{"build":17,"sha256":"${'ab' * 32}","version":"0.1.0"}');   // the hash is lower-cased before signing is checked
    expect(info.signature, 'zz');
    expect(UpdateInfo.fromJson({'id': 1, 'version': '0.1.0', 'build': 17, 'sha256': 'x', 'url': '/x'}).signature, '');
  });

  test('public key decoding: raw base64, SPKI-wrapped, hex, junk', () {
    final raw = List<int>.generate(32, (i) => i);
    expect(Updater.decodePublicKey(base64Encode(raw)), raw);
    final spki = [0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00, ...raw];
    expect(Updater.decodePublicKey(base64Encode(spki)), raw);
    expect(Updater.decodePublicKey(raw.map((b) => b.toRadixString(16).padLeft(2, '0')).join()), raw);
    expect(Updater.decodePublicKey('-----BEGIN PUBLIC KEY-----\n${base64Encode(spki)}\n-----END PUBLIC KEY-----'), raw);
    expect(Updater.decodePublicKey('not a key'), isNull);
    expect(Updater.decodePublicKey(null), isNull);
    expect(Updater.decodePublicKey(base64Encode([1, 2, 3])), isNull);
  });

  test('manifest signature verifies with the right key and fails on any change', () async {
    final alg = Ed25519();
    final pair = await alg.newKeyPair();
    final pub = (await pair.extractPublicKey()).bytes;
    final sha = 'c0ffee${'00' * 29}';
    final msg = utf8.encode(UpdateInfo.canonicalManifestFor(version: '0.1.0', build: 17, sha256: sha));
    final sig = base64Encode((await alg.sign(msg, keyPair: pair)).bytes);
    expect(await Updater.verifyManifest(version: '0.1.0', build: 17, sha256: sha, signatureB64: sig, publicKey: pub), isTrue);
    expect(await Updater.verifyManifest(version: '0.1.0', build: 18, sha256: sha, signatureB64: sig, publicKey: pub), isFalse);     // another build
    expect(await Updater.verifyManifest(version: '0.1.0', build: 17, sha256: 'd' * 64, signatureB64: sig, publicKey: pub), isFalse); // another file
    expect(await Updater.verifyManifest(version: '0.1.0', build: 17, sha256: sha, signatureB64: 'nope', publicKey: pub), isFalse);
    final other = (await (await alg.newKeyPair()).extractPublicKey()).bytes;
    expect(await Updater.verifyManifest(version: '0.1.0', build: 17, sha256: sha, signatureB64: sig, publicKey: other), isFalse);  // another node's key

    // the release check end to end: signed → signed; unsigned with a key → refused; no key published → checksum only
    final a = FakeApi()..pubkeyReply = {'public_key': base64Encode(pub)};
    final u = Updater(a);
    final signed = UpdateInfo.fromJson({'id': 1, 'version': '0.1.0', 'build': 17, 'sha256': sha, 'url': '/x', 'signature': sig});
    expect(await u.verifyRelease(signed), ManifestTrust.signed);
    final unsigned = UpdateInfo.fromJson({'id': 1, 'version': '0.1.0', 'build': 17, 'sha256': sha, 'url': '/x'});
    await expectLater(u.verifyRelease(unsigned), throwsA(isA<ApiError>()));
    final wrong = UpdateInfo.fromJson({'id': 1, 'version': '0.1.0', 'build': 18, 'sha256': sha, 'url': '/x', 'signature': sig});
    await expectLater(u.verifyRelease(wrong), throwsA(isA<ApiError>()));
    final old = Updater(FakeApi()..pubkeyMissing = true);
    expect(await old.verifyRelease(unsigned), ManifestTrust.checksumOnly);
    // the node puts the signature in latest.manifest, next to the release row: check() carries it over
    PackageInfo.setMockInitialValues(appName: 'Security Center', packageName: 'com.guardian.securitycenter', version: '0.1.0', buildNumber: '16', buildSignature: '');
    final n = FakeApi()..latestReply = {'release': {'id': 9, 'version': '9.9.9', 'build': 999, 'abi': 'arm64-v8a', 'sha256': sha, 'url': '/api/app/download/9', 'size': 10},
        'manifest': {'version': '9.9.9', 'build': 999, 'sha256': sha, 'signature': sig, 'algorithm': 'ed25519'}};
    final got = await Updater(n).check();
    expect(got, isNotNull);
    expect(got!.signature, sig);
    expect(got.canonicalManifest, '{"build":999,"sha256":"$sha","version":"9.9.9"}');
  });

  // ------------------------------------------------------------------ pure helpers
  test('transparency, router, device-gap and permission helpers read every shape', () {
    expect(countsOf({'a': 3, 'b': 7}), [('b', 7), ('a', 3)]);
    expect(countsOf([{'category': 'x', 'n': 1}, {'kind': 'y', 'count': 4}]), [('y', 4), ('x', 1)]);
    expect(countsOf(null), isEmpty);
    expect(retentionOf({'events': '30 days'}), [('events', '', '30 days')]);
    expect(retentionOf([{'store': 'receipts', 'what': 'hashes', 'days': 30}]), [('receipts', 'hashes', '30 days')]);
    expect(routerChecksOf({'upnp_off': {'ok': false, 'fix': 'x'}}).single['id'], 'upnp_off');
    expect(routerChecksOf([{'id': 'a', 'ok': true}]).single['ok'], isTrue);
    expect(routerChecksOf({'wan_admin_off': true}).single['ok'], isTrue);
    expect(deviceGaps({'gaps': ['move it']}), ['move it']);
    expect(deviceGaps({'gap': {'text': 'change the password'}}), ['change the password']);
    expect(deviceGaps({'default_login_works': true, 'vendor': 'Wyze'}).single, contains('factory password'));
    expect(deviceGaps({}), isEmpty);
    expect(permissionWords('android.permission.BIND_ACCESSIBILITY_SERVICE'), 'see and tap everything on the screen');
    expect(permissionWords('android.permission.FOO_BAR'), 'foo bar');
    expect(findingWords({'what': 'Not from an app store', 'detail': 'Installed from outside Google Play.', 'weight': 15}), 'Not from an app store. Installed from outside Google Play.');
    expect(findingWords('plain words'), 'plain words');
    expect(verdictColor('danger'), Risk.danger);
    expect(verdictWords('ok', 'Solitaire'), 'Solitaire looks ordinary');
  });

  test('calls: the network verdict in words', () {
    final c = SuspectCall.fromJson({'id': 'c1', 'number': '+1 256 555 0100', 'at': 1, 'verification': 'failed'});
    expect(c.verificationWords, 'The phone network says this number was faked');
    expect(c.toJson()['verification'], 'failed');
    expect(SuspectCall.fromJson({'id': 'c2', 'number': 'x', 'at': 1}).verificationWords, '');
    expect(SuspectCall.fromJson({'id': 'c3', 'number': 'x', 'at': 1, 'verification': 'not_verified'}).verificationWords, 'The phone network could not verify this number');
  });

  testWidgets('calls tab shows the unverified line', (t) async {
    final store = CallStore()..calls.add(SuspectCall(id: 'c1', number: '+1 256 555 0100', at: DateTime.now().millisecondsSinceEpoch - 60000, action: 'allow', category: 'unknown', verification: 'not_verified'));
    await _show(t, 'calls-stir', CallsTab(store: store, api: FakeApi(), onTranscribe: (_) {}), Brightness.light, scaffold: true);
    expect(find.textContaining('could not verify this number'), findsOneWidget);
  });

  // ------------------------------------------------------------------ #4 money
  testWidgets('money: authorised people, add and remove, caregiver reads only', (t) async {
    final a = FakeApi();
    await _show(t, 'money', MoneyScreen(api: a), Brightness.light);
    expect(find.textContaining('Watched when installed: Chase, Venmo'), findsOneWidget);
    expect(await _reach(t, find.textContaining('Known operators: Bitcoin Depot')), findsOneWidget);
    expect(await _reach(t, find.text('Ben Matthews')), findsOneWidget);
    expect(find.textContaining('Power of attorney'), findsOneWidget);
    await t.tap(await _reach(t, find.text('Add')));
    await _settle(t);
    expect(find.text('Add a person allowed near the money'), findsOneWidget);
    await t.enterText(find.byType(TextField).last, 'Cousin Dale');
    await t.tap(find.text('Add and tell the circle'));
    await _settle(t);
    expect(a.log, ['add:Cousin Dale:poa']);
    await t.tap(find.byTooltip('Remove').first);
    await _settle(t);
    await t.tap(find.text('Remove').last);
    await _settle(t);
    expect(a.log.last, 'del:1');
    await _show(t, 'money-caregiver', MoneyScreen(api: FakeApi(), canAdd: false), Brightness.dark);
    expect(await _reach(t, find.textContaining('A caregiver can see this list')), findsOneWidget);
    expect(find.text('Add'), findsNothing);
    expect(find.byTooltip('Remove'), findsNothing);
  });

  // ------------------------------------------------------------------ #5 / #7 accounts extras
  testWidgets('mailbox: connect opens the node\'s auth address; connected shows counts and disconnect; unconfigured says how', (t) async {
    final a = FakeApi();
    Uri? opened;
    await _show(t, 'mail-off', MailboxCard(api: a, open: (u) async { opened = u; return true; }), Brightness.light, scaffold: true);
    expect(find.text('Connect Gmail'), findsOneWidget);
    await t.tap(find.text('Connect Gmail'));
    await _settle(t);
    expect(a.log, ['connect:gmail']);
    expect(opened.toString(), 'https://accounts.example/auth?provider=gmail');
    final b = FakeApi(mailConnected: true);
    await _show(t, 'mail-on', MailboxCard(api: b), Brightness.dark, scaffold: true);
    expect(find.textContaining('Mailbox watched (gmail)'), findsOneWidget);
    expect(find.textContaining('3 matching mails, 0 takeover warnings'), findsOneWidget);
    await t.tap(find.text('Disconnect'));
    await _settle(t);
    await t.tap(find.text('Disconnect').last);
    await _settle(t);
    expect(b.log, ['disconnect']);
    await _show(t, 'mail-unconfigured', MailboxCard(api: FakeApi(mailConfigured: false)), Brightness.light, scaffold: true);
    expect(find.textContaining('GMAIL_CLIENT_ID'), findsOneWidget);
    expect(find.text('Connect Gmail'), findsNothing);
  });

  testWidgets('impersonation watch asks for consent, name and town, then posts', (t) async {
    final a = FakeApi();
    await _show(t, 'people-watch', ImpersonationWatchTile(api: a), Brightness.light, scaffold: true);
    await t.tap(find.byType(Switch));
    await _settle(t);
    expect(find.text('Watch for someone pretending to be me'), findsWidgets);
    await t.enterText(find.byType(TextField).first, 'Mary Matthews');
    await t.enterText(find.byType(TextField).last, 'Huntsville');
    await t.tap(find.text('I consent, watch for me'));
    await _settle(t);
    expect(a.log, ['watch:Mary Matthews:Huntsville:true']);
    expect(find.textContaining('Watching for "Mary Matthews Huntsville"'), findsOneWidget);
  });

  // ------------------------------------------------------------------ #27 drills
  testWidgets('drill consent toggles through the api', (t) async {
    final a = FakeApi();
    await _show(t, 'drill-consent', DrillConsentTile(api: a), Brightness.light, scaffold: true);
    await t.tap(find.byType(Switch));
    await _settle(t);
    expect(a.log, ['consent:true']);
    expect(find.textContaining('may practise a pretend scam with you'), findsOneWidget);
  });

  testWidgets('run a drill: member, script, start, outcome', (t) async {
    final a = FakeApi();
    await _show(t, 'drill', RunDrillScreen(api: a, members: const [{'name': "Mom's phone"}]), Brightness.light);
    expect(find.text("Mom's phone"), findsOneWidget);                                            // the only member is preselected
    await t.tap(await _reach(t, find.text('A "bank fraud department" call')));
    await _settle(t);
    expect(await _reach(t, find.textContaining('move them to a safe account')), findsOneWidget);
    expect(await _reach(t, find.text('The tells to point out afterwards')), findsOneWidget);
    expect(find.textContaining('The right move: Hang up'), findsOneWidget);
    await t.tap(await _reach(t, find.text('Start: I am reading this to them now')));
    await _settle(t);
    expect(a.log, ['start:bank_fraud_call:Mom\'s phone']);
    await t.tap(await _reach(t, find.text('Asked for the safe word')));
    await _settle(t);
    await t.tap(await _reach(t, find.text('Record the outcome')));
    await _settle(t);
    expect(a.log.last, 'result:bank_fraud_call:Mom\'s phone:used_safe_word');
    expect(find.textContaining('Recorded. They asked for the family safe word.'), findsOneWidget);
  });

  // ------------------------------------------------------------------ #32 transparency
  testWidgets('transparency: blocked, holds, alerts, checks, drills, retention', (t) async {
    await _show(t, 'transparency', TransparencyScreen(api: FakeApi()), Brightness.light);
    expect(find.text('In plain words'), findsOneWidget);
    expect(find.textContaining('ran 29 checks for the family'), findsOneWidget);
    expect(await _reach(t, find.text('Blocked, by kind')), findsOneWidget);
    expect(find.text('phishing'), findsOneWidget);
    expect(await _reach(t, find.text('Held sites decided')), findsOneWidget);
    expect(await _reach(t, find.text('Refuted by the court')), findsOneWidget);
    expect(await _reach(t, find.text('Checks you asked for')), findsOneWidget);
    expect(await _reach(t, find.textContaining('30 drills, 30 passed, 1 family drill in person')), findsOneWidget);
    expect(await _reach(t, find.text('What is stored, and for how long')), findsOneWidget);
    expect(await _reach(t, find.text('court ledger')), findsOneWidget);
    expect(find.textContaining('Kept for: 30 days'), findsWidgets);
    expect(await _reach(t, find.textContaining('Kept for: message patterns 30 days')), findsOneWidget);
  });

  // ------------------------------------------------------------------ #19 / #16 / #17 / #18 devices + router
  testWidgets('devices: SSID line, gap, firmware, consent state, offboard with checklist', (t) async {
    final a = FakeApi(); final admin = FakeAdmin(a);
    await _show(t, 'devices-p3', HomeDevicesScreen(api: a, admin: admin), Brightness.light);
    expect(find.text('Router checks'), findsOneWidget);
    expect(find.textContaining('Wi-Fi "Matthews-Home" · main network'), findsOneWidget);
    expect(find.textContaining('move it to the IoT/guest network'), findsOneWidget);
    expect(find.text('Firmware 4.36.9.139'), findsOneWidget);
    expect(find.textContaining('The factory password still works'), findsOneWidget);
    await t.tap(find.byTooltip('More').first);
    await _settle(t);
    await t.tap(find.text('It left the house'));
    await _settle(t);
    expect(find.text('Has Porch camera left the house?'), findsOneWidget);
    await t.tap(find.text('Yes, it left'));
    await _settle(t);
    expect(a.log, ['offboard:192.168.1.57']);
    expect(find.text('Porch camera is off the network'), findsOneWidget);
    expect(find.textContaining('Factory-reset it'), findsOneWidget);
  });

  testWidgets('devices: firmware entry and the consent toggle through the admin session', (t) async {
    final a = FakeApi(); final admin = FakeAdmin(a);
    await _show(t, 'devices-fw', HomeDevicesScreen(api: a, admin: admin), Brightness.dark);
    await _reach(t, find.text('Living room TV'));                       // the list builds lazily: bring the TV's row on screen
    await t.tap(find.byTooltip('More').last);
    await _settle(t);
    await t.tap(find.text('Firmware version'));
    await _settle(t);
    await t.enterText(find.byType(TextField), '12.5.0');
    await t.tap(find.text('Save'));
    await _settle(t);
    expect(a.log, ['firmware:192.168.1.40:12.5.0']);
    // the TV's consent tile is the one still offering the check (the camera's already ran); bring all of it on screen first
    final consentWords = await _reach(t, find.textContaining("Lets Guardian at home try the maker's factory login"));
    await t.ensureVisible(consentWords);
    await t.pump(const Duration(milliseconds: 400));
    await t.tap(consentWords);
    await _settle(t);
    expect(find.text('Try the factory password once?'), findsOneWidget);
    await t.tap(find.text('Yes, check it once'));
    await _settle(t);
    expect(admin.log, ['consent:192.168.1.40:true']);
  });

  testWidgets('router checks: five checks in words, fixes for the failing ones; unconfigured says how', (t) async {
    await _show(t, 'router', RouterChecklistScreen(admin: FakeAdmin(FakeApi())), Brightness.light);
    expect(find.text('3 of 5 checks pass'), findsOneWidget);
    for (final w in kRouterCheckWords.values) { expect(await _reach(t, find.text(w)), findsOneWidget, reason: w); }
    expect(find.textContaining('Fix: Turn off UPnP'), findsOneWidget);
    expect(find.textContaining('14 devices seen on the router'), findsOneWidget);
    await _show(t, 'router-unconfigured', RouterChecklistScreen(admin: FakeAdmin(FakeApi(), configured: false)), Brightness.dark);
    expect(find.textContaining('UNIFI_URL'), findsOneWidget);
  });

  // ------------------------------------------------------------------ #11 install card
  testWidgets('install card: findings, powers in words, keep posts the decision', (t) async {
    final a = FakeApi();
    await _show(t, 'install-card', AppInstallCardScreen(api: a, card: const {'id': 44, 'package': 'com.example.helper', 'label': 'PC Helper', 'verdict': 'danger',
        'advice': 'If someone on the phone asked you to install this, hang up and delete it.', 'findings': ['It wants to read your texts and control the screen'],
        'permissions': ['android.permission.READ_SMS', 'android.permission.BIND_ACCESSIBILITY_SERVICE'], 'installer': 'com.android.chrome', 'signed_by_store': false}), Brightness.light);
    expect(find.text('PC Helper asks for powers scam apps use'), findsOneWidget);
    expect(find.textContaining('Installed by com.android.chrome, not the Play Store'), findsOneWidget);
    expect(find.textContaining('read your text messages, see and tap everything on the screen'), findsOneWidget);
    expect(find.text('Delete it'), findsOneWidget);
    await t.tap(find.text('Keep it'));
    await _settle(t);
    expect(a.log, ['decision:44:keep']);
    expect(find.textContaining('Kept.'), findsOneWidget);
  });

  // ------------------------------------------------------------------ #9 voicemail
  testWidgets('voicemail flow explains the three steps', (t) async {
    await _show(t, 'voicemail', VoicemailCheckScreen(api: FakeApi(), path: '/tmp/none.audio'), Brightness.light);
    expect(find.text('Play it near the phone\'s microphone'), findsOneWidget);
    expect(await _reach(t, find.text('Play the voicemail')), findsOneWidget);
    expect(await _reach(t, find.text('Start listening')), findsOneWidget);
    await _show(t, 'voicemail-nopath', VoicemailCheckScreen(api: FakeApi()), Brightness.dark);
    expect(find.textContaining('Open the voicemail in your phone or voicemail app'), findsOneWidget);
    expect(await _reach(t, find.text('Start listening')), findsOneWidget);
    expect(find.text('Play the voicemail'), findsNothing);
  });

  // ------------------------------------------------------------------ #23 caregiver role, #27 verifier drill entry
  testWidgets('circle: a caregiver reads but does not decide; the owner sees the caregiver log; a verifier can run a drill', (t) async {
    final c = FakeApi(role: 'caregiver'); final cm = CircleModel(c); await cm.refresh();
    expect(cm.isCaregiver, isTrue); expect(cm.canDecide, isFalse); expect(cm.roleLabel, 'Caregiver');
    await _show(t, 'circle-caregiver', CircleTab(api: c, model: cm, onJoin: () {}), Brightness.light, scaffold: true);
    expect(find.text('Caregiver'), findsWidgets);
    expect(find.text('Waiting for the family'), findsOneWidget);
    expect(find.text('A family member decides this one.'), findsOneWidget);
    expect(find.text('Keep blocked'), findsNothing);
    expect(find.text('Add'), findsNothing);
    expect(find.text('Run a drill'), findsNothing);

    final o = FakeApi(); final om = CircleModel(o); await om.refresh();
    expect(om.caregiverLog.length, 2);
    await _show(t, 'circle-owner-log', CircleTab(api: o, model: om, onJoin: () {}), Brightness.dark, scaffold: true);
    expect(await _reach(t, find.text('What the caregiver did')), findsOneWidget);
    expect(find.text('Viewed alert · scam call'), findsOneWidget);
    expect(find.text('Caregiver (reads, does not decide) · seen 5 min ago'), findsOneWidget);

    final v = FakeApi(role: 'verifier'); final vm = CircleModel(v); await vm.refresh();
    expect(vm.drillable.map((m) => m['name']), ["Mom's phone"]);
    expect(vm.drillable.single['device'], 'd_mom_7f3a');                          // the key the node knows the phone by
    await _show(t, 'circle-verifier-drill', CircleTab(api: v, model: vm, onJoin: () {}), Brightness.light, scaffold: true);
    expect(await _reach(t, find.text('Keep blocked')), findsOneWidget);
    expect(await _reach(t, find.text('Run a drill')), findsOneWidget);
  });

  test('caregiver log words', () {
    expect(CircleTab.caregiverActionWords({'action': 'read_payees'}), 'Read payees');
    expect(CircleTab.caregiverActionWords({'action': 'viewed_alert', 'target': 'scam call'}), 'Viewed alert · scam call');
    expect(CircleTab.caregiverActionWords({}), 'Something');
  });

  // ------------------------------------------------------------------ #12 lost-phone items, #25 kids consent, protect sections
  testWidgets('account checklist renders the lost-phone items from the node with fallback words', (t) async {
    final a = FakeApi();
    await _show(t, 'account-p3', AccountChecklistScreen(api: a), Brightness.light);
    expect(find.textContaining('Move these to a passkey or authenticator first: Gmail, Chase, Facebook'), findsOneWidget);
    expect(find.textContaining('Turn on Find My Device'), findsWidgets);
    expect(find.textContaining('Set a SIM PIN'), findsOneWidget);
    expect(await _reach(t, find.text('If you lose this phone')), findsOneWidget);
    await t.tap(await _reach(t, find.textContaining('Set a SIM PIN')));
    await _settle(t);
    expect(a.log, ['tick:sim_pin:true']);
  });

  testWidgets('child panel: the pattern-check consent toggle asks first, then saves', (t) async {
    final a = FakeApi();
    await _show(t, 'child-patterns', ChildPhonePanel(api: a), Brightness.light, scaffold: true);
    await _settle(t);
    expect(find.text('Check messages for grooming patterns'), findsOneWidget);
    await t.tap(find.byType(Switch).last);
    await _settle(t);
    expect(find.text('Check messages for grooming patterns?'), findsOneWidget);
    expect(find.textContaining('never the words'), findsOneWidget);
    await t.tap(find.text('I consent'));
    await _settle(t);
    expect(a.log, ['kids:true:true']);
    await _show(t, 'kid-card-pattern', KidCardScreen(api: a, kind: 'pattern'), Brightness.dark);
    expect(find.text('Something in that chat is a warning sign'), findsOneWidget);
    expect(find.textContaining('not your fault'), findsOneWidget);
    await _show(t, 'kid-card-node', KidCardScreen(api: a, kind: 'pattern', initial: const {'title': "Something about that message looks like a scam. Here's why.",
        'lines': ['Anyone who asks you to keep a secret from your parents is the biggest warning sign there is.']}), Brightness.light);
    expect(find.text("Something about that message looks like a scam. Here's why."), findsOneWidget);
    expect(find.textContaining('biggest warning sign'), findsOneWidget);
  });

  testWidgets('protect screen: Money and Your accounts sections; new playbooks appear from the node', (t) async {
    await _show(t, 'protect-p3', ProtectScreen(api: FakeApi()), Brightness.light);
    // top to bottom, since the list builds lazily and _reach only scrolls down: the recovery playbooks come first
    for (final x in ['Someone died and the calls started', 'Someone has a private picture and wants money']) {
      expect(await _reach(t, find.text(x)), findsOneWidget, reason: x);
    }
    expect(await _reach(t, find.text('Bank and payment alerts, crypto ATM warnings, and the people allowed near the money')), findsOneWidget);
    expect(find.text('Money'), findsWidgets);                                      // the section header and/or the tool row, whichever is built
    for (final x in ['Your accounts', 'Account health', 'Watch my mailbox for account takeovers', 'Watch for someone pretending to be me']) {
      expect(await _reach(t, find.text(x)), findsOneWidget, reason: x);
    }
  });
}
