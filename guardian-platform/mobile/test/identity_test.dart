// Part 8 (CONTRACT-PART8.md, Module D): the Identity Shield on the phone. The home PC is a fake Api, the fingerprint
// step-up is a fake Presence (no Keystore, no BiometricPrompt), the unlock is a fake: no network, nothing leaves the test.
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/api.dart';
import 'package:security_center/g2/identity.dart';
import 'package:security_center/g2/identity_tools.dart';
import 'package:security_center/g2/presence.dart';
import 'package:security_center/g2/unlock.dart';
import 'package:security_center/theme.dart';

class FakePresence implements Presence {
  final asked = <String>[]; bool allow = true;
  @override
  Future<String?> token(BuildContext context, Api api, String action, {String? why}) async { asked.add(action); return allow ? 'pt_$action' : null; }
  @override
  Future<bool?> enrolled() async => true;
  @override
  Future<String?> enrol(Api api) async => null;
  final approved = <String>[];
  @override
  Future<bool> approve(BuildContext context, Api api, Map<String, dynamic> challenge) async { approved.add('${challenge['challenge_id']}'); return allow; }
}

class FakeUnlock implements Unlock {
  int asked = 0;
  @override
  Future<bool> confirm(BuildContext context, String reason) async { asked++; return true; }
}

class FakeApi extends Api {
  FakeApi() { servers = ['https://guardian.home.example']; token = 'gd_test'; }
  final log = <String>[];
  String verifyStatus = 'pending';
  int polls = 0;
  Map<String, dynamic> actReply = {'ok': true, 'intent': 'create_alias', 'result': {'alias': {'alias': {'id': 3, 'alias': 'shop.x7@aleeas.com', 'site': 'shop'}}}, '_status': 200};
  final aliasRows = <Map<String, dynamic>>[
    {'id': 1, 'provider': 'simplelogin', 'alias': 'news.k2@aleeas.com', 'site': 'newsletter', 'enabled': true, 'exposed': true, 'suggest_off': true},
  ];

  @override Future<Map<String, dynamic>> identitySummary() async => {
    'score': 62, 'next_steps': ['Freeze your credit at Experian'],
    'parts': [{'id': 'vault', 'label': 'Identity vault filled in', 'done': true}, {'id': 'freezes', 'label': 'Credit frozen', 'done': false, 'detail': '1 of 6 frozen'}],
    'step_up_enrolled': true, 'vault': 2, 'aliases': 1, 'freezes': {'frozen': 1, 'total': 6},
  };
  @override Future<Map<String, dynamic>> circle() async => {
    'me': {'name': "Mary's phone", 'role': 'owner'},
    'members': [{'id': 1, 'name': "Mary's phone", 'role': 'owner', 'you': true}, {'id': 2, 'name': 'sam-phone', 'role': 'verifier'}],
    'requests': [], 'holds': [], 'holds_waiting': 0,
  };
  @override Future<Map<String, dynamic>> members() async => {'members': [{'device': 'sam-phone', 'label': 'Sam', 'type': 'adult'}]};
  @override Future<Map<String, dynamic>> verifyContactPeople() async => {'people': [
    {'member': 'sam-phone', 'label': 'Sam', 'role': 'verifier', 'can_check': true},
    {'member': 'kim-phone', 'label': 'Kim', 'role': 'owner', 'can_check': false},
  ]};
  bool lfc = true;
  @override Future<Map<String, dynamic>> identitySettings() async => {'let_family_check': lfc, 'enrolled': true};
  @override Future<Map<String, dynamic>> setIdentitySettings(Map<String, dynamic> s, {String? presence}) async {
    log.add('settings:${s['let_family_check']}:$presence'); lfc = s['let_family_check'] == true; return {'let_family_check': lfc};
  }
  @override Future<Map<String, dynamic>> verifyContact(String claimed, String channel, {String? note}) async { log.add('verify:$claimed:$channel'); return {'id': 'vc1', 'status': 'pending'}; }
  @override Future<Map<String, dynamic>> verifyContactStatus(Object id) async { polls++; return {'id': id, 'status': polls >= 2 ? verifyStatus : 'waiting'}; }
  @override Future<Map<String, dynamic>> verifyContactAnswer(Object id, String answer) async { log.add('answer:$id:$answer'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> shieldCatalog() async => {
    'excluded': [{'category': 'hash_crackers', 'examples': 'Password hash crackers and lookup tables', 'reason': 'Cracking passwords is how accounts get stolen.'}],
  };
  @override Future<Map<String, dynamic>> aliases() async => {'providers': {'simplelogin': true, 'addy': false}, 'presence_required': true, 'aliases': aliasRows};
  @override Future<Map<String, dynamic>> aliasCreate(String site, String presence, {String? provider}) async {
    log.add('alias:$site:$presence');
    aliasRows.add({'id': 2, 'alias': 'shop.x7@aleeas.com', 'site': site, 'enabled': true});
    return {'alias': {'id': 2, 'alias': 'shop.x7@aleeas.com', 'site': site}};
  }
  @override Future<Map<String, dynamic>> aliasSet(Object id, bool enabled, {String? presence}) async { log.add('alias-set:$id:$enabled'); return {'alias': {}}; }
  @override Future<Map<String, dynamic>> aliasDelete(Object id, String presence) async { log.add('alias-del:$id:$presence'); aliasRows.removeWhere((a) => a['id'] == id); return {'deleted': true}; }
  @override Future<Map<String, dynamic>> vault() async => {
    'items': [{'id': 7, 'kind': 'passport', 'label': 'Passport', 'masked': 'US passport', 'issuer': 'US', 'expires': DateTime.now().add(const Duration(days: 40)).toIso8601String().substring(0, 10)}],
    'reminders': [{'id': 'ip_pin', 'kind': 'ip_pin', 'text': 'Get your IRS IP PIN in January', 'url': 'https://www.irs.gov/identity-theft-fraud-scams/get-an-identity-protection-pin'}],
    'freezes': [{'bureau': 'experian', 'name': 'Experian', 'status': 'frozen', 'since': 1760000000, 'freeze_url': 'https://www.experian.com/freeze/center.html', 'phone': '888-397-3742'}],
    'checklist': {'ip_pin': {'text': "Get this year's IRS Identity Protection PIN", 'done': false}, 'port_out_pin': {'text': 'Set a port-out PIN', 'done': true}},
    'presence_action': 'vault_edit',
  };
  @override Future<Map<String, dynamic>> identityChecklist(String item, bool done) async { log.add('check:$item:$done'); return {'ok': true}; }
  Map<String, dynamic>? savedItem; String? savedPresence;
  @override Future<Map<String, dynamic>> vaultSave(Map<String, dynamic> item, String presence) async { savedItem = item; savedPresence = presence; return {'item': {'id': 8}}; }
  @override Future<Map<String, dynamic>> vaultDelete(Object id, String presence) async { log.add('vault-del:$id:$presence'); return {'deleted': true}; }
  @override Future<Map<String, dynamic>> setFreeze(String bureau, String status) async { log.add('freeze:$bureau:$status'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> identityLedger() async => {'entries': [
    {'id': 1, 'ts': DateTime.now().millisecondsSinceEpoch ~/ 1000 - 60, 'actor': 'ai', 'action': 'create_alias', 'target': 'shop', 'status': 'done', 'presence': true},
    {'id': 2, 'ts': DateTime.now().millisecondsSinceEpoch ~/ 1000 - 3600, 'actor': 'human', 'action': 'check_number', 'target': '', 'status': 'refused', 'presence': false},
  ]};
  @override Future<Map<String, dynamic>> shieldHeaders(String raw) async {
    log.add('headers:${raw.length}');
    return {'verdict': 'scam_likely', 'level': 'scam_likely', 'score': 85, 'from': 'service@paypa1-secure.example', 'reply_to': 'collect@gmail.example',
      'display_name_spoof': true, 'auth': {'spf': 'fail', 'dkim': 'none', 'dmarc': 'fail'}, 'hops': [{'from': 'a', 'by': 'b'}],
      'mismatches': [{'id': 'reply_to', 'text': 'Replies go to a different address than the sender'}], 'reasons': ['Pretends to be PayPal'],
      'advice': "Don't reply or click anything in it."};
  }
  String? lastClaim;
  @override Future<Map<String, dynamic>> shieldNumber(String number, {String? claim, String? said}) async {
    lastClaim = claim; log.add('number:$number');
    return {'valid': true, 'e164': '+12565550100', 'place': 'Alabama', 'line_type': 'voip', 'level': 'caution', 'score': 55,
      'reasons': ['An internet number saying it is your bank'], 'reputation': {'reports': 3, 'category': 'scam'}, 'advice': 'Hang up and call the number on your card.'};
  }
  @override Future<Map<String, dynamic>> officialContacts(String q) async => {'matches': [{'name': 'Social Security Administration', 'phone': '800-772-1213', 'fraud_url': 'https://oig.ssa.gov/report/'}]};
  @override Future<Map<String, dynamic>> shieldIdentify(String text) async => {'matches': [
    {'type': 'card', 'label': 'Visa card number', 'value': '•••• 1111', 'masked': true, 'confidence': 'sure', 'advice': 'Never read a card number to a caller.'},
  ], 'count': 1, 'top': 'card'};
  @override Future<Map<String, dynamic>> shieldLookat(String url) async { log.add('lookat'); return {'scan_id': 'u1', 'status': 'pending'}; }
  int lookPolls = 0;
  @override Future<Map<String, dynamic>> shieldLookatResult(Object scanId) async {
    lookPolls++;
    return lookPolls < 2 ? {'status': 'pending'} : {'status': 'done', 'verdict': 'scam_likely', 'malicious': true, 'brands': ['PayPal'], 'final_host': 'paypa1.example',
      'advice': 'urlscan.io says this page is harmful.'};
  }
  @override Future<Map<String, dynamic>> shieldSiteHistory(String url) async => {'domain': 'paypa1.example', 'days_online': 6, 'reasons': ['Brand-new site']};
  // Part 8B: the safe look is the scam-watch report (202 pending, then polled)
  @override Future<Map<String, dynamic>> scamwatchReport(String url) async { log.add('scamwatch:$url'); return {'id': 'r1', 'status': 'pending', 'url': url, 'message': 'urlscan.io is opening the page.'}; }
  @override Future<Map<String, dynamic>> scamwatchReportGet(Object id) async {
    lookPolls++;
    return lookPolls < 2 ? {'id': id, 'status': 'pending'} : {'id': id, 'status': 'done', 'host': 'paypa1.example', 'level': 'scam_likely', 'score': 90,
      'verdict': 'This page asks for your Social Security number and sends it to another website.',
      'asks': [{'kind': 'ssn', 'label': 'Social Security number', 'strong': true}],
      'sends_to': [{'host': 'collect.example', 'kind': 'other_domain', 'carries': ['ssn']}],
      'brand_vs_domain': {'brand': 'PayPal', 'official_sites': ['paypal.com'], 'page_domain': 'paypa1.example', 'matches': false, 'seen_in': 'title'},
      'age_days': 6, 'age_source': 'registration', 'reasons': ['Brand-new site'], 'advice': "Don't type anything into it.",
      'report_links': [{'kind': 'netcraft', 'label': 'Report it to Netcraft', 'url': 'https://report.netcraft.com/report', 'paste': 'https://paypa1.example/login', 'note': 'You press send yourself.'}],
      'screenshot_url': 'https://urlscan.io/screenshots/x.png'};
  }
  String? actPresence; final acted = <String>[];
  @override Future<Map<String, dynamic>> advisorAct(String actionId, {String? presence}) async {
    acted.add(actionId); actPresence = presence;
    return actReply;
  }
}

Future<void> _show(WidgetTester tester, Widget child) async {
  tester.view.physicalSize = const Size(412, 915) * 2;
  tester.view.devicePixelRatio = 2;
  addTearDown(tester.view.reset);
  await tester.pumpWidget(MaterialApp(key: UniqueKey(), debugShowCheckedModeBanner: false, theme: appTheme(Brightness.light), builder: largerText, home: child));
  await _settle(tester);
  expect(tester.takeException(), isNull);
}

Future<void> _settle(WidgetTester t) async { for (var i = 0; i < 5; i++) { await t.pump(const Duration(milliseconds: 250)); } }

Future<void> _tap(WidgetTester t, Finder f) async {
  if (f.evaluate().isEmpty) await t.scrollUntilVisible(f, 200, scrollable: find.byType(Scrollable).first);
  await t.ensureVisible(f);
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
    Unlock.instance = FakeUnlock();
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, (call) async => null);
  });

  group('reading the node', () {
    test('the Identity Shield summary is read from lists or maps, and counts freezes', () {
      final v = IdentityView.fromMap({'score': 62.4, 'parts': [{'id': 'vault', 'done': true}, {'id': 'freezes', 'ok': false, 'hint': 'Freeze Experian'}],
          'freezes': [{'id': 'equifax', 'status': 'frozen'}, {'id': 'experian', 'status': 'not_frozen'}], 'step_up': true});
      expect(v.score, 62);
      expect(v.parts.map((p) => p.label), ['Identity vault filled in', 'Credit frozen']);
      expect(v.parts.last.route, 'identity.freezes');
      expect(v.parts.last.detail, 'Freeze Experian');
      expect((v.frozen, v.bureaus), (1, 2));
      expect(v.stepUp, isTrue);
      final m = IdentityView.fromMap({'summary': {'score': 90, 'breakdown': {'vault': 20, 'aliases': 0}}});
      expect(m.score, 90);
      expect(m.level.id, 'auto');
      expect(m.parts.firstWhere((p) => p.id == 'aliases').done, isFalse);
      expect(IdentityView.fromMap({}).words, 'Not measured yet');
    });

    test('Ask Guardian cards keep the presence action the node names, and map intents to screens', () {
      final a = AdvisorAction.fromReply({'actions': [
        {'id': 'act_1', 'intent': 'create_alias', 'params': {'site': 'shop'}, 'title': 'Make an email alias for shop', 'why': 'w', 'sensitive': true, 'presence_action': 'ai_action:create_alias'},
        {'id': 'act_2', 'intent': 'check_number', 'params': {'number': '2565550100'}, 'sensitive': false},
        {'intent': 'no_id'},
      ]});
      expect(a, hasLength(2));
      expect(a.first.presenceAction, 'ai_action:create_alias');
      expect(a.last.presenceAction, 'ai_action:check_number');
      expect(a.last.route, 'identity.number:2565550100');
      expect(const AdvisorAction(id: 'x', intent: 'add_vault_item', title: 't', params: {'kind': 'passport'}).route, 'identity.vault.add:passport');
      expect(AdvisorAction.resultWords('create_alias', {'ok': true, 'result': {'alias': {'alias': {'alias': 'a.b@aleeas.com'}}}}), contains('a.b@aleeas.com'));
      expect(AdvisorAction.resultWords('check_number', {'ok': false, 'message': 'Nope', '_status': 503}), 'Nope');
    });

    test('pasted email headers are recognised; an ordinary message is not', () {
      expect(looksLikeHeaders('Received: from mx.example\nFrom: "Bank" <a@b.example>\nTo: me@example.com\nSubject: Locked\nDate: Mon'), isTrue);
      expect(looksLikeHeaders('Your package is held. From: USPS. Click here'), isFalse);
    });

    test('presence words name the action in plain English', () {
      expect(presenceWords('alias_create'), 'Make a new email alias');
      expect(presenceWords('ai_action:create_alias'), 'Let Guardian do this for you');
      expect(presenceProblem('cancelled'), isNull);
      expect(presenceProblem('none_enrolled'), contains('screen lock'));
    });
  });

  group('screens', () {
    testWidgets('the hub shows the score, the step-up state and opens every tool by route', (t) async {
      final api = FakeApi(); final opened = <String>[];
      await _show(t, Scaffold(body: IdentityHub(api: api, open: opened.add)));
      expect(find.text('62'), findsOneWidget);
      expect(find.text('Getting there'), findsOneWidget);
      expect(find.text('Fingerprint check is on'), findsOneWidget);
      expect(find.text('1 of 6 frozen'), findsWidgets);
      await _tap(t, find.text('Verify a contact'));
      await _tap(t, find.text("Who's this number?"));
      await _tap(t, find.text('What Guardian did for you'));
      expect(opened, containsAllInOrder(['identity.verify', 'identity.number', 'identity.ledger']));
      await t.scrollUntilVisible(find.text("What Guardian won't do"), 200, scrollable: find.byType(Scrollable).first);
      expect(find.textContaining('Password hash crackers'), findsOneWidget);       // the node's excluded list replaces the bundled one
    });

    testWidgets('verify a contact: pick the family member, ask, and a "No" says plainly it is not them', (t) async {
      final api = FakeApi()..verifyStatus = 'not_them';
      await _show(t, VerifyContactScreen(api: api, poll: const Duration(milliseconds: 100)));
      expect(find.text('Sam'), findsOneWidget);                                  // the member's label, not the device key
      expect(find.text("Mary's phone"), findsNothing);                          // never yourself
      await _tap(t, find.text('Sam'));
      await _tap(t, find.text('Text'));
      await _tap(t, find.text('Ask Sam now'));
      expect(api.log, contains('verify:sam-phone:text'));
      for (var i = 0; i < 6; i++) { await t.pump(const Duration(milliseconds: 150)); }
      expect(find.text('It is NOT Sam'), findsOneWidget);
      expect(find.text('Check the safe word'), findsNothing);                   // no router handed in
    });

    testWidgets("verify a contact: someone who has not opted in can't be picked, and the opt-in needs the fingerprint", (t) async {
      final api = FakeApi();
      await _show(t, VerifyContactScreen(api: api));
      expect(find.textContaining("Hasn't switched on"), findsOneWidget);
      await t.scrollUntilVisible(find.text("Let my family check it's really me"), 200, scrollable: find.byType(Scrollable).first);
      await _tap(t, find.text("Let my family check it's really me"));
      expect(presence.asked, ['identity_settings']);
      expect(api.log, contains('settings:false:pt_identity_settings'));
    });

    testWidgets('verify a contact: no answer within the time says "call them back"', (t) async {
      final api = FakeApi()..verifyStatus = 'waiting';
      await _show(t, VerifyContactScreen(api: api, poll: const Duration(milliseconds: 100), timeout: const Duration(milliseconds: 300)));
      await _tap(t, find.text('Sam'));
      await _tap(t, find.text('Ask Sam now'));
      for (var i = 0; i < 8; i++) { await t.pump(const Duration(milliseconds: 150)); }
      expect(find.text("Couldn't confirm"), findsOneWidget);
      expect(find.textContaining('Call them back on the number you already have'), findsOneWidget);
    });

    testWidgets('the claimed person answers No or Yes; Yes asks for the unlock first', (t) async {
      final api = FakeApi();
      final unlock = FakeUnlock(); Unlock.instance = unlock;
      await _show(t, VerifyAnswerScreen(api: api, request: const {'id': 'vc9', 'from': 'Mary', 'channel': 'call'}));
      expect(find.text('Are you contacting Mary right now by a phone call?'), findsOneWidget);
      await _tap(t, find.text('No'));
      expect(api.log, ['answer:vc9:no']);
      expect(unlock.asked, 0);
      expect(find.textContaining('has been told it is not you'), findsOneWidget);
      await _show(t, VerifyAnswerScreen(api: api, request: const {'id': 'vc10', 'from': 'Mary', 'channel': 'text'}));
      await _tap(t, find.text("Yes, it's me"));
      expect(unlock.asked, 1);
      expect(api.log.last, 'answer:vc10:yes');
    });

    testWidgets('aliases: making one asks for the fingerprint, deleting asks again, turning off does not', (t) async {
      final api = FakeApi();
      await _show(t, AliasesScreen(api: api));
      expect(find.text('news.k2@aleeas.com'), findsOneWidget);
      expect(find.textContaining('Leaked or spammed'), findsOneWidget);
      await t.enterText(find.byType(TextField), 'shop');
      await _tap(t, find.text('Make'));
      expect(presence.asked, ['alias_create']);
      expect(api.log, contains('alias:shop:pt_alias_create'));
      await t.tap(find.byType(Switch).first);
      await _settle(t);
      expect(api.log, contains('alias-set:1:false'));
      expect(presence.asked, ['alias_create']);                                  // no step-up to turn one off
      await _tap(t, find.byTooltip('Delete').first);
      await _tap(t, find.widgetWithText(FilledButton, 'Delete'));
      expect(presence.asked.last, 'alias_delete');
      expect(api.log, contains('alias-del:1:pt_alias_delete'));
    });

    testWidgets('aliases: a cancelled fingerprint changes nothing', (t) async {
      final api = FakeApi(); presence.allow = false;
      await _show(t, AliasesScreen(api: api));
      await t.enterText(find.byType(TextField), 'shop');
      await _tap(t, find.text('Make'));
      expect(api.log.where((l) => l.startsWith('alias:')), isEmpty);
    });

    testWidgets('the vault shows masked items and reminders; adding sends the value once, behind the fingerprint', (t) async {
      final api = FakeApi();
      await _show(t, VaultScreen(api: api));
      expect(find.textContaining('Passport'), findsWidgets);
      expect(find.textContaining('Expires in'), findsOneWidget);
      expect(find.text('Get your IRS IP PIN in January'), findsOneWidget);
      await t.scrollUntilVisible(find.text("Get this year's IRS Identity Protection PIN"), 200, scrollable: find.byType(Scrollable).first);
      await _tap(t, find.text("Get this year's IRS Identity Protection PIN"));
      expect(api.log, contains('check:ip_pin:true'));
      await _tap(t, find.text('Add'));
      await t.enterText(find.widgetWithText(TextField, 'Licence number (or the last 4)'), 'D1234567');
      await t.enterText(find.widgetWithText(TextField, 'State (2 letters, like AL)'), 'al');
      await _tap(t, find.text('Save with my fingerprint'));
      expect(presence.asked.single, 'vault_edit');
      expect(api.savedItem, {'kind': 'drivers_license', 'value': 'D1234567', 'state': 'AL'});
      expect(api.savedPresence, 'pt_${presence.asked.single}');
      expect(find.text('D1234567'), findsNothing);                              // the form is gone, nothing echoed back
    });

    testWidgets('credit freezes: six bureaus with the node\'s status merged in; marking one is a plain record', (t) async {
      final api = FakeApi();
      await _show(t, FreezesScreen(api: api));
      expect(find.text('1 of 6 frozen'), findsOneWidget);
      expect(find.text('Frozen'), findsOneWidget);
      expect(find.text('Equifax'), findsOneWidget);
      await _tap(t, find.text('Mark what I did').first);
      await _tap(t, find.text('It is frozen'));
      expect(api.log, contains('freeze:equifax:frozen'));
      expect(presence.asked, isEmpty);
    });

    testWidgets('headers: a spoofed email shows the verdict, the failed checks and the mismatches', (t) async {
      final api = FakeApi();
      const raw = 'Received: from x\nFrom: a\nTo: b\nSubject: c';
      await _show(t, HeadersScreen(api: api, initial: raw));
      expect(api.log, ['headers:${raw.length}']);                              // checked once, as pasted
      expect(find.text('This email is pretending to be someone else'), findsOneWidget);
      await t.scrollUntilVisible(find.text('SPF: fail'), 200, scrollable: find.byType(Scrollable).first);
      expect(find.text('SPF: fail'), findsOneWidget);
      expect(find.text('DKIM: none'), findsOneWidget);
      expect(find.textContaining('Replies go to a different address'), findsOneWidget);
      expect(find.text('The name it shows is not the address it came from.'), findsOneWidget);
    });

    testWidgets("who's this number: the claim is sent, the line type is in plain words, and the official number is offered", (t) async {
      final api = FakeApi();
      await _show(t, NumberScreen(api: api, initial: '256-555-0100'));
      expect(find.text('An internet number (VoIP)'), findsOneWidget);
      expect(find.text('3 reports as scam'), findsOneWidget);
      expect(find.text('This number looks like a scam'), findsOneWidget);        // reported as scam outranks "caution"
      await t.scrollUntilVisible(find.widgetWithText(TextField, 'Who they said they are'), 200, scrollable: find.byType(Scrollable).first);
      await t.enterText(find.widgetWithText(TextField, 'Who they said they are'), 'Social Security');
      await _tap(t, find.text('Find'));
      expect(find.text('Hang up, then call Social Security Administration at 800-772-1213.'), findsOneWidget);
    });

    testWidgets('what is this: a card number is only ever shown masked', (t) async {
      final api = FakeApi();
      await _show(t, WhatIsThisScreen(api: api, initial: '4111 1111 1111 1111'));
      await _tap(t, find.text('What is it?'));
      expect(find.text('Visa card number'), findsOneWidget);
      expect(find.text('- •••• 1111'), findsOneWidget);
      expect(find.textContaining('4111 1111 1111 1111'), findsOneWidget);       // only in the box the person typed into
    });

    testWidgets('safe look: the scam-watch report is polled until done and says what the page asks for', (t) async {
      final api = FakeApi();
      await _show(t, SafeLookScreen(api: api, initial: 'https://paypa1.example/login', pollEvery: const Duration(milliseconds: 100), opener: (_) async => true));
      for (var i = 0; i < 6; i++) { await t.pump(const Duration(milliseconds: 150)); }
      expect(api.log, contains('scamwatch:https://paypa1.example/login'));      // a shared link starts the look by itself
      expect(find.text('This page asks for your Social Security number and sends it to another website.'), findsOneWidget);
      expect(find.text('Social Security number'), findsOneWidget);
      await t.scrollUntilVisible(find.textContaining('6 days old'), 200, scrollable: find.byType(Scrollable).first);
      expect(api.lookPolls, 2);
    });

    testWidgets('the ledger marks AI actions and fingerprint-confirmed ones', (t) async {
      await _show(t, LedgerScreen(api: FakeApi()));
      expect(find.text('Made an email alias'), findsOneWidget);
      expect(find.textContaining("Guardian's helper, after your tap"), findsOneWidget);
      expect(find.byIcon(Icons.fingerprint), findsOneWidget);
      expect(find.text('Not done'), findsOneWidget);
    });

    testWidgets('an action card: "Do it" asks for the fingerprint when sensitive, then shows the result', (t) async {
      final api = FakeApi(); final opened = <String>[];
      const a = AdvisorAction(id: 'act_1', intent: 'create_alias', title: 'Make an email alias for shop', why: 'One address per site', sensitive: true,
          params: {'site': 'shop'}, presenceAction: 'ai_action:create_alias');
      await _show(t, Scaffold(body: ListView(children: [ActionCard(api: api, action: a, open: opened.add)])));
      expect(find.text('Needs your fingerprint first.'), findsOneWidget);
      await _tap(t, find.text('Do it'));
      expect(presence.asked, ['ai_action:create_alias']);
      expect(api.acted, ['act_1']);
      expect(api.actPresence, 'pt_ai_action:create_alias');
      expect(find.text('Made shop.x7@aleeas.com. Use it to sign up there.'), findsOneWidget);
      await _tap(t, find.text('See it on the record'));
      expect(opened, ['identity.ledger']);
    });

    testWidgets('an action card: a 428 from the node brings up the fingerprint and tries once more', (t) async {
      final api = FakeApi()..actReply = {'message': "Confirm it's you with your fingerprint first.", 'needs_presence': true, '_status': 428};
      const a = AdvisorAction(id: 'act_2', intent: 'start_optout', title: 'Ask people-search sites to remove me', presenceAction: 'ai_action:start_optout');
      await _show(t, Scaffold(body: ListView(children: [ActionCard(api: api, action: a, open: (_) {})])));
      await _tap(t, find.text('Do it'));
      expect(presence.asked, ['ai_action:start_optout']);
      expect(api.acted, ['act_2', 'act_2']);
    });
  });
}

