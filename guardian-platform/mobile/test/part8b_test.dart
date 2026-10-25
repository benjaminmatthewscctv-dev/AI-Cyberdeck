// Part 8B (CONTRACT-PART8B.md): scam watch, household-only lookups ("family checks") and Email Trail on the phone. The home
// PC is a fake Api, the fingerprint step-up a fake Presence, links go to a fake opener and the clipboard is a fake platform
// channel: no network, no mail app, nothing sent anywhere.
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/api.dart';
import 'package:security_center/check.dart';
import 'package:security_center/g2/covered.dart';
import 'package:security_center/g2/levels.dart';
import 'package:security_center/g2/optout.dart' show ClipboardGuard;
import 'package:security_center/g2/presence.dart';
import 'package:security_center/g2/protect_grid.dart';
import 'package:security_center/g2/scamwatch.dart';
import 'package:security_center/g2/trail.dart';
import 'package:security_center/messages.dart';
import 'package:security_center/theme.dart';

class FakePresence implements Presence {
  final asked = <String>[]; bool allow = true; bool? isEnrolled = true; int enrols = 0;
  @override
  Future<String?> token(BuildContext context, Api api, String action, {String? why}) async { asked.add(action); return allow ? 'pt_$action' : null; }
  @override
  Future<bool?> enrolled() async => isEnrolled;
  @override
  Future<String?> enrol(Api api) async { enrols++; isEnrolled = true; return null; }
  @override
  Future<bool> approve(BuildContext context, Api api, Map<String, dynamic> challenge) async => allow;
}

class FakeOpener {
  final opened = <String>[];
  Future<bool> call(Uri u) async { opened.add(u.toString()); return true; }
}

final _now = DateTime.now().millisecondsSinceEpoch ~/ 1000;

class FakeApi extends Api {
  FakeApi() { servers = ['https://guardian.home.example']; token = 'gd_test'; }
  final log = <String>[];
  // ---- scam watch
  Map<String, dynamic> reportReply = {'id': 'r9', 'status': 'done', 'host': 'paypa1-login.example', 'level': 'caution', 'verdict': 'Be careful: this site is 3 days old.',
    'asks': [], 'sends_to': [], 'age_days': 3, 'report_links': [
      {'kind': 'netcraft', 'label': 'Report it to Netcraft', 'url': 'https://report.netcraft.com/report', 'paste': 'https://paypa1-login.example/', 'note': 'You press send yourself.'},
      {'kind': 'registrar', 'label': 'Tell the registrar', 'url': 'mailto:abuse@registrar.example?subject=Phishing'},
    ], 'screenshot_url': 'https://urlscan.io/screenshots/r9.png'};
  @override Future<Map<String, dynamic>> scamwatchReport(String url) async { log.add('report:$url'); return reportReply; }
  @override Future<Map<String, dynamic>> scamwatchReportGet(Object id) async => reportReply;
  @override Future<Map<String, dynamic>> scamwatchLookalikes() async => {
    'lookalikes': [
      {'domain': 'paypa1-secure.example', 'looks_like': 'paypal.com', 'source': 'ct', 'reason': 'New certificate', 'found': _now - 3600, 'status': 'blocked'},
      {'domain': 'chasse.example', 'looks_like': 'chase.com', 'source': 'spelling', 'found': _now - 86400 * 3, 'status': 'unblocked'},
    ], 'watching': {'sites': 12, 'household': []}, 'last_run': _now - 7200};
  @override Future<Map<String, dynamic>> check(String url) async { log.add('check:$url'); return {'action': 'warn', 'reasons': ['New site']}; }
  // ---- covered
  bool kimMay = true; bool lookupNeedsKey = false;
  Map<String, dynamic> people() => {'me': {'member': 'mom-phone', 'label': 'Mom', 'role': 'owner', 'minor': false}, 'people': [
    {'member': 'kim-phone', 'label': 'Kim', 'role': 'verifier', 'minor': false, 'i_may_check': kimMay, 'they_may_check_me': false, 'poa_to_them': false},
    {'member': 'sam-phone', 'label': 'Sam', 'role': 'owner', 'minor': false, 'i_may_check': false, 'they_may_check_me': true, 'poa_to_them': false},
    {'member': 'leo-phone', 'label': 'Leo', 'role': 'owner', 'minor': true, 'i_may_check': true, 'they_may_check_me': false, 'i_can_agree_for': 'parent'},
  ], 'limits': {'lookups_per_day': 3, 'session_minutes': 10}};
  @override Future<Map<String, dynamic>> coveredPeople() async => people();
  @override Future<Map<String, dynamic>> coveredConsent() async => {'member': 'mom-phone', 'minor': false,
    'consents': [{'id': 1, 'requester': 'sam-phone', 'label': 'Sam', 'how': 'self', 'how_words': 'they said yes', 'since': _now - 100}],
    'poa': [], 'poa_for': [], 'for_others': [{'member': 'leo-phone', 'label': 'Leo', 'how': 'parent', 'consents': []}], 'notice': null};
  @override Future<Map<String, dynamic>> coveredSetConsent(String requester, bool allow, {String? subject, String? presence}) async {
    log.add('consent:$requester:$allow:${subject ?? '-'}:${presence ?? '-'}'); return {'ok': true, 'message': 'Done.'};
  }
  @override Future<Map<String, dynamic>> coveredSetMinor(String member, bool minor, String? presence) async { log.add('minor:$member:$minor:$presence'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> coveredSetPoa(Map<String, dynamic> body, String? presence) async { log.add('poa:${body['caregiver'] ?? body['elder']}:${body['on']}:$presence'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> coveredLookups({int days = 90}) async => {'days': 90,
    'mine': [{'id': 1, 'ts': _now - 60, 'what': 'results', 'member': 'kim-phone', 'label': 'Kim', 'text': "You looked at Kim's exposure results", 'presence': true}],
    'of_me': [{'id': 2, 'ts': _now - 3600, 'what': 'scan', 'member': 'sam-phone', 'label': 'Sam', 'text': 'Sam ran an exposure check on you', 'presence': true}]};
  @override Future<Map<String, dynamic>> coveredPhotos({String? member, String? presence}) async {
    log.add('photos:${member ?? 'me'}:${presence ?? '-'}');
    return {'member': member ?? 'mom-phone', 'own': member == null, 'links': [{'id': 'tineye', 'name': 'TinEye', 'url': 'https://tineye.com/', 'steps': ['Upload the photo.']}],
      'steps': ['Use a profile picture.'], 'note': 'Guardian never uploads or keeps the photo.'};
  }
  @override Future<Map<String, dynamic>> exposure({String? member, String? presence}) async {
    log.add('exposure:${member ?? 'me'}:${presence ?? '-'}');
    if (member != null && lookupNeedsKey) {
      throw ApiError("Set up the fingerprint check (Identity Shield) before checking a family member's exposure.", status: 403,
          info: {'message': 'x', 'presence': 'required', 'action': 'covered_lookup', 'enrol': true});
    }
    return {'score': 72, 'summary': {'breaches': 2}, 'identifiers': [{'id': 1, 'kind': 'email', 'label': 'k•••@example.com', 'verified': true}],
      'findings': [{'id': 5, 'kind': 'breach', 'title': 'ShopCo breach', 'severity': 'high', 'status': 'open'}], 'last_scan': _now - 86400};
  }
  @override Future<Map<String, dynamic>> exposureScan({String? member, String? presence}) async { log.add('scan:${member ?? 'me'}:${presence ?? '-'}'); return {'scan_id': 7, 'status': 'done', 'done': true}; }
  @override Future<Map<String, dynamic>> exposureBrokers({String? member, String? presence}) async {
    log.add('brokers:${member ?? 'me'}:${presence ?? '-'}');
    return {'brokers': [{'id': 'spokeo', 'name': 'Spokeo', 'search_url': 'https://www.spokeo.com/search?q=Kim', 'optout_url': 'https://www.spokeo.com/optout'}]};
  }
  // ---- Email Trail
  bool trailOn = true; bool child = false;
  @override Future<Map<String, dynamic>> trailStatus() async => {'configured': trailOn, 'domain': trailOn ? 'trail.example.org' : null,
    'watch': {'linked': true, 'last_scan': _now - 600}, 'aliases': 1, 'limits': ['Email Trail shows who emails an alias. It cannot see silent sharing.']};
  final aliasRows = <Map<String, dynamic>>[
    {'id': 4, 'alias': 'mom.shopco.k3x9q@trail.example.org', 'site': 'shopco.com', 'site_domain': 'shopco.com', 'created': _now - 86400 * 40,
      'other_companies': 2, 'emails_from_others': 5, 'leaked': true},
  ];
  @override Future<Map<String, dynamic>> trailAliases() async => {'configured': trailOn, 'presence_required': true, 'aliases': aliasRows};
  @override Future<Map<String, dynamic>> trailCreate(String site, String presence, {String? privacyUrl}) async {
    log.add('trail-make:$site:${privacyUrl ?? '-'}:$presence');
    final a = {'id': 5, 'alias': 'mom.news.a1b2c@trail.example.org', 'site': site, 'created': _now, 'other_companies': 0, 'leaked': false};
    aliasRows.add(a);
    return {'alias': a};
  }
  @override Future<Map<String, dynamic>> trailAlias(Object id) async => {
    'alias': aliasRows.first, 'given_to': {'site': 'shopco.com', 'site_domain': 'shopco.com', 'date': _now - 86400 * 40, 'snapshot_url': 'https://web.archive.org/web/2026/shopco.com/privacy'},
    'since': [
      {'company': 'ShopCo', 'domain': 'shopco.com', 'first_seen': _now - 86400 * 39, 'emails': 3, 'category': 'first_party', 'category_text': 'from the site itself', 'links': [], 'legit': true},
      {'company': 'DealsDaily', 'domain': 'dealsdaily.example', 'first_seen': _now - 86400 * 10, 'emails': 2, 'category': 'sold', 'category_text': 'a company you never gave this address to (passed on or sold)',
        'source_found': 'partner wording in the footer', 'evidence_label': 'Guardian/Evidence', 'links': [], 'legit': false},
    ],
    'counts': {'first_party': 3, 'sold': 2}, 'leaks': ['This address was given only to shopco.com. A phishing attempt reached it, so shopco.com leaked it.'],
    'scanned_where': 'household', 'note': null, 'limits': ['Email Trail shows who emails an alias.']};
  @override Future<Map<String, dynamic>> trailDelete(Object id, String presence) async {
    log.add('trail-del:$id:$presence');
    return {'deleted': true, 'id': id, 'message': 'Guardian stopped tracking this alias.', 'kill_switch': {
      'gmail_filter': {'where': 'In the watch mailbox: Settings, Filters', 'to': 'x', 'text': 'Gmail filter - To: mom.shopco.k3x9q@trail.example.org -> Skip the Inbox'},
      'routing_rule': {'where': 'Google Admin console', 'text': 'Description: Guardian - block'}}};
  }
  @override Future<Map<String, dynamic>> trailOptout(Object id, {bool refresh = false}) async {
    log.add('optout:$id:$refresh');
    return {'alias_id': id, 'alias': 'mom.shopco.k3x9q@trail.example.org', 'site': 'shopco.com',
      'send_from': {'address': 'watch@trail.example.org', 'how': 'Send these from watch@trail.example.org. Guardian never sends them for you.'},
      'law': {'name': 'the California Consumer Privacy Act', 'short': 'CCPA', 'response_days': 45}, 'deadline_days': 45,
      'letters': [
        {'company': 'shopco.com', 'domain': 'shopco.com', 'kind': 'delete_and_opt_out', 'to': 'privacy@shopco.com', 'why': 'The site you gave this address to.',
          'subject': 'Delete my data', 'body': 'Please delete mom.shopco.k3x9q@trail.example.org.',
          'drafts': [{'subject': 'Delete my data', 'body': 'Please delete it.', 'mailto': 'mailto:privacy@shopco.com?subject=Delete%20my%20data&body=Please%20delete%20it.'}],
          'web_form': 'https://shopco.com/privacy/request', 'missing_to': false},
        {'company': 'DealsDaily', 'domain': 'dealsdaily.example', 'kind': 'delete_and_opt_out', 'to': '', 'why': 'Emailed this alias.', 'subject': 'Delete my data',
          'body': 'Please delete it.', 'drafts': [{'subject': 'Delete my data (part 1 of 2)', 'body': 'a', 'mailto': 'mailto:?subject=Delete%20my%20data%20(part%201%20of%202)&body=a'},
            {'subject': 'Delete my data (part 2 of 2)', 'body': 'b', 'mailto': 'mailto:?subject=Delete%20my%20data%20(part%202%20of%202)&body=b'}], 'web_form': null, 'missing_to': true},
      ],
      'unsubscribe': [{'company': 'ShopCo', 'url': 'https://shopco.com/unsubscribe?u=1'}],
      'dont_unsubscribe': [{'company': 'DealsDaily', 'why': "Don't use its unsubscribe link: it only proves the address works."}],
      'kill_switch': {'gmail_filter': {'where': 'Filters', 'text': 'Gmail filter - To: mom.shopco.k3x9q@trail.example.org'}, 'routing_rule': {'where': 'Admin', 'text': 'Regexp: x'}},
      'complaint': {'why': "shopco.com's privacy policy says it does not sell your information, but 1 other company has emailed this alias.",
        'ftc_url': 'https://reportfraud.ftc.gov/', 'ag_url': 'https://oag.ca.gov/contact/consumer-complaint-against-business-or-company', 'subject': 'Complaint', 'body': 'I gave it only to shopco.com.'},
      'gpc_tip': null, 'profile_missing': [], 'limits': ['Companies may ignore a request.']};
  }
  String choiceNow = 'household';
  @override Future<Map<String, dynamic>> trailChoice() async => _choice();
  Map<String, dynamic> _choice() => {'choice': choiceNow, 'can_forward': !child, 'forward_to': choiceNow == 'forward' ? 'm•••@gmail.example' : null, 'mailbox_linked': false,
    'choices': [{'id': 'household', 'label': 'Household mailbox', 'text': 'Alias mail stays in the watch mailbox.'}, {'id': 'forward', 'label': 'Forward to me', 'text': 'Alias mail goes to your own address.'}],
    'routing': null, 'note': child ? "Children's alias mail always stays in the household mailbox." : null};
  @override Future<Map<String, dynamic>> trailSetChoice(String choice, String? presence, {String? forwardTo}) async {
    log.add('choice:$choice:${forwardTo ?? '-'}:$presence'); choiceNow = choice; return _choice();
  }
}

String? _clip;
void _fakeClipboard() {
  _clip = null;
  TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
    if (call.method == 'Clipboard.setData') { _clip = (call.arguments as Map)['text'] as String?; return null; }
    if (call.method == 'Clipboard.getData') return _clip == null ? null : {'text': _clip};
    return null;
  });
}

Future<void> _show(WidgetTester tester, Widget child, {Brightness b = Brightness.light}) async {
  tester.view.physicalSize = const Size(412, 915) * 2;
  tester.view.devicePixelRatio = 2;
  addTearDown(tester.view.reset);
  await tester.pumpWidget(MaterialApp(key: UniqueKey(), debugShowCheckedModeBanner: false, theme: appTheme(b), builder: largerText, home: child));
  await _settle(tester);
  expect(tester.takeException(), isNull);
}

Future<void> _settle(WidgetTester t) async { for (var i = 0; i < 5; i++) { await t.pump(const Duration(milliseconds: 250)); } }

Future<void> _tap(WidgetTester t, Finder f) async {
  if (f.evaluate().isEmpty) await t.scrollUntilVisible(f, 200, scrollable: find.byType(Scrollable).first);
  await Scrollable.ensureVisible(t.element(f), alignment: 0.5);          // the middle of the screen, clear of the app bar
  await t.pump();
  await t.tap(f);
  await _settle(t);
}

void main() {
  late FakePresence presence;
  setUp(() {
    SharedPreferences.setMockInitialValues({});
    presence = FakePresence();
    Presence.instance = presence;
    _fakeClipboard();
  });

  group('reading the node', () {
    test('levels, ages and categories in plain words', () {
      expect(scamLevel({'level': 'scam_likely'}), Level.block);
      expect(scamLevel({'level': 'caution'}), Level.confirm);
      expect(scamLevel({'level': 'looks_ok'}), Level.auto);
      expect(ageWords(6), '6 days old');
      expect(ageWords(1200), 'About 3 years old');
      expect(ageWords(null), '');
      expect(trailLevel('sold'), Level.family);
      expect(trailLevel('phishing'), Level.block);
      expect(trailLevel('first_party'), Level.auto);
      expect(ApiError('x', status: 403, info: {'enrol': true}).needsEnrol, isTrue);
      expect(ApiError('x', status: 403).needsEnrol, isFalse);
      expect(presenceWords('covered_lookup'), "Check a family member's exposure");
      expect(presenceWords('trail_choice'), 'Choose where your alias email goes');
    });
  });

  group('scam watch', () {
    testWidgets('a finished report: verdict, age, picture link and report links the member opens (the link is copied to paste)', (t) async {
      final api = FakeApi(); final opener = FakeOpener();
      await _show(t, SafeLookScreen(api: api, opener: opener.call, pollEvery: const Duration(milliseconds: 50)));
      await t.enterText(find.byType(TextField), 'https://paypa1-login.example/');
      await _tap(t, find.byKey(const ValueKey('safelook-go')));
      expect(find.text('Be careful: this site is 3 days old.'), findsOneWidget);
      await t.scrollUntilVisible(find.text('3 days old'), 200, scrollable: find.byType(Scrollable).first);
      await _tap(t, find.byKey(const ValueKey('scam-shot')));
      expect(opener.opened, contains('https://urlscan.io/screenshots/r9.png'));
      await _tap(t, find.text('Report it to Netcraft'));
      expect(opener.opened, contains('https://report.netcraft.com/report'));
      expect(_clip, 'https://paypa1-login.example/');
      await _tap(t, find.text('Tell the registrar'));
      expect(opener.opened.last, startsWith('mailto:abuse@registrar.example'));
      await ClipboardGuard.wipeNow();
    });

    testWidgets('the link checker offers the safe look for the link it checked', (t) async {
      final api = FakeApi(); final looked = <String>[];
      await _show(t, CheckScreen(api: api, onSafeLook: looked.add));
      await t.enterText(find.byType(TextField), 'paypa1-login.example/x');
      await _tap(t, find.text('Check it'));
      await _tap(t, find.byKey(const ValueKey('check-safelook')));
      expect(looked, ['https://paypa1-login.example/x']);
    });

    testWidgets('lookalikes: read-only list with what each copies and its status', (t) async {
      await _show(t, LookalikesScreen(api: FakeApi()));
      expect(find.text('paypa1-secure.example'), findsOneWidget);
      expect(find.textContaining('Looks like paypal.com'), findsOneWidget);
      expect(find.textContaining('Blocked at home'), findsOneWidget);
      expect(find.textContaining('Unblocked by the owner'), findsOneWidget);
      expect(find.byType(Switch), findsNothing);                          // a phone cannot unblock
      expect(find.textContaining('Watching 12'), findsOneWidget);
    });

    testWidgets('Protect shows the lookalike and Email Trail tiles', (t) async {
      final opened = <String>[];
      await _show(t, Scaffold(body: ProtectGrid(api: FakeApi(), messages: MessageStore(), open: opened.add,
          status: ProtectStatus()..lookalikesBlocked = 2..trailConfigured = true..trailAliases = 3)));
      await _tap(t, find.text('Lookalikes blocked'));
      expect(find.text('2 blocked at home'), findsOneWidget);
      await _tap(t, find.text('Who has my email'));
      expect(opened, ['identity.lookalikes', 'trail']);
    });
  });

  group('family checks', () {
    testWidgets('the person is picked from the circle (no name box); only people who said yes can be opened', (t) async {
      final api = FakeApi();
      await _show(t, FamilyChecksScreen(api: api));
      expect(find.byType(TextField), findsNothing);
      expect(find.byKey(const ValueKey('check-kim-phone')), findsOneWidget);
      expect(find.byKey(const ValueKey('check-sam-phone')), findsNothing);   // Sam hasn't said yes
      expect(find.textContaining("Hasn't said yes"), findsOneWidget);
      await _tap(t, find.byKey(const ValueKey('check-kim-phone')));
      expect(find.text("Kim's exposure"), findsOneWidget);
      expect(api.log.where((l) => l.startsWith('exposure:')), isEmpty);       // nothing is looked at before the fingerprint
      await _tap(t, find.byKey(const ValueKey('covered-open')));
      expect(presence.asked, ['covered_lookup']);
      expect(api.log, contains('exposure:kim-phone:pt_covered_lookup'));
      expect(find.byKey(const ValueKey('covered-score')), findsOneWidget);
      expect(find.text('ShopCo breach'), findsOneWidget);
      await _tap(t, find.byKey(const ValueKey('covered-brokers')));
      expect(api.log, contains('brokers:kim-phone:pt_covered_lookup'));
      await t.scrollUntilVisible(find.text('Spokeo'), 200, scrollable: find.byType(Scrollable).first);
      await _tap(t, find.byKey(const ValueKey('covered-scan')));
      expect(api.log, contains('scan:kim-phone:pt_covered_lookup'));
      expect(find.byKey(const ValueKey('covered-scanned')), findsOneWidget);
      await _tap(t, find.byKey(const ValueKey('covered-photos')));
      expect(api.log, contains('photos:kim-phone:pt_covered_lookup'));
      expect(find.text('TinEye'), findsOneWidget);
      expect(presence.asked, hasLength(4));                                   // a fresh fingerprint for every look
    });

    testWidgets('no fingerprint key: a plain message and a button to set it up', (t) async {
      final api = FakeApi()..lookupNeedsKey = true;
      await _show(t, FamilyExposureScreen(api: api, member: 'kim-phone', label: 'Kim'));
      await _tap(t, find.byKey(const ValueKey('covered-open')));
      expect(find.byKey(const ValueKey('enrol-needed')), findsOneWidget);
      expect(find.textContaining('Set up the fingerprint check (Identity Shield)'), findsOneWidget);
      await _tap(t, find.text('Set up the fingerprint check').last);
      expect(presence.enrols, 1);
      expect(find.byKey(const ValueKey('enrol-needed')), findsNothing);
    });

    testWidgets('a cancelled fingerprint looks at nothing', (t) async {
      final api = FakeApi(); presence.allow = false;
      await _show(t, FamilyExposureScreen(api: api, member: 'kim-phone', label: 'Kim'));
      await _tap(t, find.byKey(const ValueKey('covered-open')));
      expect(api.log, isEmpty);
    });

    testWidgets('who may check me: saying yes needs the fingerprint, switching off does not', (t) async {
      final api = FakeApi();
      await _show(t, WhoMayCheckMeScreen(api: api));
      await _tap(t, find.byKey(const ValueKey('consent-kim-phone')));
      expect(api.log.last, 'consent:kim-phone:true:-:pt_covered_consent');
      await _tap(t, find.byKey(const ValueKey('consent-sam-phone')));
      expect(api.log.last, 'consent:sam-phone:false:-:-');
      expect(presence.asked, ['covered_consent']);
      expect(t.widget<SwitchListTile>(find.byKey(const ValueKey('consent-leo-phone'))).onChanged, isNull);   // a child can't check anyone
      await _tap(t, find.byKey(const ValueKey('consent-all-off')));
      expect(api.log.last, 'consent:all:false:-:-');
    });

    testWidgets('a parent marks a child and agrees for them; power of attorney goes only to a helper', (t) async {
      final api = FakeApi();
      await _show(t, WhoMayCheckMeScreen(api: api));
      await _tap(t, find.byKey(const ValueKey('minor-sam-phone')));
      expect(api.log.last, 'minor:sam-phone:true:pt_covered_consent');
      expect(find.byKey(const ValueKey('minor-kim-phone')), findsNothing);    // a verifier is an adult
      await _tap(t, find.byKey(const ValueKey('for-leo-phone-mom-phone')));
      expect(api.log.last, 'consent:mom-phone:true:leo-phone:pt_covered_consent');
      await _tap(t, find.byKey(const ValueKey('poa-kim-phone')));
      expect(api.log.last, 'poa:kim-phone:true:pt_covered_consent');
      expect(find.byKey(const ValueKey('poa-sam-phone')), findsNothing);
    });

    testWidgets('history: checks on me and checks I ran', (t) async {
      await _show(t, CheckHistoryScreen(api: FakeApi()));
      expect(find.text('Sam ran an exposure check on you'), findsOneWidget);
      expect(find.text("You looked at Kim's exposure results"), findsOneWidget);
    });
  });

  group('Email Trail', () {
    testWidgets('not set up: a plain explanation pointing to Security Center setup', (t) async {
      await _show(t, TrailHubScreen(api: FakeApi()..trailOn = false));
      expect(find.byKey(const ValueKey('trail-not-setup')), findsOneWidget);
      expect(find.textContaining('Security Center'), findsWidgets);
      expect(find.byKey(const ValueKey('trail-make')), findsNothing);
    });

    testWidgets('making an address asks for the fingerprint and sends the site and its privacy page', (t) async {
      final api = FakeApi();
      await _show(t, TrailHubScreen(api: api));
      expect(find.textContaining('mom.shopco.k3x9q@trail.example.org'), findsOneWidget);
      expect(find.text('Passed on'), findsOneWidget);
      await t.enterText(find.byKey(const ValueKey('trail-site')), 'news.example');
      await t.enterText(find.byKey(const ValueKey('trail-privacy')), 'https://news.example/privacy');
      await _tap(t, find.byKey(const ValueKey('trail-make')));
      expect(api.log, contains('trail-make:news.example:https://news.example/privacy:pt_alias_create'));
      expect(_clip, 'mom.news.a1b2c@trail.example.org');
      await t.scrollUntilVisible(find.byKey(const ValueKey('trail-choice-tile')), 200, scrollable: find.byType(Scrollable).first);
    });

    testWidgets('the trail: given to the site, then every company since with its colour and evidence; leaks are named', (t) async {
      await _show(t, TrailAliasScreen(api: FakeApi(), id: '4'));
      expect(find.text('Given to shopco.com'), findsOneWidget);
      expect(find.text('1 other company emailed it'), findsOneWidget);
      expect(find.text('DealsDaily'), findsOneWidget);
      expect(find.textContaining('kept in Gmail as Guardian/Evidence'), findsOneWidget);
      expect(find.text('Passed on or sold'), findsOneWidget);
      expect(find.textContaining('shopco.com leaked it'), findsOneWidget);
      expect(find.text('Their privacy policy that day'), findsOneWidget);
    });

    testWidgets('deleting an address asks for the fingerprint and shows the block rule to copy', (t) async {
      final api = FakeApi();
      await _show(t, TrailAliasScreen(api: api, id: '4'));
      await _tap(t, find.byKey(const ValueKey('trail-delete')));
      await _tap(t, find.widgetWithText(FilledButton, 'Delete'));
      expect(api.log, contains('trail-del:4:pt_alias_delete'));
      expect(find.byKey(const ValueKey('kill-filter')), findsOneWidget);
      await _tap(t, find.widgetWithText(TextButton, 'Copy').first);
      expect(_clip, startsWith('Gmail filter'));
    });

    testWidgets('opt-out: one letter per company with mailto drafts, safe and unsafe unsubscribes, the block rule and a complaint', (t) async {
      final api = FakeApi(); final opener = FakeOpener();
      await _show(t, TrailOptoutScreen(api: api, id: '4', opener: opener.call));
      expect(find.byKey(const ValueKey('trail-letter-shopco.com-delete_and_opt_out')), findsOneWidget);
      expect(find.text('To: privacy@shopco.com'), findsOneWidget);
      await _tap(t, find.text('Open in my mail app'));
      expect(opener.opened.last, startsWith('mailto:privacy@shopco.com?subject=Delete%20my%20data'));
      expect(find.text('Part 2 of 2'), findsOneWidget);                       // a long letter comes as numbered drafts
      expect(find.textContaining("didn't find their privacy address"), findsOneWidget);
      await _tap(t, find.text('Their privacy form'));
      expect(opener.opened.last, 'https://shopco.com/privacy/request');
      await t.scrollUntilVisible(find.text("Don't unsubscribe from these"), 200, scrollable: find.byType(Scrollable).first);
      await _tap(t, find.text('ShopCo'));
      expect(opener.opened.last, 'https://shopco.com/unsubscribe?u=1');
      await t.scrollUntilVisible(find.byKey(const ValueKey('kill-routing')), 200, scrollable: find.byType(Scrollable).first);
      await t.scrollUntilVisible(find.byKey(const ValueKey('trail-complaint')), 200, scrollable: find.byType(Scrollable).first);
      await _tap(t, find.text('Copy the complaint'));
      expect(_clip, startsWith('Complaint'));
      await ClipboardGuard.wipeNow();
    });

    testWidgets('the family choice: forward to me needs the address and the fingerprint', (t) async {
      final api = FakeApi();
      await _show(t, TrailChoiceScreen(api: api));
      await _tap(t, find.byKey(const ValueKey('trail-choice-forward')));
      await t.enterText(find.byKey(const ValueKey('trail-forward-to')), 'mom@gmail.example');
      await _tap(t, find.byKey(const ValueKey('trail-choice-save')));
      expect(api.log.last, 'choice:forward:mom@gmail.example:pt_trail_choice');
      expect(find.text('Now going to m•••@gmail.example'), findsOneWidget);
    });

    testWidgets("a child's phone has no choice to make", (t) async {
      await _show(t, TrailChoiceScreen(api: FakeApi()..child = true));
      expect(find.byKey(const ValueKey('trail-choice-child')), findsOneWidget);
      expect(find.byKey(const ValueKey('trail-choice-save')), findsNothing);
      await _show(t, TrailHubScreen(api: FakeApi()..child = true));
      expect(find.byKey(const ValueKey('trail-choice-tile')), findsNothing);
    });
  });
}
