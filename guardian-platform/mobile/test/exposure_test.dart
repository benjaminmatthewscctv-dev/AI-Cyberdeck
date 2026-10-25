// Part 7 (CONTRACT-PART7.md, phone): Protect → My exposure. The home PC is a fake Api, links go to a fake opener, the
// Android side ("securitycenter/phonechecks") is a fake channel and Have I Been Pwned is a fake http client: no network.
// Every screen must lay out at a phone size, light and dark.
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:image/image.dart' as img;
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/api.dart';
import 'package:security_center/g2/exposure.dart';
import 'package:security_center/g2/exposure_tools.dart';
import 'package:security_center/g2/presence.dart';
import 'package:security_center/g2/protect_grid.dart';
import 'package:security_center/messages.dart';
import 'package:security_center/theme.dart';

Map<String, dynamic> _view({int openFindings = 2}) => {
  'score': 62,
  'summary': {'breaches': 1, 'pastes': 1, 'brokers_open': 2, 'profiles': 0, 'fixed': 1},
  'identifiers': [
    {'id': 'e1', 'kind': 'email', 'label': 'bob@gmail.com', 'verified': true, 'verified_how': 'code'},   // unmasked on purpose
    {'id': 'p1', 'kind': 'phone', 'label': '•••-0142', 'verified': false},
    {'id': 'e2', 'kind': 'email', 'label': 'b•••@work.example', 'verified': false, 'verified_how': ''},
  ],
  'findings': [
    if (openFindings > 0) {'id': 'f1', 'kind': 'paste', 'title': 'Your email was posted on a paste site', 'severity': 'high', 'status': 'open',
        'url': 'https://haveibeenpwned.com/Paste/abc', 'details_json': jsonEncode({'security_url': 'https://accounts.example.com/security'}),
        'steps': ['Change that password today.', 'Turn on 2-step sign-in.'], 'found_ts': 1760000000},
    if (openFindings > 1) {'id': 'f2', 'kind': 'breach', 'title': 'ExampleShop breach', 'severity': 2, 'status': 'fixing'},
    {'id': 'f3', 'kind': 'breach', 'title': 'OldForum breach', 'severity': 'low', 'status': 'fixed'},
  ],
  'next_steps': [{'text': 'Change the password that was posted', 'finding_id': 'f1'},
      {'text': 'Type the code we emailed to b•••@work.example to confirm it is yours.', 'action': 'verify', 'identifier_id': 'e2'}, 'Ask Spokeo to remove you'],
  'last_scan': 1760000000,
  'circle_ok': false,
};

final _brokers = [
  {'id': 'spokeo', 'name': 'Spokeo', 'search_url': 'https://www.spokeo.com/Mary-Johnson/Alabama/Madison', 'optout_url': 'https://www.spokeo.com/optout',
      'steps': ['Find your listing.', 'Paste its address into the opt-out page.'], 'status': 'not_checked', 'missing': []},
  {'id': 'whitepages', 'name': 'Whitepages', 'search_url': 'https://www.whitepages.com/name/Mary-Johnson/Madison-AL', 'optout_url': 'https://www.whitepages.com/suppression-requests', 'status': 'gone'},
  {'id': 'radaris', 'name': 'Radaris', 'search_url': 'https://radaris.com/p/Mary/Johnson/', 'status': 'check_again', 'status_ts': 1752000000},
];
final _searches = [
  {'id': 'google_results_about_you', 'name': 'Google — Results about you', 'url': 'https://myactivity.google.com/results-about-you',
      'steps': ['Sign in and ask Google to show you results with your contact details.'], 'links': [{'label': 'Removal request form', 'url': 'https://support.google.com/websearch/troubleshooter/9685456'}]},
];

class FakeApi extends Api {
  FakeApi({Map<String, dynamic>? view, this.addReply, this.scanSteps = 2, this.scanError, this.consentError = false})
      : view = view ?? _view() { servers = ['https://guardian.home.example']; token = 'gd_test'; }
  Map<String, dynamic> view; final Map<String, dynamic>? addReply; final int scanSteps; final String? scanError; final bool consentError;
  final log = <String>[];
  int _polls = 0;
  @override Future<Map<String, dynamic>> exposure({String? member, String? presence}) async { log.add(member == null ? 'get' : 'get:$member:$presence'); return view; }
  @override Future<Map<String, dynamic>> exposureBrokers({String? member, String? presence}) async => {'brokers': _brokers, 'searches': _searches, 'progress': {'checked': 2, 'total': 3}};
  @override Future<Map<String, dynamic>> exposureAdd(String kind, String value, {String? label}) async {
    log.add('add:$kind:$value');
    return kind == 'email' ? (addReply ?? {'identifier': {'id': 'e9', 'kind': 'email', 'label': 'm•••@example.com', 'verified': false, 'verified_how': 'pending'},
        'verification': {'method': 'email_code', 'verified': false, 'sent': true, 'digits': 6}})
        : {'identifier': {'id': 'x$kind', 'kind': kind, 'verified': true, 'verified_how': 'own_phone'}, 'verification': null};
  }
  @override Future<Map<String, dynamic>> exposureVerify(Object id, String code, {bool resend = false}) async {
    if (resend) { log.add('resend:$id'); return {'verified': false, 'verification': {'method': 'email_code', 'message': 'We emailed a new code.'}}; }
    log.add('verify:$id:$code');
    if (code != '123456') throw ApiError('That code does not match. 4 tries left.');
    return {'verified': true, 'verified_how': 'code', 'message': 'Thank you — the email is confirmed.'};
  }
  @override Future<void> exposureRemove(Object id) async { log.add('remove:$id'); }
  @override Future<Map<String, dynamic>> exposureScan({String? member, String? presence}) async {
    log.add('scan');
    if (scanError != null) throw ApiError(scanError!);
    return {'scan_id': 's1', 'status': 'running', 'identifiers': 3, 'skipped': []};
  }
  @override Future<Map<String, dynamic>> exposureScanStatus(Object id) async {
    _polls++; log.add('scan_status');
    return _polls >= scanSteps ? {'scan_id': 's1', 'status': 'done', 'finished': 1760000100, 'progress': {'done': scanSteps, 'total': scanSteps}}
        : {'scan_id': 's1', 'status': 'running', 'finished': null, 'progress': {'done': _polls, 'total': scanSteps}};
  }
  @override Future<Map<String, dynamic>> exposureFinding(Object id, String status, {String? reason}) async {
    log.add('finding:$id:$status${reason == null ? '' : ':$reason'}'); return {'ok': true};
  }
  @override Future<Map<String, dynamic>> exposureBroker(Object id, String status) async { log.add('broker:$id:$status'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> exposureConsent(bool circleOk, {String? presence}) async {
    log.add('consent:$circleOk${presence == null ? '' : ':$presence'}');
    if (consentError) throw ApiError('Only you can change this, from your own phone.');
    return {'circle_ok': circleOk};
  }
  @override Future<Map<String, dynamic>> exposureCatalog() async => {'entries': [
    {'id': 'google_review', 'name': 'Google account review', 'kind': 'google', 'url': 'https://myaccount.google.com/security-checkup',
        'steps': ['Run the Security Checkup.', {'text': 'Remove devices you do not know.', 'url': 'https://myaccount.google.com/device-activity'}], 'source': 'https://myaccount.google.com'},
    {'id': 'lockdown', 'name': 'Password lockdown order', 'kind': 'account', 'steps': ['Email first.', 'Then banks: see https://example.org/banks.']},
    {'id': 'spokeo', 'name': 'Spokeo', 'kind': 'broker', 'steps': ['x']},              // brokers are not guides
  ]};
  // everything else the Protect grid asks for
  @override Future<Map<String, dynamic>> accountHealth() async => {'status': 'green'};
  @override Future<Map<String, dynamic>> payStatus() async => {};
  @override Future<Map<String, dynamic>> safewordStatus() async => {'set': true};
  @override Future<Map<String, dynamic>> computers() async => {'computers': []};
  @override Future<Map<String, dynamic>> devices() async => {'devices': []};
}

class FakeOpener {
  final opened = <String>[];
  Future<bool> call(Uri u) async { opened.add(u.toString()); return true; }
}

Future<void> _show(WidgetTester tester, Widget child, {Brightness b = Brightness.light}) async {
  tester.view.physicalSize = const Size(412, 915) * 2;
  tester.view.devicePixelRatio = 2;
  addTearDown(tester.view.reset);
  await tester.pumpWidget(MaterialApp(key: UniqueKey(), debugShowCheckedModeBanner: false, theme: appTheme(b), builder: largerText, home: child));
  await tester.pump(const Duration(milliseconds: 300));
  await tester.pump(const Duration(milliseconds: 300));
  expect(tester.takeException(), isNull);
}

/// A home with a button that pushes [screen], so the screen can pop itself.
Widget _launcher(Widget screen) => Builder(builder: (c) => Scaffold(body: Center(child: TextButton(onPressed: () => Navigator.of(c).push(MaterialPageRoute(builder: (_) => screen)), child: const Text('go')))));

/// An EXIF rational (the image package does not export its Rational type).
_r(int n, int d) => img.IfdValueRational(n, d).toRational();

Future<void> _settle(WidgetTester t) async { for (var i = 0; i < 4; i++) { await t.pump(const Duration(milliseconds: 250)); } }

Future<void> _reveal(WidgetTester t, Finder f) async {
  if (f.evaluate().isEmpty) await t.scrollUntilVisible(f, 200, scrollable: find.byType(Scrollable).first);
}

Future<void> _tap(WidgetTester t, Finder f) async {
  await _reveal(t, f);
  await t.ensureVisible(f);
  await t.pump();
  await t.tap(f);
  await _settle(t);
}

/// The fingerprint step-up, faked (Part 8B: switching the circle consent on needs it).
class _Presence implements Presence {
  final asked = <String>[];
  @override
  Future<String?> token(BuildContext context, Api api, String action, {String? why}) async { asked.add(action); return 'pt_$action'; }
  @override
  Future<bool?> enrolled() async => true;
  @override
  Future<String?> enrol(Api api) async => null;
  @override
  Future<bool> approve(BuildContext context, Api api, Map<String, dynamic> challenge) async => true;
}

void main() {
  setUp(() { SharedPreferences.setMockInitialValues({}); Presence.instance = _Presence(); });

  testWidgets('score ring, findings grouped by kind with a severity, identifiers always masked, and no free-text search', (t) async {
    await _show(t, ExposureScreen(api: FakeApi(), opener: FakeOpener().call));
    expect(find.byKey(const ValueKey('exposure-score')), findsOneWidget);
    expect(find.text('62'), findsOneWidget);
    expect(find.text('2 things to fix'), findsOneWidget);
    for (final s in ['Posted publicly', 'Data breaches']) { await _reveal(t, find.text(s)); expect(find.text(s), findsOneWidget); }
    expect(find.textContaining('Act now'), findsOneWidget);
    await _reveal(t, find.textContaining('Working on it'));
    expect(find.textContaining('Working on it'), findsOneWidget);
    expect(find.byType(TextField), findsNothing);                                 // nothing to type a person into
    await _reveal(t, find.text('b•••@gmail.com'));
    expect(find.text('b•••@gmail.com'), findsOneWidget);                          // the reply's full address is masked here
    expect(find.text('bob@gmail.com', skipOffstage: false), findsNothing);
    expect(find.text('Enter code', skipOffstage: false), findsOneWidget);         // the unconfirmed work email
    await _reveal(t, find.byKey(const ValueKey('broker-summary')));
    expect(find.text('1 of 3 sites checked'), findsOneWidget);
    expect(find.text('1 to check again'), findsOneWidget);
  });

  testWidgets('a finding: plain steps, the exact links open, then "I did this"', (t) async {
    final api = FakeApi(); final opener = FakeOpener();
    await _show(t, ExposureScreen(api: api, opener: opener.call));
    await _tap(t, find.byKey(const ValueKey('finding-f1')));
    expect(find.text('Change that password today.'), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('finding-link-https://accounts.example.com/security')));
    expect(opener.opened, ['https://accounts.example.com/security']);
    expect(api.log, contains('finding:f1:fixing'));
    await _tap(t, find.byKey(const ValueKey('finding-fixed')));
    expect(api.log, contains('finding:f1:fixed'));
  });

  testWidgets('"Not me" and "Ignore" dismiss a finding', (t) async {
    final api = FakeApi();
    await _show(t, ExposureScreen(api: api, opener: FakeOpener().call));
    await _tap(t, find.byKey(const ValueKey('finding-f1')));
    await _tap(t, find.byKey(const ValueKey('finding-notme')));
    expect(api.log, contains('finding:f1:ignored:not_me'));
    await _tap(t, find.byKey(const ValueKey('finding-f2')));
    await _tap(t, find.byKey(const ValueKey('finding-ignore')));
    expect(api.log, contains('finding:f2:ignored'));
  });

  testWidgets('add an email: the 6-digit code from the email confirms it', (t) async {
    final api = FakeApi();
    await _show(t, _launcher(AddExposureScreen(api: api)));
    await _tap(t, find.text('go'));
    await t.enterText(find.byKey(const ValueKey('exposure-value')), 'mary@example.com');
    await _tap(t, find.byKey(const ValueKey('exposure-add-save')));
    expect(api.log, contains('add:email:mary@example.com'));
    expect(find.textContaining('m•••@example.com'), findsOneWidget);              // the dialog names it masked
    await t.enterText(find.byKey(const ValueKey('exposure-code')), '111111');
    await _tap(t, find.byKey(const ValueKey('exposure-code-ok')));
    expect(find.text('That code does not match. 4 tries left.'), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('exposure-code-resend')));
    expect(api.log, contains('resend:e9'));
    await t.enterText(find.byKey(const ValueKey('exposure-code')), '123456');
    await _tap(t, find.byKey(const ValueKey('exposure-code-ok')));
    expect(api.log, contains('verify:e9:123456'));
    expect(find.text('go'), findsOneWidget);                                       // back where it started
  });

  testWidgets('without email at home the address is self-declared: breach lists only', (t) async {
    final api = FakeApi(addReply: {'identifier': {'id': 'e9', 'kind': 'email', 'verified': false, 'verified_how': 'self_declared'},
        'verification': {'method': 'self_declared', 'verified': false, 'message': 'Guardian cannot send email from this home PC yet, so this address is self-declared.'}});
    await _show(t, _launcher(AddExposureScreen(api: api)));
    await _tap(t, find.text('go'));
    await t.enterText(find.byKey(const ValueKey('exposure-value')), 'mary@example.com');
    await _tap(t, find.byKey(const ValueKey('exposure-add-save')));
    expect(find.text('Checked for breaches only'), findsOneWidget);
    expect(find.textContaining('self-declared'), findsOneWidget);
    expect(api.log.where((l) => l.startsWith('verify')), isEmpty);
  });

  testWidgets('name + city are two identifiers; a bad email is refused before anything is sent', (t) async {
    final api = FakeApi();
    await _show(t, _launcher(AddExposureScreen(api: api)));
    await _tap(t, find.text('go'));
    await t.enterText(find.byKey(const ValueKey('exposure-value')), 'not an email');
    await _tap(t, find.byKey(const ValueKey('exposure-add-save')));
    expect(find.byKey(const ValueKey('exposure-add-error')), findsOneWidget);
    expect(api.log, isEmpty);
    await _tap(t, find.byKey(const ValueKey('kind-name')));
    await t.enterText(find.byKey(const ValueKey('exposure-value')), 'Mary Johnson');
    await t.enterText(find.byKey(const ValueKey('exposure-city')), 'Madison, AL');
    await _tap(t, find.byKey(const ValueKey('exposure-add-save')));
    expect(api.log, ['add:name:Mary Johnson', 'add:city_state:Madison, AL']);
  });

  testWidgets('people-search checklist: open the search, mark it, progress moves; 90-day re-checks come first', (t) async {
    final api = FakeApi(); final opener = FakeOpener();
    await _show(t, BrokersScreen(api: api, opener: opener.call));
    expect(find.text('1 of 3 checked'), findsOneWidget);
    expect(find.text('Check again'), findsWidgets);
    await _tap(t, find.byKey(const ValueKey('broker-search-spokeo')));
    expect(opener.opened, ['https://www.spokeo.com/Mary-Johnson/Alabama/Madison']);
    await _tap(t, find.byKey(const ValueKey('broker-spokeo-requested')));
    expect(api.log, contains('broker:spokeo:requested'));
    await t.scrollUntilVisible(find.byKey(const ValueKey('broker-progress')), -200, scrollable: find.byType(Scrollable).first);
    expect(find.text('2 of 3 checked'), findsOneWidget);
    await _reveal(t, find.byKey(const ValueKey('search-google_results_about_you')));
    await _tap(t, find.text('Removal request form'));
    expect(opener.opened.last, 'https://support.google.com/websearch/troubleshooter/9685456');
  });

  testWidgets('a "most important" step can open the email-code step for that address', (t) async {
    final api = FakeApi();
    await _show(t, ExposureScreen(api: api, opener: FakeOpener().call));
    await _tap(t, find.textContaining('Type the code we emailed'));
    expect(find.byKey(const ValueKey('exposure-code')), findsOneWidget);
    await t.enterText(find.byKey(const ValueKey('exposure-code')), '123456');
    await _tap(t, find.byKey(const ValueKey('exposure-code-ok')));
    expect(api.log, contains('verify:e2:123456'));
  });

  testWidgets('"Let my circle check my exposure" is the member\'s own switch; a refusal puts it back', (t) async {
    final api = FakeApi();
    await _show(t, ExposureScreen(api: api, opener: FakeOpener().call));
    await _tap(t, find.byKey(const ValueKey('exposure-consent')));
    expect(api.log, contains('consent:true:pt_covered_consent'));            // switching on asks for the fingerprint
    expect(t.widget<SwitchListTile>(find.byKey(const ValueKey('exposure-consent'))).value, true);
    final no = FakeApi(consentError: true);
    await _show(t, ExposureScreen(key: UniqueKey(), api: no, opener: FakeOpener().call));
    await _tap(t, find.byKey(const ValueKey('exposure-consent')));
    expect(t.widget<SwitchListTile>(find.byKey(const ValueKey('exposure-consent'))).value, false);
    expect(find.textContaining('Only you can change this'), findsOneWidget);
  });

  testWidgets('Scan now shows progress until the node says done, then reloads', (t) async {
    final api = FakeApi(scanSteps: 3);
    await _show(t, ExposureScreen(api: api, opener: FakeOpener().call, pollEvery: const Duration(milliseconds: 100)));
    await t.tap(find.byKey(const ValueKey('exposure-scan')));
    await t.pump(); await t.pump(const Duration(milliseconds: 150));
    expect(find.byKey(const ValueKey('exposure-scan-line')), findsOneWidget);
    for (var i = 0; i < 10; i++) { await t.pump(const Duration(milliseconds: 150)); }
    expect(api.log.where((l) => l == 'scan_status').length, 3);
    expect(find.text('Check finished.'), findsOneWidget);
    expect(api.log.where((l) => l == 'get').length, greaterThanOrEqualTo(2));
    await _show(t, ExposureScreen(key: UniqueKey(), api: FakeApi(scanError: 'Checked already today. The next full check can run tomorrow.'), opener: FakeOpener().call));
    await _tap(t, find.byKey(const ValueKey('exposure-scan')));
    expect(find.textContaining('Checked already today'), findsOneWidget);
  });

  testWidgets('Today card only while something is open; Protect has the tile; phone size, light and dark', (t) async {
    await _show(t, Scaffold(body: ExposureTodayCard(api: FakeApi(), onOpen: () {}, view: ExposureView.fromMap(_view(openFindings: 0)))));
    expect(find.byKey(const ValueKey('exposure-today')), findsNothing);
    var opened = 0;
    await _show(t, Scaffold(body: ExposureTodayCard(key: UniqueKey(), api: FakeApi(), onOpen: () => opened++)));
    expect(find.text('2 things about you are exposed online'), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('exposure-today')));
    expect(opened, 1);
    for (final b in Brightness.values) {
      await _show(t, Scaffold(body: ProtectGrid(api: FakeApi(), messages: MessageStore(), open: (_) {}, status: ProtectStatus()..exposure = ExposureView.fromMap(_view()))), b: b);
      await _reveal(t, find.text('My exposure'));
      expect(find.text('2 to fix'), findsOneWidget);
      await _show(t, ExposureScreen(key: UniqueKey(), api: FakeApi(), opener: FakeOpener().call), b: b);
      await _show(t, BrokersScreen(key: UniqueKey(), api: FakeApi(), opener: FakeOpener().call), b: b);
      await _show(t, const PasswordCheckScreen(), b: b);
      await _show(t, const ForwardingCheckScreen(android: true), b: b);
      await _show(t, GuidesScreen(key: UniqueKey(), api: FakeApi()), b: b);
    }
  });

  test('masking, severities and replies read defensively', () {
    expect(maskIdentifier('email', 'bob@gmail.com'), 'b•••@gmail.com');
    expect(maskIdentifier('phone', '+1 (256) 555-0142'), '•••-0142');
    expect(maskIdentifier('username', '@marysews'), 'm•••s');
    expect(maskIdentifier('name', 'Mary Johnson'), 'M••• J•••');
    expect(maskIdentifier('email', 'b•••@gmail.com'), 'b•••@gmail.com');
    expect(severityOf('critical'), ExpSeverity.high);
    expect(severityOf(2), ExpSeverity.medium);
    expect(severityOf(85), ExpSeverity.high);
    expect(severityOf(null), ExpSeverity.low);
    final f = ExposureFinding.fromMap({'id': 1, 'kind': 'profile', 'url': 'javascript:alert(1)', 'details': {'delete_url': 'https://site.example/delete'}});
    expect(f.links.map((l) => l.uri.toString()), ['https://site.example/delete']);   // only real web links
    expect(f.steps.first, contains('delete it'));
    final v = ExposureView.fromMap({'score': '140', 'summary': 'odd', 'findings': 'nope', 'next_steps': [1, null]});
    expect(v.score, 100);
    expect(v.findings, isEmpty);
    expect(scanProgressOf({'progress': 40}), .4);
    expect(scanProgressOf({'done': 1, 'total': 4}), .25);
    expect(scanFinished({'status': 'done'}), true);
    expect(scanFinished({'status': 'running', 'done': 2, 'total': 4}), false);
    expect(validateIdentifier('phone', '555'), isNotNull);
    expect(validateIdentifier('username', 'mary_sews'), isNull);
  });

  test('Pwned Passwords: only the first 5 characters of the SHA-1 leave the phone, with padding asked for', () async {
    const pw = 'password123';
    final h = PwnedPasswords.sha1Hex(pw);
    final seen = <http.Request>[];
    PwnedPasswords.client = () => MockClient((r) async {
      seen.add(r);
      return http.Response('0000000000000000000000000000000000A:0\r\n${h.substring(5)}:251682\r\nFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF:3', 200);
    });
    addTearDown(() => PwnedPasswords.client = http.Client.new);
    expect(await PwnedPasswords.timesSeen(pw), 251682);
    final r = seen.single;
    expect(r.url.toString(), 'https://api.pwnedpasswords.com/range/${h.substring(0, 5)}');
    expect(r.headers['Add-Padding'], 'true');
    expect('${r.url}${r.headers}${r.body}', isNot(contains(pw)));
    expect('${r.url}${r.headers}${r.body}', isNot(contains(h.substring(5))));
    expect(PwnedPasswords.countIn('${h.substring(5)}:0', h.substring(5)), 0);       // a padding row is "not seen"
  });

  testWidgets('password check screen: the result in plain words and the field cleared', (t) async {
    PwnedPasswords.client = () => MockClient((r) async => http.Response('${PwnedPasswords.sha1Hex('hunter2').substring(5)}:3', 200));
    addTearDown(() => PwnedPasswords.client = http.Client.new);
    await _show(t, const PasswordCheckScreen());
    await t.enterText(find.byKey(const ValueKey('pw-field')), 'hunter2');
    await _tap(t, find.byKey(const ValueKey('pw-check')));
    expect(find.text('Seen 3 times in leaks. Retire it everywhere.'), findsOneWidget);
    expect(t.widget<TextField>(find.byKey(const ValueKey('pw-field'))).controller!.text, '');
  });

  testWidgets('call forwarding: the carrier answer in plain words; "turn off" only opens the dialer', (t) async {
    final calls = <MethodCall>[]; var reply = 'Call forwarding\nVoice: Not forwarded'; var permitted = true;
    final m = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    m.setMockMethodCallHandler(PhoneChecks.channel, (c) async {
      calls.add(c);
      return switch (c.method) { 'requestCallPermission' => permitted, 'forwarding' => {'ok': true, 'reply': reply}, 'dial' => true, _ => null };
    });
    addTearDown(() => m.setMockMethodCallHandler(PhoneChecks.channel, null));
    await _show(t, const ForwardingCheckScreen(android: true));
    await _tap(t, find.byKey(const ValueKey('fwd-check')));
    expect(find.text('Your calls are not being forwarded'), findsOneWidget);
    reply = 'Voice: Forwarded to +1 256 555 0199';
    await _tap(t, find.byKey(const ValueKey('fwd-check')));
    expect(find.text('Your calls are being forwarded'), findsOneWidget);
    expect(find.textContaining('+1 256 555 0199'), findsWidgets);
    await _tap(t, find.byKey(const ValueKey('fwd-off')));
    expect(calls.last.method, 'dial');
    expect((calls.last.arguments as Map)['code'], '##002#');
    permitted = false;
    await _tap(t, find.byKey(const ValueKey('fwd-check')));
    expect(find.byKey(const ValueKey('fwd-fallback')), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('fwd-dial-check')));
    expect((calls.last.arguments as Map)['code'], '*#21#');
    expect(calls.where((c) => c.method == 'forwarding').length, 2);
    expect(parseForwarding('Unconditional: disabled').state, Forwarding.off);
    expect(parseForwarding('Something odd').state, Forwarding.unknown);
  });

  testWidgets('photo before posting: device, time and GPS read on the phone; the clean copy has none of it', (t) async {
    final im = img.Image(width: 24, height: 16);
    im.exif.imageIfd['Make'] = 'TestCam';
    im.exif.imageIfd['Model'] = 'X1';
    im.exif.exifIfd['DateTimeOriginal'] = '2024:05:01 14:03:22';
    im.exif.gpsIfd[0x0001] = img.IfdValueAscii('N');
    im.exif.gpsIfd[0x0002] = img.IfdValueRational.list([_r(34, 1), _r(43, 1), _r(48, 1)]);
    im.exif.gpsIfd[0x0003] = img.IfdValueAscii('W');
    im.exif.gpsIfd[0x0004] = img.IfdValueRational.list([_r(86, 1), _r(35, 1), _r(0, 1)]);
    final jpg = img.encodeJpg(im);
    final meta = readPhotoMeta(jpg);
    expect(meta.device, 'TestCam X1');
    expect(meta.lat!, closeTo(34.73, .001));
    expect(meta.lon!, closeTo(-86.583, .001));
    final clean = cleanPhotoCopy(jpg)!;
    final after = readPhotoMeta(clean);
    expect(after.isEmpty, true);
    expect(after.hasGps, false);

    Uint8List? saved; final opener = FakeOpener();
    await _show(t, PhotoMetaScreen(initial: jpg, name: 'IMG_1.jpg', opener: opener.call, save: (b, n) async { saved = b; return true; }));
    expect(find.text('This photo shows where it was taken'), findsOneWidget);
    expect(find.textContaining('TestCam X1'), findsOneWidget);
    expect(find.textContaining('May 1, 2024 at 14:03'), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('meta-map')));
    expect(opener.opened.single, startsWith('https://www.openstreetmap.org/'));
    await t.runAsync(() async {
      await t.tap(find.byKey(const ValueKey('meta-clean')));
      for (var i = 0; i < 50 && saved == null; i++) { await Future.delayed(const Duration(milliseconds: 100)); }
    });
    await _settle(t);
    expect(saved, isNotNull);
    expect(readPhotoMeta(saved!).isEmpty, true);
    expect(find.byKey(const ValueKey('meta-saved')), findsOneWidget);
  });

  testWidgets('lock-down guides: catalog playbooks as checklists, ticks kept on the phone, links open', (t) async {
    final opener = FakeOpener();
    await _show(t, GuidesScreen(api: FakeApi(), opener: opener.call));
    expect(find.text('Google account review'), findsWidgets);
    expect(find.text('Password lockdown order'), findsOneWidget);
    expect(find.text('Spokeo'), findsNothing);
    await _tap(t, find.byKey(const ValueKey('guide-google_review')));
    await _tap(t, find.byKey(const ValueKey('guide-step-0')));
    await _tap(t, find.byKey(const ValueKey('guide-link-1')));
    expect(opener.opened, ['https://myaccount.google.com/device-activity']);
    expect(await GuideTicks.of('google_review'), {0});
    await t.pageBack();
    await _settle(t);
    expect(find.text('1 of 2 steps done'), findsOneWidget);
  });
}
