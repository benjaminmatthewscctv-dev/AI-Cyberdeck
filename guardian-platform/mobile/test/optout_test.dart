// Part 7B (CONTRACT-PART7B.md, phone): "Opt me out". The home PC is a fake Api, links (https and mailto) go to a fake
// opener and the clipboard is a fake platform channel: no network, no mail app, nothing sent anywhere.
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/api.dart';
import 'package:security_center/g2/optout.dart';
import 'package:security_center/theme.dart';

int _now() => DateTime.now().millisecondsSinceEpoch ~/ 1000;

Map<String, dynamic> _plan({String state = 'AL'}) => {
  'state': state,
  'brokers': [
    {'id': 'spokeo', 'name': 'Spokeo', 'method': 'email', 'to': 'customercare@spokeo.com',
        'subject': 'Request to delete my personal information and opt out of its sale or sharing',
        'body': 'Hello,\nPlease delete all personal information you hold about me.\nMary Johnson',
        'mailto': 'mailto:customercare@spokeo.com?subject=Request%20to%20delete&body=Hello%2C%0D%0APlease%20delete', 'requires': [], 'status': 'pending', 'due': null,
        'law': 'Voluntary request', 'typical_days': 3},
    {'id': 'beenverified', 'name': 'BeenVerified', 'method': 'both', 'to': 'privacy@beenverified.com', 'subject': 'Request to delete my personal information',
        'body': 'Hello, please delete me.', 'form_url': 'https://www.beenverified.com/app/optout/search', 'requires': ['email_confirm'], 'status': null},
    {'id': 'whitepages', 'name': 'Whitepages', 'method': 'form', 'form_url': 'https://www.whitepages.com/suppression-requests',
        'checklist': [
          {'label': 'Paste the link to your listing', 'value': 'https://www.whitepages.com/name/Mary-Johnson/Madison-AL/abc', 'kind': 'listing_url'},
          {'label': 'Type your phone number', 'value': '256-555-0142', 'kind': 'phone'},
          'Press "Remove me" and solve the puzzle',
        ],
        'requires': ['captcha', 'email_confirm'], 'status': 'todo'},
    {'id': 'infotracer', 'name': 'InfoTracer', 'method': 'email', 'to': 'privacy@infotracer.com', 'status': 'sent', 'due': _now() + 20 * 86400},
    {'id': 'peopleconnect', 'name': 'PeopleConnect', 'method': 'email', 'to': 'privacy@peopleconnect.us', 'status': 'sent', 'due': _now() - 3 * 86400},
    {'id': 'radaris', 'name': 'Radaris', 'method': 'form', 'form_url': 'https://radaris.com/control/privacy', 'status': 'confirmed'},
    {'id': 'mylife', 'name': 'MyLife', 'method': 'form', 'form_url': 'https://www.mylife.com/ccpa/index.pubview', 'status': 'sent', 'due': _now() + 5 * 86400},
  ],
  'confirmations': [{'broker': 'mylife', 'url': 'https://www.mylife.com/confirm/xyz'}],
  'nationwide': [
    {'id': 'optout_prescreen', 'name': 'Stop pre-approved credit and insurance offers', 'kind': 'optout', 'url': 'https://www.optoutprescreen.com/',
        'steps': ["Choose 'Opt out for 5 years' online."]},
    {'id': 'optout_ca_drop', 'name': 'California Delete Request and Opt-out Platform (DROP)', 'kind': 'optout', 'url': 'https://privacy.ca.gov/drop/',
        'steps': ['One request reaches every registered data broker.']},
  ],
};

class FakeApi extends Api {
  FakeApi({this.hasProfile = true, this.state = 'AL', Map<String, dynamic>? plan}) : planReply = plan { servers = ['https://guardian.home.example']; token = 'gd_test'; }
  bool hasProfile; String state; final Map<String, dynamic>? planReply;
  final log = <String>[]; Map<String, dynamic>? saved;
  @override Future<Map<String, dynamic>> exposure({String? member, String? presence}) async => {
    'identifiers': [
      {'id': 'n1', 'kind': 'name', 'label': 'M••• J•••', 'verified': true},
      {'id': 'c1', 'kind': 'city_state', 'label': 'Madison, AL', 'verified': true},
      {'id': 'e1', 'kind': 'email', 'label': 'm•••@example.com', 'verified': true, 'verified_how': 'code'},
    ],
    'findings': [],
  };
  @override Future<Map<String, dynamic>> optoutProfile() async => hasProfile
      ? {'profile': {'full_name': 'M••• J•••', 'state': state, 'city': 'Madison', 'email_for_replies': 'm•••@example.com'}, 'set': true}
      : {'profile': null, 'set': false};
  @override Future<Map<String, dynamic>> optoutSaveProfile(Map<String, dynamic> profile) async {
    log.add('profile'); saved = profile; hasProfile = true; state = str(profile['state']);
    return {'ok': true};
  }
  @override Future<Map<String, dynamic>> optoutPlan() async { log.add('plan'); return planReply ?? _plan(state: state); }
  @override Future<Map<String, dynamic>> optoutStatus(String broker, String status) async { log.add('status:$broker:$status'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> optoutFollowup(String broker) async {
    log.add('followup:$broker');
    return {'to': 'privacy@peopleconnect.us', 'subject': 'Second request: delete my personal information', 'body': 'Hello again,\nI wrote to you on 1 September.'};
  }
}

String str(dynamic v) => (v ?? '').toString();

class FakeOpener {
  final opened = <String>[];
  Future<bool> call(Uri u) async { opened.add(u.toString()); return true; }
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
  await tester.pump(const Duration(milliseconds: 300));
  await tester.pump(const Duration(milliseconds: 300));
  expect(tester.takeException(), isNull);
}

Widget _launcher(Widget screen) => Builder(builder: (c) => Scaffold(body: Center(child: TextButton(onPressed: () => Navigator.of(c).push(MaterialPageRoute(builder: (_) => screen)), child: const Text('go')))));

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

void main() {
  setUp(() { SharedPreferences.setMockInitialValues({}); _fakeClipboard(); });

  group('letters and links', () {
    test('a mailto is built percent-encoded with CRLF breaks, and only mailto: links go to the mail app', () {
      final d = draftsOf({'to': 'privacy@example.com', 'subject': 'Request to delete my personal information & opt out', 'body': 'Line one\nLine two'});
      expect(d, hasLength(1));
      final u = d.single.uri.toString();
      expect(u, startsWith('mailto:privacy@example.com?subject=Request%20to%20delete'));
      expect(u, contains('%26%20opt%20out'));                         // "&" never ends the subject early
      expect(u, contains('body=Line%20one%0D%0ALine%20two'));
      expect(d.single.text, 'Line one\nLine two');
      expect(mailLink('javascript:alert(1)'), isNull);
      expect(mailLink('https://example.com'), isNull);
      expect(buildMailto('not an address', 's', 'b'), isNull);
      expect(buildMailto('a@b.com?cc=evil@x.com', 's', 'b'), isNull);  // no smuggled recipients
    });

    test('a long letter split by the node becomes one draft per part', () {
      final d = draftsOf({'to': 'privacy@example.com', 'subject': 'S', 'mailto': ['mailto:privacy@example.com?subject=S%20(1%2F2)&body=part%20one',
          'mailto:privacy@example.com?subject=S%20(2%2F2)&body=part%20two']});
      expect(d.map((x) => x.text), ['part one', 'part two']);
      expect(mailSubject(d.last.uri), 'S (2/2)');
    });

    test('checklist rows show the member\'s own details masked; a link shows only its site', () {
      final items = [
        ChecklistItem.fromAny({'label': 'Paste the link', 'value': 'https://www.whitepages.com/name/Mary-Johnson/x', 'kind': 'listing_url'})!,
        ChecklistItem.fromAny({'value': 'mary@example.com', 'kind': 'email'})!,
        ChecklistItem.fromAny({'value': 'Mary Johnson', 'kind': 'name'})!,
        ChecklistItem.fromAny('Press the button')!,
      ];
      expect(items.map((i) => i.preview), ['whitepages.com/…', 'm•••@example.com', 'M••• J•••', '']);
      expect(items[1].label, 'Your email (for their confirmation)');
      expect(items[3].copyable, isFalse);
    });

    test('the queue sorts itself: send, fill, confirm, waiting (days left / overdue), removed', () {
      final p = OptoutPlan.fromMap(_plan());
      final now = DateTime.now();
      expect(p.toSend.map((b) => b.id), ['spokeo', 'beenverified']);
      expect(p.toFill.map((b) => b.id), ['whitepages']);
      expect(p.toConfirm.map((b) => b.id), ['mylife']);                 // the mailbox catcher's item
      expect(p.toConfirm.single.confirm.toString(), 'https://www.mylife.com/confirm/xyz');
      expect(p.waiting.map((b) => b.id), ['infotracer', 'peopleconnect']);
      expect(p.overdue(now).map((b) => b.id), ['peopleconnect']);
      expect(p.brokers.firstWhere((b) => b.id == 'infotracer').waitingWords(now), '20 days left for their reply.');
      expect(p.brokers.firstWhere((b) => b.id == 'peopleconnect').waitingWords(now), startsWith('Reply overdue by 3 days'));
      expect(p.removed, 1);
      expect(p.waitingOnMember(now), 5);
      expect(p.nationwide.map((n) => n.id), ['optout_prescreen']);       // DROP is for California residents only
      expect(OptoutPlan.fromMap(_plan(state: 'CA')).nationwide.map((n) => n.id), ['optout_prescreen', 'optout_ca_drop']);
      expect(NationwideOptout.fromMap({'id': 'x', 'name': 'Some state thing', 'states': ['Oregon']}).showFor('OR'), isTrue);
      expect(stateCode('madison, al'), 'AL');
    });
  });

  testWidgets('no profile yet: the setup sheet opens prefilled, checks the fields, then the queue appears', (t) async {
    final api = FakeApi(hasProfile: false);
    await _show(t, OptoutScreen(api: api, opener: FakeOpener().call));
    await _settle(t);
    expect(find.byKey(const ValueKey('optout-setup-save')), findsOneWidget);
    expect(find.text('Alabama'), findsOneWidget);                         // from the city and state already under My exposure
    expect(find.textContaining('Leave blank to use M••• J•••'), findsOneWidget);
    await t.enterText(find.byKey(const ValueKey('optout-email')), 'not an email');
    await _tap(t, find.byKey(const ValueKey('optout-setup-save')));
    expect(find.byKey(const ValueKey('optout-setup-error')), findsOneWidget);
    expect(api.log, isEmpty);
    await t.enterText(find.byKey(const ValueKey('optout-email')), 'mary@example.com');
    await _tap(t, find.byKey(const ValueKey('optout-setup-save')));
    expect(api.saved, {'state': 'AL', 'city': 'Madison', 'email_for_replies': 'mary@example.com'});    // a blank name keeps the one at home
    expect(find.text('Removed from 1 of 7 sites'), findsOneWidget);
    expect(find.text('mary@example.com'), findsNothing);
  });

  testWidgets('send a request: one tap opens the mail app with the letter, then "Sent"', (t) async {
    final api = FakeApi(); final opener = FakeOpener();
    await _show(t, OptoutScreen(api: api, opener: opener.call));
    expect(find.text('Removed from 1 of 7 sites'), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('optout-mail-spokeo-0')));
    expect(opener.opened.single, startsWith('mailto:customercare@spokeo.com?subject='));
    await _tap(t, find.byKey(const ValueKey('optout-sent-spokeo')));
    expect(api.log, contains('status:spokeo:sent'));
    expect(api.log.where((l) => l.startsWith('status:')), hasLength(1));    // nothing is ever sent without the member's tap
  });

  testWidgets('"next" flow: one by one, Sent or Skip, then a summary', (t) async {
    final api = FakeApi(); final opener = FakeOpener();
    await _show(t, OptoutScreen(api: api, opener: opener.call));
    await _tap(t, find.byKey(const ValueKey('optout-flow')));
    expect(find.text('Request 1 of 2'), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('optout-flow-open')));
    await _tap(t, find.byKey(const ValueKey('optout-flow-sent')));
    expect(api.log, contains('status:spokeo:sent'));
    expect(find.text('Request 2 of 2'), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('optout-flow-skip')));
    expect(find.text('1 request sent'), findsOneWidget);
    expect(api.log.contains('status:beenverified:sent'), isFalse);
    expect(opener.opened, hasLength(1));
    await _tap(t, find.byKey(const ValueKey('optout-flow-back')));
    expect(find.text('Opt me out'), findsOneWidget);
  });

  testWidgets('guided form: copies one item at a time, wipes the clipboard after 60 s, nothing is submitted for the member', (t) async {
    final api = FakeApi(); final opener = FakeOpener();
    final b = OptoutPlan.fromMap(_plan()).toFill.single;
    await _show(t, _launcher(OptoutFormScreen(api: api, broker: b, opener: opener.call)));
    await _tap(t, find.text('go'));
    expect(find.textContaining('CAPTCHA'), findsOneWidget);
    expect(find.text('whitepages.com/…'), findsOneWidget);
    expect(find.text('•••-0142'), findsOneWidget);
    expect(find.textContaining('256-555-0142'), findsNothing);
    await _tap(t, find.byKey(const ValueKey('optout-form-open')));
    expect(opener.opened, ['https://www.whitepages.com/suppression-requests']);
    await _tap(t, find.byKey(const ValueKey('optout-copy-0')));
    expect(_clip, 'https://www.whitepages.com/name/Mary-Johnson/Madison-AL/abc');
    await _tap(t, find.byKey(const ValueKey('optout-copy-1')));
    expect(_clip, '256-555-0142');                                        // one item at a time
    expect(find.byKey(const ValueKey('optout-copy-2')), findsNothing);   // an instruction has nothing to copy
    await t.pump(const Duration(seconds: 61));
    await t.pump();
    expect(_clip, '');                                                   // wiped
    expect(api.log, isEmpty);
    await _tap(t, find.byKey(const ValueKey('optout-form-sent')));
    expect(api.log, ['status:whitepages:awaiting_confirmation']);          // the site emails a link to confirm
    expect(find.text('go'), findsOneWidget);
  });

  testWidgets('confirm, waiting with days left, and the follow-up letter when a site is overdue', (t) async {
    final api = FakeApi(); final opener = FakeOpener();
    await _show(t, OptoutScreen(api: api, opener: opener.call));
    await _tap(t, find.byKey(const ValueKey('optout-confirm-open-mylife')));
    expect(opener.opened.last, 'https://www.mylife.com/confirm/xyz');
    await _tap(t, find.byKey(const ValueKey('optout-confirmed-mylife')));
    expect(api.log, contains('status:mylife:confirmed'));
    await _reveal(t, find.byKey(const ValueKey('optout-wait-infotracer')));
    expect(find.text('20 days left for their reply.'), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('optout-followup-peopleconnect')));
    expect(api.log, contains('followup:peopleconnect'));
    expect(find.text('Follow-up to PeopleConnect'), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('optout-followup-mail-0')));
    expect(opener.opened.last, startsWith('mailto:privacy@peopleconnect.us?subject=Second%20request'));
    await _tap(t, find.byKey(const ValueKey('optout-followup-sent')));
    expect(api.log, contains('status:peopleconnect:sent'));
  });

  testWidgets('nationwide opt-outs: California DROP only for California', (t) async {
    await _show(t, OptoutScreen(api: FakeApi(), opener: FakeOpener().call));
    await _reveal(t, find.byKey(const ValueKey('optout-nationwide-optout_prescreen')));
    expect(find.byKey(const ValueKey('optout-nationwide-optout_ca_drop'), skipOffstage: false), findsNothing);
    await _show(t, OptoutScreen(api: FakeApi(state: 'CA'), opener: FakeOpener().call));
    await _reveal(t, find.byKey(const ValueKey('optout-nationwide-optout_ca_drop')));
    expect(find.textContaining('DROP'), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('optout-nationwide-tick-optout_ca_drop')));
    expect((await SharedPreferences.getInstance()).getStringList('optout.nationwide.done'), ['optout_ca_drop']);
  });

  testWidgets('Today card only while something waits on the member; phone size, light and dark', (t) async {
    var opened = 0;
    final p = OptoutPlan.fromMap(_plan());
    await _show(t, Scaffold(body: ListView(children: [OptoutTodayCard(api: FakeApi(), plan: p, onOpen: () => opened++)])));
    expect(find.text('Confirm your MyLife removal'), findsOneWidget);
    await _tap(t, find.byKey(const ValueKey('optout-today')));
    expect(opened, 1);
    final done = OptoutPlan.fromMap({'brokers': [{'id': 'radaris', 'name': 'Radaris', 'status': 'gone'}]});
    await _show(t, Scaffold(body: ListView(children: [OptoutTodayCard(api: FakeApi(), plan: done, onOpen: () {})])));
    expect(find.byKey(const ValueKey('optout-today')), findsNothing);
    final fromNode = FakeApi();
    await _show(t, Scaffold(body: ListView(children: [OptoutTodayCard(api: fromNode, onOpen: () {})])));
    await _settle(t);
    expect(find.text('Confirm your MyLife removal'), findsOneWidget);
    for (final b in [Brightness.light, Brightness.dark]) {
      await _show(t, OptoutScreen(api: FakeApi(), opener: FakeOpener().call), b: b);
      await t.scrollUntilVisible(find.byKey(const ValueKey('optout-finished')), 300, scrollable: find.byType(Scrollable).first);
      expect(t.takeException(), isNull);
      await _show(t, OptoutScreen(api: FakeApi(hasProfile: false), opener: FakeOpener().call, autoSetup: false), b: b);
      expect(find.byKey(const ValueKey('optout-intro')), findsOneWidget);
    }
  });
}
