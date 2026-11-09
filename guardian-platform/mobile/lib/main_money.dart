// Guardian Money (the "money" flavor, build 17): purchases checked before they happen, approvals with the fingerprint,
// budget envelopes, practice cards, assistants and the family's sign-off. Security Center (lib/main.dart) keeps calls,
// messages, links, devices and family safety. Both share the code below lib/, the node and (borrowed from Security
// Center through AppLinks.kt) this phone's link, so the person is the same family member in both.
import 'dart:async';
import 'package:flutter/material.dart';
import 'package:permission_handler/permission_handler.dart';
import 'api.dart';
import 'apps.dart';
import 'circle.dart';
import 'g2/agents.dart';
import 'g2/ask.dart';
import 'g2/cards.dart';
import 'g2/decision.dart';
import 'g2/how_approvals.dart';
import 'g2/money_app_screens.dart';
import 'g2/money_hub.dart';
import 'g2/money_model.dart';
import 'g2/onboarding.dart';
import 'g2/shell.dart';
import 'g2/ui.dart' show say;
import 'g2/unlock.dart';
import 'theme.dart';
import 'update_dialog.dart';
import 'updater.dart';

void main() {
  GuardianApps.current = GuardianApp.money;
  runApp(const GuardianMoneyApp());
}

class GuardianMoneyApp extends StatelessWidget {
  const GuardianMoneyApp({super.key});
  @override
  Widget build(BuildContext context) => MaterialApp(
    title: 'Guardian Money',
    debugShowCheckedModeBanner: false,
    theme: appTheme(Brightness.light, money: true),
    darkTheme: appTheme(Brightness.dark, money: true),
    builder: largerText,
    home: const MoneyHome());
}

class MoneyHome extends StatefulWidget {
  final Api? api;
  const MoneyHome({super.key, this.api});
  @override
  State<MoneyHome> createState() => _MoneyHomeState();
}

class _MoneyHomeState extends State<MoneyHome> with WidgetsBindingObserver {
  static const _home = 0, _budget = 1, _family = 2, _more = 3;
  late final Api api = widget.api ?? Api();
  late final MoneyModel money = MoneyModel(api);
  late final CircleModel circle = CircleModel(api);
  late final Updater updater = Updater(api);
  bool ready = false, _foreground = true, _triedBorrow = false;
  int _tab = 0;
  UpdateInfo? update;
  Timer? _poll, _updateTimer;
  String? _pendingRoute;

  @override
  void initState() {
    super.initState();
    MoneyModel.postNotifications = true;
    WidgetsBinding.instance.addObserver(this);
    api.load().then((_) async {
      // first launch on a phone with Security Center: borrow its link quietly, so there is nothing to set up
      if (!api.linked && !_triedBorrow) { _triedBorrow = true; await linkFromSecurityCenter(api); }
      if (!mounted) return;
      setState(() => ready = true);
      _afterLink();
      PurchaseAlerts.bind(_approveFromNotification).then((id) { if (id != null) _approveFromNotification(id); });
      final r = await GuardianApps.bind(_open);
      if (r != null && r.isNotEmpty) WidgetsBinding.instance.addPostFrameCallback((_) => _open(r));
      if (await Permission.notification.isDenied) await Permission.notification.request();
    });
    _poll = Timer.periodic(const Duration(seconds: 30), (_) { if (_foreground) { money.refresh(); circle.refresh(); } });
    _updateTimer = Timer.periodic(const Duration(hours: 6), (_) => _checkUpdate());
  }

  @override
  void dispose() { _poll?.cancel(); _updateTimer?.cancel(); WidgetsBinding.instance.removeObserver(this); super.dispose(); }

  @override
  void didChangeAppLifecycleState(AppLifecycleState s) {
    _foreground = s == AppLifecycleState.resumed;
    if (_foreground && api.linked) { money.refresh(); circle.refresh(); }
  }

  /// Linked (now or at launch): load everything, start the 15-minute purchase check, offer the first questions once.
  void _afterLink() {
    if (!api.linked) return;
    money.clear(); circle.clear();
    money.refresh(); circle.refresh();
    PurchaseAlerts.startWatch();
    _checkUpdate();
    _maybeOnboard();
    final r = _pendingRoute; _pendingRoute = null;
    if (r != null) WidgetsBinding.instance.addPostFrameCallback((_) => _open(r));
  }

  Future<void> _maybeOnboard() async {
    if (!await OnboardingScreen.due(api) || !mounted) return;
    WidgetsBinding.instance.addPostFrameCallback((_) async {
      if (!mounted) return;
      final done = await Navigator.of(context).push<bool>(MaterialPageRoute(builder: (_) => OnboardingScreen(api: api), fullscreenDialog: true));
      if (done == true) money.refresh();
    });
  }

  Future<void> _checkUpdate() async {
    final u = await updater.check();
    if (!mounted) return;
    setState(() => update = u);
    if (u != null && u.mandatory) _showUpdate(u, force: true);
  }

  void _showUpdate(UpdateInfo u, {bool force = false}) =>
      showDialog(context: context, barrierDismissible: !force, builder: (_) => UpdateDialog(updater: updater, info: u, force: force));

  /// "Approve" on an L2/L3 notification opened the app: show that request; approving asks for the fingerprint first.
  Future<void> _approveFromNotification(String id) async {
    if (!mounted || !ready) return;
    await money.refresh();
    if (!mounted) return;
    final p = money.byId(id);
    if (p == null || !p.pending) { say(context, 'That purchase is no longer waiting.'); PurchaseAlerts.cancel(id); return; }
    showPurchaseSheet(context, p, model: money);
  }

  /// The router: tabs and screens by route id. Routes from Security Center ("money.approvals"…) arrive here too; a
  /// route that is not about money (Ask Guardian may suggest "protect.calls") opens Security Center at that screen.
  Future<void> _open(String route) async {
    if (!mounted) return;
    if (!api.linked) { _pendingRoute = route; return; }
    final nav = Navigator.of(context);
    final i = route.indexOf(':');
    final id = (i < 0 ? route : route.substring(0, i)).trim().toLowerCase();
    final arg = i < 0 ? '' : route.substring(i + 1);
    void tab(int n) { nav.popUntil((r) => r.isFirst); setState(() => _tab = n); money.refresh(); if (n == _family) circle.refresh(); }
    Future<T?> go<T>(Widget w) => nav.push<T>(MaterialPageRoute(builder: (_) => w));
    switch (id) {
      case 'money' || 'home' || 'today' || 'money.home': tab(_home);
      case 'money.envelopes' || 'money.budget' || 'budget' || 'envelopes': tab(_budget);
      case 'money.family' || 'family' || 'family.approvals' || 'budget.family': tab(_family);
      case 'more' || 'explore': tab(_more);
      case 'money.approvals' || 'approvals' || 'money.pending': go(ApprovalsScreen(money: money));
      case 'money.history' || 'purchases': go(ApprovalsScreen(money: money, initialTab: 1));
      case 'money.envelope' || 'envelope': go(EnvelopeDetailScreen(money: money, category: arg.isEmpty ? 'other' : arg));
      case 'money.cards' || 'cards' || 'money.tap' || 'try_a_tap': go(CardsScreen(money: money));
      case 'money.agents' || 'agents' || 'assistants': go(AgentsScreen(money: money));
      case 'money.connect' || 'agents.connect': go(ConnectAssistantScreen(money: money));
      case 'money.buy' || 'buy' || 'about_to_buy': showAboutToBuy(context, money);
      case 'explore.levels' || 'levels' || 'money.policy' || 'policy' || 'approvals.how': go(HowApprovalsScreen(api: api, policy: money.policy));
      case 'ask' || 'advisor': go(AskGuardianScreen(api: api, open: _open));
      case 'settings' || 'link' || 'money.settings': go(_settings());
      case 'onboarding':
        final done = await go<bool>(OnboardingScreen(api: api));
        if (done == true) money.refresh();
      case 'security': await GuardianApps.open(GuardianApp.security);
      default:
        if (!GuardianApps.isMoneyRoute(route) && await GuardianApps.open(GuardianApp.security, route)) return;
        tab(_home);
    }
  }

  Widget _settings() => MoneySettingsScreen(api: api, updater: updater, onCheckUpdate: () async {
    await _checkUpdate();
    if (mounted) say(context, update == null ? 'Guardian Money is up to date.' : 'Update available: ${update!.label}');
  }, onLinked: () { if (mounted) setState(() {}); _afterLink(); });

  @override
  Widget build(BuildContext context) {
    if (!ready) return const Scaffold(body: Center(child: CircularProgressIndicator()));
    if (!api.linked) return MoneyLinkScreen(api: api, onLinked: () { setState(() {}); _afterLink(); });
    return ListenableBuilder(listenable: Listenable.merge([money, circle]), builder: (context, _) {
      final pages = <Widget>[
        Column(children: [
          if (update != null) MaterialBanner(content: Text('Update available: ${update!.label}'), leading: const Icon(Icons.system_update),
              actions: [TextButton(onPressed: () => _showUpdate(update!), child: const Text('Install'))]),
          Expanded(child: MoneyHub(money: money, open: _open, caregiver: circle.isCaregiver)),
        ]),
        EnvelopesScreen(money: money, open: _open),
        MoneyFamilyTab(api: api, circle: circle, money: money, open: _open),
        MoneyMoreTab(open: _open),
      ];
      return GuardianShell(index: _tab, pages: pages, mark: Icons.account_balance_wallet_rounded,
          tabs: moneyTabs(waiting: money.mine.length, family: money.forFamily.length),
          onSelect: (i) {
            setState(() => _tab = i);
            money.refresh();
            if (i == _family) circle.refresh();
          });
    });
  }
}
