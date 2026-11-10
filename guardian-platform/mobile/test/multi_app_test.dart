// Part 10: the household's apps. Which apps a household runs comes from the node (/api/app/catalog); each app hides
// its pointers to one that is switched off, and Security Center fetches nothing about purchases without the Money app.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/api.dart';
import 'package:security_center/apps.dart';
import 'package:security_center/g2/explore.dart';
import 'package:security_center/g2/money_app_screens.dart';
import 'package:security_center/g2/money_model.dart';
import 'package:security_center/theme.dart';

class CatalogApi extends Api {
  CatalogApi(this.reply, {this.fail}) { servers = ['https://guardian.home.example']; token = 'gd_test'; }
  final Map<String, dynamic> reply; final ApiError? fail;
  int purchaseCalls = 0;
  @override Future<Map<String, dynamic>> appCatalog() async { if (fail != null) throw fail!; return reply; }
  @override Future<Map<String, dynamic>> purchasesPending() async { purchaseCalls++; return {'pending': []}; }
}

Map<String, dynamic> _catalog({bool security = true, bool money = true}) => {'apps': [
  {'app': 'security', 'name': 'Security Center', 'package': 'com.guardian.securitycenter', 'enabled': security, 'latest': null},
  {'app': 'money', 'name': 'Guardian Money', 'package': 'com.guardian.money', 'enabled': money, 'latest': {'version': '0.3.0', 'build': 18}},
]};

Widget _wrap(Widget w) => MaterialApp(theme: appTheme(Brightness.light), home: Scaffold(body: w));

void main() {
  setUp(() {
    SharedPreferences.setMockInitialValues({});
    GuardianApps.enabled = {GuardianApp.security, GuardianApp.money};
    MoneyModel.enabled = true;
  });
  tearDown(() { GuardianApps.enabled = {GuardianApp.security, GuardianApp.money}; MoneyModel.enabled = true; });

  test('the node says which apps the household runs, and the answer is kept for the next start', () async {
    await GuardianApps.refreshCatalog(CatalogApi(_catalog(money: false)));
    expect(GuardianApps.has(GuardianApp.security), isTrue);
    expect(GuardianApps.has(GuardianApp.money), isFalse);
    // next start, node not answering: what was known stays
    GuardianApps.enabled = {GuardianApp.security, GuardianApp.money};
    await GuardianApps.refreshCatalog(CatalogApi(const {}, fail: ApiError('Security Center did not answer.')));
    expect(GuardianApps.has(GuardianApp.money), isFalse);
    // the admin switches it back on
    await GuardianApps.refreshCatalog(CatalogApi(_catalog()));
    expect(GuardianApps.has(GuardianApp.money), isTrue);
  });

  test('a node from before the catalog, or an empty answer, never hides an app', () async {
    await GuardianApps.refreshCatalog(CatalogApi(_catalog(money: false)));
    expect(GuardianApps.has(GuardianApp.money), isFalse);
    await GuardianApps.refreshCatalog(CatalogApi(const {}, fail: ApiError('Not Found', status: 404)));
    expect(GuardianApps.enabled, {GuardianApp.security, GuardianApp.money});
    await GuardianApps.refreshCatalog(CatalogApi(const {'apps': []}));
    expect(GuardianApps.enabled, {GuardianApp.security, GuardianApp.money});
    await GuardianApps.refreshCatalog(CatalogApi(_catalog(security: false, money: false)));      // "no apps at all" is never believed
    expect(GuardianApps.enabled, {GuardianApp.security, GuardianApp.money});
  });

  test('Security Center asks nothing about purchases when the household does not run the Money app', () async {
    final api = CatalogApi(_catalog(money: false));
    final m = MoneyModel(api);
    MoneyModel.enabled = false;
    await m.refresh();
    expect(api.purchaseCalls, 0);
    MoneyModel.enabled = true;
    await m.refresh();
    expect(api.purchaseCalls, 1);
  });

  test('one rule decides which app owns a route, so nothing bounces between the two', () {
    // Security Center forwards exactly isMoneyRoute; Guardian Money forwards exactly the rest
    for (final r in ['money', 'money.approvals', 'budget', 'budgets', 'budget.groceries', 'my_budget', 'envelope:groceries', 'explore.levels']) {
      expect(GuardianApps.isMoneyRoute(r), isTrue, reason: r);
    }
    for (final r in ['protect.money', 'bank_alerts', 'protect.budget_scam', 'family.circle', 'explore.ask', 'identity', 'whatever']) {
      expect(GuardianApps.isMoneyRoute(r), isFalse, reason: r);
    }
  });

  testWidgets('each app leaves out its pointer to an app that is switched off', (t) async {
    t.view.physicalSize = const Size(1200, 5000); t.view.devicePixelRatio = 1;
    addTearDown(t.view.reset);
    await t.pumpWidget(_wrap(ExploreTab(open: (_) {})));
    expect(find.byKey(const ValueKey('explore-money')), findsOneWidget);
    await t.pumpWidget(_wrap(ExploreTab(open: (_) {}, showMoney: false)));
    expect(find.byKey(const ValueKey('explore-money')), findsNothing);
    await t.pumpWidget(_wrap(MoneyMoreTab(open: (_) {})));
    expect(find.byKey(const ValueKey('open-security')), findsOneWidget);
    await t.pumpWidget(_wrap(MoneyMoreTab(open: (_) {}, showSecurity: false)));
    expect(find.byKey(const ValueKey('open-security')), findsNothing);
    expect(find.byKey(const ValueKey('money-settings')), findsOneWidget);
  });

  testWidgets('the Money app says so plainly when the household has not switched it on', (t) async {
    var retried = 0;
    await t.pumpWidget(MaterialApp(theme: appTheme(Brightness.light, money: true), home: MoneyNotEnabledScreen(onRetry: () async { retried++; })));
    expect(find.text('Not switched on for this household'), findsOneWidget);
    await t.tap(find.text('Check again'));
    expect(retried, 1);
  });

  test('a link made with an invite code is not replaced by Security Center’s', () async {
    SharedPreferences.setMockInitialValues({kLinkSourcePref: 'code'});
    final api = CatalogApi(_catalog());
    expect(await resyncLinkFromSecurity(api), isFalse);
    expect(api.token, 'gd_test');
  });
}
