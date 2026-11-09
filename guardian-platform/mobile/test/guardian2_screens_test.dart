// Guardian 2 (CONTRACT-PART4.md, Mobile): every main screen of the new shell, rendered with realistic fake data at a
// phone size (412×915) and a tablet size (1280×800), light and dark. The node's replies are faked (no network).
// SHOTS=<dir> also writes a PNG of each screen so the owner can see the real-world look:
//   SHOTS=E:\Guardian\guardian2-shots flutter test test\guardian2_screens_test.dart
import 'dart:io';
import 'dart:ui' as ui;
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/api.dart';
import 'package:security_center/apps.dart';
import 'package:security_center/calls.dart';
import 'package:security_center/circle.dart';
import 'package:security_center/g2/agents.dart';
import 'package:security_center/g2/ask.dart';
import 'package:security_center/g2/cards.dart';
import 'package:security_center/g2/explore.dart';
import 'package:security_center/g2/family.dart';
import 'package:security_center/g2/how_approvals.dart';
import 'package:security_center/g2/levels.dart';
import 'package:security_center/g2/models.dart';
import 'package:security_center/g2/money_hub.dart';
import 'package:security_center/g2/money_app_screens.dart';
import 'package:security_center/g2/money_model.dart';
import 'package:security_center/g2/onboarding.dart';
import 'package:security_center/g2/protect_grid.dart';
import 'package:security_center/g2/shell.dart';
import 'package:security_center/g2/today.dart';
import 'package:security_center/g2/unlock.dart';
import 'package:security_center/messages.dart';
import 'package:security_center/theme.dart';
import 'package:security_center/updater.dart';

final _now = DateTime.now().millisecondsSinceEpoch / 1000;

Map<String, dynamic> _p(String id, String merchant, num amount, String level, String status, String category, {num ago = 0, List<String> reasons = const [],
    String advice = '', String? member, Map<String, dynamic>? actor, num? expiresIn, Map<String, dynamic>? ai}) => {
  'request_id': id, 'merchant': {'name': merchant}, 'amount': amount, 'currency': 'USD', 'level': level, 'decision': status, 'category': category,
  'ts': _now - ago, 'reasons': reasons, 'advice': advice, if (member != null) 'member_label': member, 'actor': actor ?? {'kind': 'human', 'name': member ?? 'Sarah'},
  if (expiresIn != null) 'expires_at': _now + expiresIn, if (ai != null) 'ai': ai,
};

final kPending = [
  _p('r1', 'Riverside Electronics', 649.00, 'confirm', 'pending', 'shopping', ago: 240, expiresIn: 1320,
      reasons: ['Over your \$500 limit for a single purchase', 'First time at this shop'], advice: 'More than you usually spend on shopping. If you meant it, approve; otherwise it simply expires.'),
  _p('r2', 'freshmarket.example', 86.40, 'confirm', 'pending', 'groceries', ago: 900, expiresIn: 80000,
      actor: {'kind': 'agent', 'id': 'a1', 'name': 'Shopping helper'}, reasons: ['Your assistant has not used this shop before']),
  _p('r3', 'Gift card kiosk, Corner Pharmacy', 500.00, 'family', 'pending', 'gift_cards', ago: 300, member: 'Grandma Rose', expiresIn: 1500,
      reasons: ['Gift cards are how most scammers ask to be paid', 'Rose was on a phone call when this started'],
      advice: 'Call Rose before approving. A real company or government office never asks for gift cards.', ai: {'used': true, 'raised_to': 'family', 'note': 'a call was active'}),
  _p('r4', 'Pixel Arcade game store', 79.99, 'family', 'pending', 'entertainment', ago: 1800, member: 'Sam', expiresIn: 70000,
      reasons: ["Over Sam's \$50 limit", 'Over the entertainment allowance']),
];

final kHistory = [
  _p('h1', 'Corner Grocery', 42.18, 'notify', 'approved', 'groceries', ago: 3600 * 2, reasons: ['Groceries is at 82% of this month']),
  _p('h2', 'Main Street Diner', 28.50, 'auto', 'approved', 'dining', ago: 3600 * 5),
  _p('h3', 'secure-parcel-fees.example', 3.99, 'block', 'declined', 'other', ago: 3600 * 9,
      reasons: ['This site was registered 2 days ago and copies a delivery company', 'It asks for card details for a "redelivery fee"'], advice: 'Close the page. Real carriers do not charge redelivery fees by text.'),
  _p('h4', 'StreamFlix', 15.49, 'auto', 'approved', 'subscriptions', ago: 86400 * 1.2),
  _p('h5', 'City Pharmacy', 23.10, 'auto', 'approved', 'health', ago: 86400 * 1.5),
  _p('h6', 'Hardware Depot', 214.00, 'confirm', 'approved', 'shopping', ago: 86400 * 2, reasons: ['Over your shopping envelope']),
  _p('h7', 'CoinBank crypto ATM', 900.00, 'block', 'declined', 'crypto', ago: 86400 * 3, member: 'Grandma Rose',
      reasons: ['A crypto ATM during a phone call is the classic scam pattern']),
  _p('h8', 'Corner Grocery', 61.75, 'auto', 'approved', 'groceries', ago: 86400 * 4),
];

final kBudget = {'month': '2026-10', 'total': {'limit': 1860, 'spent': 1478.50}, 'envelopes': [
  {'category': 'groceries', 'limit': 500, 'spent': 410.20, 'projected': 560},
  {'category': 'dining', 'limit': 200, 'spent': 182, 'projected': 260},
  {'category': 'shopping', 'limit': 500, 'spent': 612, 'projected': 640},
  {'category': 'subscriptions', 'limit': 80, 'spent': 54.47, 'rollover': true},
  {'category': 'gifts', 'limit': 150, 'spent': 40},
  {'category': 'transport', 'limit': 250, 'spent': 120.30},
  {'category': 'health', 'limit': 120, 'spent': 35.10},
  {'category': 'entertainment', 'limit': 60, 'spent': 24.41},
]};

class FakeApi extends Api {
  FakeApi() { servers = ['https://guardian.home.example']; token = 'gd_test'; }
  final log = <String>[];
  @override Future<Map<String, dynamic>> purchasesPending() async => {'pending': kPending};
  @override Future<Map<String, dynamic>> purchases({String? member, int days = 30, int limit = 100}) async => {'purchases': kHistory};
  @override Future<Map<String, dynamic>> purchaseDecide(String id, String decision, {String? note}) async { log.add('decide:$id:$decision'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> purchasePolicy({String? member}) async => member == 'Sam'
      ? {'member_type': 'teen', 'auto_under': 20, 'confirm_over': 50, 'family_over': 150}
      : {'member_type': 'adult', 'auto_under': 100, 'confirm_over': 500, 'family_over': 2500, 'blocked_categories': []};
  @override Future<Map<String, dynamic>> setPurchasePolicy(Map<String, dynamic> policy, {String? member}) async { log.add('policy'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> purchaseLevels() async => {'levels': [{'id': 'auto', 'text': 'Approved silently and counted in your budget.'}]};
  @override Future<Map<String, dynamic>> purchaseRequest(Map<String, dynamic> request) async { log.add('request:${request['cart_hash']}');
    return {'request_id': 'q1', 'level': 'notify', 'decision': 'approved', 'reasons': ['Inside your limits'], 'approval_token': 'ga_x.q1'}; }
  @override Future<Map<String, dynamic>> budget({String? member}) async => member == 'Sam'
      ? {'month': '2026-10', 'envelopes': [{'category': 'entertainment', 'limit': 40, 'spent': 31}, {'category': 'dining', 'limit': 30, 'spent': 12}]}
      : member == 'mia-phone' ? {'month': '2026-10', 'envelopes': [{'category': 'kids', 'limit': 20, 'spent': 6}]} : kBudget;
  @override Future<Map<String, dynamic>> setBudget(String category, num limit, {String? member, bool? rollover}) async { log.add('budget:$category:$limit'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> budgetInsights({String? member}) async => {};
  @override Future<Map<String, dynamic>> budgetSuggest({String? member}) async => {'envelopes': [
    {'category': 'groceries', 'limit': 520, 'why': 'You spent about \$495 a month'}, {'category': 'dining', 'limit': 180, 'why': 'Mostly Friday dinners'},
    {'category': 'subscriptions', 'limit': 60, 'why': 'Four regular charges'}]};
  @override Future<Map<String, dynamic>> cards() async => {'cards': [
    {'id': 'c1', 'label': 'Everyday', 'last4': '4821', 'network': 'sandbox', 'status': 'active', 'controls': {'per_txn_max': 300, 'monthly_max': 1500, 'block_mcc': ['5947', '6051']}},
    {'id': 'c2', 'label': 'Groceries', 'last4': '1937', 'network': 'sandbox', 'status': 'active', 'controls': {}}]};
  @override Future<Map<String, dynamic>> cardControls(String id, Map<String, dynamic> controls) async { log.add('controls:$id'); return {'ok': true}; }
  @override Future<Map<String, dynamic>> cardSimulate(String id, Map<String, dynamic> merchant, num amount) async { log.add('tap:$id:${merchant['name']}:$amount');
    return {'approved': false, 'decision': 'declined', 'level': 'confirm', 'request_id': 'r9', 'simulated': true,
        'reason': 'Over your \$500 limit for one purchase: approve it on your phone and try again',
        'reasons': ['Over your \$500 limit for one purchase', 'Approve it on your phone and tap again'],
        'budget': {'envelope': 'shopping', 'spent': 612, 'limit': 500, 'after': 1261}}; }
  @override Future<Map<String, dynamic>> agents() async => {'agents': [
    {'id': 'a1', 'name': 'Shopping helper', 'last_used': _now - 900, 'spent_today': 42.18,
     'limits': {'per_purchase_max': 100, 'daily_max': 200, 'allowed_categories': ['groceries', 'shopping'], 'require_confirm_new_merchant': true}}]};
  @override Future<Map<String, dynamic>> createAgent(String name, Map<String, dynamic> limits, {String? member}) async { log.add('agent:$name');
    return {'id': 'a2', 'token': 'gag_7Qm2xV9pLk4sT8wZr1Nd', 'limits': limits}; }
  @override Future<void> revokeAgent(String id) async { log.add('revoke:$id'); }
  @override Future<Map<String, dynamic>> advisorInsights({String? member}) async => {
    'briefing': 'Groceries is at 82% with 13 days to go. Dining is nearly used up, so a dinner out this week will ask for a quick OK.',
    'insights': ['You have paid StreamFlix and two other video services this month: about \$41 together.', 'Riverside Electronics is new to you. It checks out as a real shop.']};
  @override Future<Map<String, dynamic>> advisorAsk(String question, {String? member}) async => {
    'answer': 'You have \$89.80 left for groceries this month, with 13 days to go. That is about \$7 a day. Your usual week is \$95, so the last few days may need a quick OK.',
    'suggestions': [{'label': 'Open groceries', 'action': 'money.envelope:groceries'}, {'label': 'Change the limit', 'action': 'money.envelopes'}]};
  @override Future<Map<String, dynamic>> advisorAdvice(String requestId) async => requestId == 'r1'
      ? {'explanation': 'You have not shopped here before and it is more than your usual shopping trip.', 'best_option': 'If this is the TV you planned for, approve. If someone asked you to buy it, wait and call them back first.', 'why': 'New shop, large amount'}
      : {};
  @override Future<Map<String, dynamic>> advisorOnboarding() async => {'questions': [
    {'id': 'member_type', 'text': 'Who is this phone for?', 'help': 'This sets sensible limits. You can change them later.',
     'options': [{'id': 'adult', 'label': 'Me'}, {'id': 'elder', 'label': 'An older family member'}, {'id': 'teen', 'label': 'A teenager'}, {'id': 'child', 'label': 'A child'}]},
    {'id': 'comfort', 'text': 'How comfortable are you with technology?', 'options': [{'id': 'plain', 'label': 'Keep it simple'}, {'id': 'standard', 'label': 'Comfortable'}, {'id': 'detailed', 'label': 'Show me the details'}]},
    {'id': 'goals', 'text': 'What matters most with money?', 'multi': true, 'options': [{'id': 'stay_safe', 'label': 'Stay safe from scams'}, {'id': 'save', 'label': 'Save more'}]},
    {'id': 'signoff', 'text': 'Who should sign off on big purchases?', 'options': [{'id': 'family', 'label': 'A family member I trust'}, {'id': 'me', 'label': 'Only me'}]},
    {'id': 'agents', 'text': 'Does an AI assistant buy things for you?', 'options': [{'id': 'none', 'label': 'No'}, {'id': 'yes', 'label': 'Yes'}]},
  ]};
  @override Future<Map<String, dynamic>> setAdvisorProfile(Map<String, dynamic> profile, {String? member}) async { log.add('profile:${profile['member_type']}:${profile['goals']}'); return {'ok': true}; }
  // the existing screens on the same pages
  @override Future<Map<String, dynamic>> assuranceCard() async => {'verdict': 'CERTIFIED', 'checked_at': _now - 600, 'seal': 'a9c3f17b2e4d6081',
    'checks': [for (var i = 1; i <= 6; i++) {'id': 'C$i', 'ok': true}]};
  @override Future<Map<String, dynamic>> payStatus() async => {'armed_until': null, 'reason': null};
  @override Future<Map<String, dynamic>> safewordStatus() async => {'set': true};
  @override Future<Map<String, dynamic>> accountHealth() async => {'status': 'amber', 'checklist': []};
  @override Future<Map<String, dynamic>> drillConsent(bool on) async => {'ok': true};
}

class FakeUnlock implements Unlock {
  int asked = 0;
  @override Future<bool> confirm(BuildContext context, String reason) async { asked++; return true; }
}

Map<String, dynamic> _view() => {
  'me': {'id': 1, 'name': "Sarah's phone", 'role': 'owner'},
  'members': [
    {'id': 1, 'name': "Sarah's phone", 'role': 'owner', 'last_seen': _now - 30, 'you': true},
    {'id': 2, 'name': 'Grandma Rose', 'role': 'owner', 'last_seen': _now - 400},
    {'id': 3, 'name': 'Daniel Carter', 'role': 'verifier', 'last_seen': _now - 5000},
    {'id': 4, 'name': 'Sam', 'role': 'owner', 'last_seen': _now - 1200},
    {'id': 5, 'name': 'Rosa (home aide)', 'role': 'caregiver', 'last_seen': _now - 7200},
  ],
  'requests': [{'id': 'q', 'ts': _now - 700, 'from': 'Grandma Rose', 'from_you': false, 'kind': 'message', 'summary': 'A text says my parcel is held. Is this real?',
      'score': 0, 'alert': false, 'status': 'open'}],
  'holds': [], 'holds_waiting': 0,
};

CircleModel _circle(Api api) => CircleModel(api)
  ..view = _view()
  ..dash = {'node': 'home-pc', 'recent': [
    {'ts': _now - 3600 * 3, 'device': "Grandma Rose's iPad", 'label': 'Fake sign-in page', 'status': 'blocked'},
    {'ts': _now - 3600 * 7, 'device': "Sam's phone", 'label': 'Free Robux generator', 'status': 'blocked'}]}
  ..profiles = [
    {'device': "Sarah's phone", 'label': 'Sarah', 'type': 'adult', 'you': true},
    {'device': 'Grandma Rose', 'label': 'Grandma Rose', 'type': 'elder'},
    {'device': 'Daniel Carter', 'label': 'Daniel', 'type': 'adult'},
    {'device': 'Sam', 'label': 'Sam', 'type': 'teen'},
    {'device': 'Rosa (home aide)', 'label': 'Rosa', 'type': 'caregiver'},
    {'device': 'mia-phone', 'label': 'Mia', 'type': 'child', 'last_seen': _now - 4000},
  ]
  ..coverage = [
    {'device': "Sarah's phone", 'percent': 100}, {'device': 'Grandma Rose', 'percent': 91}, {'device': 'Daniel Carter', 'percent': 100},
    {'device': 'Sam', 'percent': 80}, {'device': 'mia-phone', 'percent': 60},
  ]
  ..caregiverLog = [{'ts': _now - 600, 'device': 'Rosa', 'action': 'viewed_alert', 'target': 'scam call'}, {'ts': _now - 86400, 'device': 'Rosa', 'action': 'read_payees', 'target': ''}]
  ..updated = DateTime.now();

MoneyModel _money(Api api) => MoneyModel(api)
  ..pending = kPending.map(Purchase.fromJson).toList()
  ..history = kHistory.map(Purchase.fromJson).toList()
  ..budget = Budget.fromJson(kBudget)
  ..cards = [CardInfo.fromJson({'id': 'c1', 'label': 'Everyday', 'last4': '4821', 'controls': {'per_txn_max': 300, 'monthly_max': 1500, 'block_mcc': ['5947', '6051']}}),
             CardInfo.fromJson({'id': 'c2', 'label': 'Groceries', 'last4': '1937'})]
  ..agents = [AgentInfo.fromJson({'id': 'a1', 'name': 'Shopping helper', 'last_used': _now - 900, 'spent_today': 42.18,
      'limits': {'per_purchase_max': 100, 'daily_max': 200, 'allowed_categories': ['groceries', 'shopping'], 'require_confirm_new_merchant': true}})]
  ..policy = Policy.fromJson({'member_type': 'adult', 'auto_under': 100, 'confirm_over': 500, 'family_over': 2500})
  ..briefing = 'Groceries is at 82% with 13 days to go. Dining is nearly used up, so a dinner out this week will ask for a quick OK.'
  ..insights = ['You have paid StreamFlix and two other video services this month: about \$41 together.', 'Riverside Electronics is new to you. It checks out as a real shop.']
  ..loaded = true;

CallStore _calls() => CallStore()..calls = [
  SuspectCall(id: '1', number: '+1 256 555 0100', at: DateTime.now().millisecondsSinceEpoch - 3600000 * 4, action: 'reject', category: 'scam'),
  SuspectCall(id: '2', number: '+1 334 555 0142', at: DateTime.now().millisecondsSinceEpoch - 3600000 * 26, action: 'allow', category: 'unknown'),
];

MessageStore _messages() => MessageStore()..enabled = true
  ..apps = [ConnectedApp('com.google.android.apps.messaging', 'Messages', true, true), ConnectedApp('com.whatsapp', 'WhatsApp', true, true)]
  ..messages = [FlaggedMessage(id: 'm1', app: 'Messages', pkg: 'com.google.android.apps.messaging', at: DateTime.now().millisecondsSinceEpoch - 3600000 * 6,
      score: 85, link: 'block', host: 'usps-redelivery.example', cues: ['Pressure to act right now'], evidence: [], advice: 'Do not use the link.')];

const _sizes = {'phone': (Size(412, 915), 2.0), 'tablet': (Size(1280, 800), 1.5)};

/// Pump [child] at [size] in [b], run [act] (taps, typing), check nothing overflowed, and save the PNG when SHOTS is set.
Future<void> _shot(WidgetTester tester, String name, String size, Brightness b, Widget child, {Future<void> Function(WidgetTester t)? act, int pages = 1}) async {
  final (logical, dpr) = _sizes[size]!;
  tester.view.physicalSize = logical * dpr;
  tester.view.devicePixelRatio = dpr;
  addTearDown(tester.view.reset);
  final key = GlobalKey();
  await tester.pumpWidget(RepaintBoundary(key: key, child: MaterialApp(debugShowCheckedModeBanner: false, theme: appTheme(b), darkTheme: appTheme(Brightness.dark),
      themeMode: b == Brightness.dark ? ThemeMode.dark : ThemeMode.light, builder: largerText, home: child)));
  await tester.pump(const Duration(milliseconds: 100));
  await tester.pump(const Duration(milliseconds: 900));
  if (act != null) await act(tester);
  _noErrors(tester, '$name $size');
  final dir = Platform.environment['SHOTS'];
  if (dir == null) return;
  Directory(dir).createSync(recursive: true);
  final mode = b == Brightness.dark ? 'dark' : 'light';
  for (var page = 0; page < pages; page++) {
    await tester.runAsync(() async {
      final img = await (key.currentContext!.findRenderObject() as RenderRepaintBoundary).toImage(pixelRatio: dpr);
      final png = await img.toByteData(format: ui.ImageByteFormat.png);
      File('$dir/g2-$name-$size-$mode${page == 0 ? '' : '-${page + 1}'}.png').writeAsBytesSync(png!.buffer.asUint8List());
    });
    if (page == pages - 1) break;
    final scroll = find.byType(Scrollable);
    if (scroll.evaluate().isEmpty) break;
    await tester.drag(scroll.first, Offset(0, -logical.height * .8));
    await tester.pump(const Duration(milliseconds: 600));
    _noErrors(tester, '$name $size scrolled');
  }
}

/// No layout or build error; an error is printed in full (with the widget that caused it) before failing.
void _noErrors(WidgetTester tester, String what) {
  final e = tester.takeException();
  if (e != null) debugPrint('$what: ${e is FlutterError ? e.toStringDeep() : e}');
  expect(e, isNull, reason: what);
}

/// Scroll the widget into view, then tap it.
Future<void> _tap(WidgetTester t, Finder f) async {
  await t.ensureVisible(f.first);
  await t.pump(const Duration(milliseconds: 50));
  await t.tap(f.first);
  await t.pump();                       // the frame that starts any route or sheet animation; the caller's pump then advances it
}

/// Security Center's four tabs (Today · Protect · Family · Explore), or Guardian Money's (Home · Budget · Family · More).
Widget _inShell(int index, Widget page, {int moneyBadge = 2, int familyBadge = 3, bool money = false}) => GuardianShell(index: index, onSelect: (_) {},
    pages: [for (var i = 0; i < 4; i++) i == index ? page : const SizedBox.shrink()],
    tabs: money ? moneyTabs(waiting: moneyBadge, family: familyBadge) : guardianTabs(family: familyBadge),
    mark: money ? Icons.account_balance_wallet_rounded : Icons.shield_rounded);

void main() {
  setUpAll(() async {
    SharedPreferences.setMockInitialValues({});
    Unlock.instance = FakeUnlock();
    final dir = Platform.environment['SHOTS'];
    final root = Platform.environment['FLUTTER_ROOT'];
    if (dir == null || root == null) return;                       // real fonts only matter for the PNGs
    final fonts = Directory('$root/bin/cache/artifacts/material_fonts');
    for (final (family, file) in [('Roboto', 'Roboto-Regular.ttf'), ('Roboto', 'Roboto-Medium.ttf'), ('Roboto', 'Roboto-Bold.ttf'),
                                  ('Roboto', 'Roboto-Black.ttf'), ('MaterialIcons', 'MaterialIcons-Regular.otf'),
                                  ('monospace', 'Roboto-Medium.ttf')]) {          // the token and MCP snippet (a phone has a real monospace)
      final f = File('${fonts.path}/$file');
      if (f.existsSync()) await (FontLoader(family)..addFont(Future.value(ByteData.sublistView(f.readAsBytesSync())))).load();
    }
  });

  // ---------------------------------------------------------------- logic
  test('levels parse whatever the node sends, and each has its own accent', () {
    expect(Level.parse('auto'), Level.auto);
    expect(Level.parse('L3'), Level.family);
    expect(Level.parse(4), Level.block);
    expect(Level.parse('confirm'), Level.confirm);
    expect(Level.parse('nonsense'), isNull);
    expect(Level.values.map((l) => l.accent).toSet().length, 5);
  });

  test('the explainer slider follows the member policy; risky categories and assistants only raise', () {
    final elder = Policy.defaultsFor('elder');
    expect(elder.levelFor(20), Level.auto);
    expect(elder.levelFor(60), Level.notify);
    expect(elder.levelFor(300), Level.confirm);
    expect(elder.levelFor(900), Level.family);
    expect(elder.levelFor(10, category: 'gift_cards'), Level.family);
    expect(elder.levelFor(10, category: 'gift_cards', agent: true), Level.block);
    expect(elder.levelFor(5, agent: true, newMerchant: true), Level.confirm);
    expect(Policy.defaultsFor('child').levelFor(1), Level.confirm);
    expect(Policy.fromJson({'auto_under': 10, 'blocked_categories': ['crypto']}).levelFor(1, category: 'crypto'), Level.block);
  });

  test('cart hash matches the server (canonical JSON, sorted, 2-decimal strings, ASCII escapes)', () {
    final h = cartHash(merchant: 'Corner Grocery', total: 18.98, items: [(name: 'Milk', qty: 2, price: 3.49), (name: 'Café beans', qty: 1, price: 12)]);
    expect(h, '8f1cb9899dd08567a841f910f0cec675bbafeea88ff23d2677ed758ea5a04c06');   // python json.dumps(sort_keys, separators) + sha256
  });

  test('replies are read defensively: odd shapes give calm blanks', () {
    final p = Purchase.fromJson({'id': 7, 'merchant': 'shop.example', 'amount': '12.5', 'status': 'approve'});
    expect(p.id, '7'); expect(p.amount, 12.5); expect(p.approved, isTrue); expect(p.level, isNull);
    final b = Budget.fromJson({'envelopes': [{'category': 'dining', 'limit': 100, 'spent': 120}, {'category': 'gifts', 'limit': 100, 'spent': 10}]});
    expect(b.nearest(1).single.category, 'dining');
    expect(b.envelopes.first.hint, Level.confirm);
    expect(Budget.fromJson({}).envelopes, isEmpty);
    expect(money(1234.5), '\$1,234.50');
    expect(moneyShort(500), '\$500');
    final m = MoneyModel(FakeApi())..pending = kPending.map(Purchase.fromJson).toList();
    expect(m.mine.length, 2); expect(m.forFamily.length, 2);
    expect(mcpStdioSnippet('https://g.example', 'gag_x'), contains('GUARDIAN_AGENT_TOKEN'));
    expect(mcpHttpSnippet('https://g.example', 'gag_x'), contains('https://g.example/mcp'));
  });

  test('build 17: money routes belong to Guardian Money, everything else to Security Center', () {
    for (final r in ['money', 'money.approvals', 'money.envelope:groceries', 'approvals', 'budget', 'cards', 'agents', 'buy', 'explore.levels', 'family.approvals']) {
      expect(GuardianApps.isMoneyRoute(r), isTrue, reason: r);
    }
    for (final r in ['today', 'protect.calls', 'protect.money', 'identity.number:+15551234', 'family', 'family.circle', 'settings', 'ask', 'onboarding']) {
      expect(GuardianApps.isMoneyRoute(r), isFalse, reason: r);
    }
    expect([for (final t in guardianTabs()) t.label], ['Today', 'Protect', 'Family', 'Explore']);
    expect([for (final t in moneyTabs(waiting: 2)) t.label], ['Home', 'Budget', 'Family', 'More']);
    expect(moneyTabs(waiting: 2).first.badge, 2);
    expect(kFeatureMap.any((g) => g.name == 'Money'), isFalse);
    expect([for (final f in kMoneyFeatures.features) f.route], containsAll(['money.approvals', 'money.envelopes', 'money.cards', 'money.agents', 'money.buy', 'explore.levels']));
  });

  test('build 17: the Money app update manifest signs its app name; Security Center keeps the three keys', () {
    expect(UpdateInfo.canonicalManifestFor(version: '0.3.0', build: 17, sha256: 'ab'), '{"build":17,"sha256":"ab","version":"0.3.0"}');
    expect(UpdateInfo.canonicalManifestFor(version: '0.3.0', build: 17, sha256: 'ab', app: 'money'), '{"app":"money","build":17,"sha256":"ab","version":"0.3.0"}');
    final old = UpdateInfo.fromJson({'id': 1, 'version': '0.2.0', 'build': 16, 'sha256': 'ab'});
    expect(old.app, 'security');
    expect(Updater(FakeApi()).app, 'security');
    expect(Updater(FakeApi(), app: GuardianApp.money).app, 'money');
  });

  testWidgets('approving asks for the fingerprint first; declining does not', (t) async {
    final api = FakeApi(); final m = _money(api);
    final unlock = Unlock.instance as FakeUnlock; final before = unlock.asked;
    await _shot(t, 'approve-flow', 'phone', Brightness.light, Scaffold(body: MoneyHub(money: m, open: (_) {})));
    await _tap(t, find.text('Approve'));
    await t.pump(const Duration(milliseconds: 300));
    expect(unlock.asked, before + 1);
    expect(api.log, contains('decide:r1:approve'));
    await _tap(t, find.text('Decline'));
    await t.pump(const Duration(milliseconds: 300));
    expect(unlock.asked, before + 1);
    expect(api.log.where((e) => e.endsWith(':decline')).length, 1);
    await t.pump(const Duration(seconds: 5));
  });

  // ---------------------------------------------------------------- every main screen, phone + tablet, light + dark
  for (final size in _sizes.keys) {
    for (final b in [Brightness.light, Brightness.dark]) {
      final tag = '$size ${b.name}';
      testWidgets('Today · $tag', (t) async {
        final api = FakeApi();
        await _shot(t, 'today', size, b, _inShell(0, TodayTab(api: api, circle: _circle(api), money: _money(api), calls: _calls(), messages: _messages(),
            open: (_) {}, onListen: () {}, onCheck: () {}, onAsk: () {})), pages: size == 'phone' ? 3 : 1);
        // build 17: purchases live in Guardian Money; Today only points there when something waits
        expect(find.byKey(const ValueKey('money-waiting')), findsOneWidget);
        expect(find.text('Needs your OK'), findsNothing);
        expect(find.text('Budget pulse'), findsNothing);
      });
      testWidgets('Money hub · $tag', (t) async {
        final api = FakeApi();
        await _shot(t, 'money', size, b, _inShell(0, MoneyHub(money: _money(api), open: (_) {}), money: true), pages: size == 'phone' ? 3 : 1);
      });
      testWidgets('Envelope detail · $tag', (t) async {
        final api = FakeApi();
        await _shot(t, 'envelope-groceries', size, b, EnvelopeDetailScreen(money: _money(api)..history = [...kHistory.map(Purchase.fromJson)], category: 'groceries'));
        expect(find.text('Change limit'), findsOneWidget);
      });
      testWidgets('Approvals · $tag', (t) async {
        final api = FakeApi();
        await _shot(t, 'approvals', size, b, ApprovalsScreen(money: _money(api)));
        expect(find.textContaining('Waiting ('), findsOneWidget);
      });
      testWidgets('Approvals history · $tag', (t) async {
        final api = FakeApi();
        await _shot(t, 'approvals-history', size, b, ApprovalsScreen(money: _money(api), initialTab: 1));
      });
      testWidgets('Card + Try a tap · $tag', (t) async {
        final api = FakeApi();
        await _shot(t, 'card-try-a-tap', size, b, CardsScreen(money: _money(api)), act: (t) async {
          await _tap(t, find.text('Try a tap'));
          await t.pump(const Duration(milliseconds: 600));
          await _tap(t, find.text('Electronics store'));
          await t.pump();
          await _tap(t, find.text('Tap the card'));
          for (var i = 0; i < 16; i++) { await t.pump(const Duration(milliseconds: 100)); }
          await t.pump(const Duration(milliseconds: 600));
          expect(find.text('Approve on this phone, then tap again'), findsOneWidget);
        });
        expect(api.log.any((e) => e.startsWith('tap:c1:Electronics store')), isTrue);
      });
      testWidgets('Cards · $tag', (t) async {
        final api = FakeApi();
        await _shot(t, 'cards', size, b, CardsScreen(money: _money(api)));
      });
      testWidgets('Assistants + Connect · $tag', (t) async {
        final api = FakeApi();
        await _shot(t, 'agents-connect', size, b, ConnectAssistantScreen(money: _money(api)), act: (t) async {
          await t.enterText(find.widgetWithText(TextField, 'Assistant name'), 'Kitchen helper');
          final create = find.text('Create its token');
          FocusManager.instance.primaryFocus?.unfocus();
          await t.pump(const Duration(milliseconds: 300));
          await t.drag(find.byType(Scrollable).first, const Offset(0, -3000));      // to the bottom of the form
          await t.pump(const Duration(milliseconds: 400));
          await t.tap(create);
          await t.pump(const Duration(milliseconds: 600));
          await t.drag(find.byType(Scrollable).first, const Offset(0, 3000));
          await t.pump(const Duration(milliseconds: 400));
          expect(find.text('gag_7Qm2xV9pLk4sT8wZr1Nd'), findsOneWidget);
        });
        expect(api.log, contains('agent:Kitchen helper'));
      });
      testWidgets('Assistants list · $tag', (t) async {
        final api = FakeApi();
        await _shot(t, 'agents', size, b, AgentsScreen(money: _money(api)));
      });
      testWidgets('Ask Guardian · $tag', (t) async {
        final api = FakeApi(); final opened = <String>[];
        await _shot(t, 'ask-guardian', size, b, AskGuardianScreen(api: api, open: opened.add), act: (t) async {
          await _tap(t, find.text('How much is left for groceries?'));
          await t.pump(const Duration(milliseconds: 600));
          await t.pump(const Duration(milliseconds: 600));
          expect(find.text('Open groceries'), findsOneWidget);
        });
        await _tap(t, find.text('Open groceries'));
        expect(opened, ['money.envelope:groceries']);
      });
      testWidgets('Explore map · $tag', (t) async {
        await _shot(t, 'explore', size, b, _inShell(3, ExploreTab(open: (_) {})), pages: size == 'phone' ? 2 : 1);
      });
      testWidgets('Explore tour · $tag', (t) async {
        final opened = <String>[];
        await _shot(t, 'explore-tour', size, b, _inShell(3, ExploreTab(open: opened.add)), act: (t) async {
          await _tap(t, find.text('Listen along'));
          await t.pump(const Duration(milliseconds: 600));
          await _tap(t, find.text('Next'));
          await t.pump(const Duration(milliseconds: 600));
          expect(find.text('2 of 3'), findsOneWidget);
        });
      });
      testWidgets('How approvals work · $tag', (t) async {
        final api = FakeApi();
        await _shot(t, 'how-approvals', size, b, HowApprovalsScreen(api: api, policy: Policy.defaultsFor('elder'), initialAmount: 180));
        expect(find.textContaining('L2'), findsWidgets);
      });
      testWidgets('Onboarding · $tag', (t) async {
        final api = FakeApi();
        await _shot(t, 'onboarding', size, b, OnboardingScreen(api: api), act: (t) async {
          await _tap(t, find.text('An older family member'));
          await t.pump(const Duration(milliseconds: 400));
        });
      });
      testWidgets('Protect grid · $tag', (t) async {
        final api = FakeApi();
        await _shot(t, 'protect', size, b, _inShell(1, ProtectGrid(api: api, messages: _messages(), open: (_) {},
            status: ProtectStatus()..accounts = 'amber'..armed = false..safeword = true..callsOn = true..installGuard = true..devicesAmber = 1)), pages: size == 'phone' ? 2 : 1);
      });
      testWidgets('Family · $tag', (t) async {
        final api = FakeApi();
        await _shot(t, 'family', size, b, _inShell(2, FamilyTab(api: api, circle: _circle(api), money: _money(api), open: (_) {})), pages: size == 'phone' ? 3 : 1);
      });
      // build 17: Guardian Money's own tabs
      testWidgets('Money family · $tag', (t) async {
        final api = FakeApi();
        await _shot(t, 'money-family', size, b, _inShell(2, MoneyFamilyTab(api: api, circle: _circle(api), money: _money(api), open: (_) {}), money: true),
            pages: size == 'phone' ? 2 : 1);
        expect(find.text('Waiting for you'), findsOneWidget);
      });
      testWidgets('Money more · $tag', (t) async {
        final opened = <String>[];
        await _shot(t, 'money-more', size, b, _inShell(3, MoneyMoreTab(open: opened.add), money: true), pages: size == 'phone' ? 2 : 1);
        await t.scrollUntilVisible(find.byKey(const ValueKey('open-security')), 200, scrollable: find.byType(Scrollable).first);
        await _tap(t, find.byKey(const ValueKey('open-security')));
        expect(opened, ['security']);
      });
    }
  }

  testWidgets('onboarding posts the answers, then offers the suggested envelopes', (t) async {
    final api = FakeApi();
    await _shot(t, 'onboarding-flow', 'phone', Brightness.light, OnboardingScreen(api: api), act: (t) async {
      for (final pick in ['An older family member', 'Comfortable', 'Stay safe from scams', 'A family member I trust', 'No']) {
        await _tap(t, find.text(pick)); await t.pump(const Duration(milliseconds: 100));
        await _tap(t, find.text(pick == 'No' ? 'Finish' : 'Next')); await t.pump(const Duration(milliseconds: 500));
      }
      await t.pump(const Duration(milliseconds: 500));
    });
    expect(api.log, contains('profile:elder:[stay_safe]'));
    expect(api.log, contains('policy'));                 // the node's adult defaults are replaced by the elder ones
    expect(find.textContaining('Keep 3 envelopes'), findsOneWidget);
    await _tap(t, find.textContaining('Keep 3 envelopes'));
    await t.pump(const Duration(milliseconds: 500));
    expect(api.log.where((e) => e.startsWith('budget:')).length, 3);
  });

  testWidgets('large text does not break Today or Money', (t) async {
    final api = FakeApi();
    final keep = FlutterError.onError;
    FlutterError.onError = (d) { if (Platform.environment['G2_DEBUG'] != null) debugPrint(d.toString()); keep?.call(d); };
    addTearDown(() => FlutterError.onError = keep);
    t.view.physicalSize = const Size(412, 915) * 2; t.view.devicePixelRatio = 2;
    addTearDown(t.view.reset);
    for (final page in [
      TodayTab(api: api, circle: _circle(api), money: _money(api), calls: _calls(), messages: _messages(), open: (_) {}, onListen: () {}, onCheck: () {}, onAsk: () {}),
      MoneyHub(money: _money(api), open: (_) {}),
    ]) {
      await t.pumpWidget(MaterialApp(theme: appTheme(Brightness.light), home: MediaQuery(data: const MediaQueryData(size: Size(412, 915), textScaler: TextScaler.linear(1.6)),
          child: Scaffold(body: page))));
      await t.pump(const Duration(seconds: 1));
      _noErrors(t, 'large text');
    }
  });
}
