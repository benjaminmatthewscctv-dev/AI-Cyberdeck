// Build 17: purchases, approvals, the budget, cards and assistants moved to their own app, Guardian Money. Security
// Center keeps one small way there: a card when something is waiting, and "Get Guardian Money" (installed from
// Guardian at home) until it is on the phone. Nothing waiting is ever stranded: until the Money app is installed,
// the waiting purchases can still be approved here.
import 'package:flutter/material.dart';
import '../api.dart';
import '../apps.dart';
import '../update_dialog.dart';
import '../updater.dart';
import 'decision.dart';
import 'levels.dart';
import 'money_model.dart';
import 'ui.dart';

/// Opens Guardian Money at [route] when it is installed; otherwise the screen that installs it.
/// [canDecide] false (a caregiver): waiting purchases are shown there, read only.
Future<void> openMoneyApp(BuildContext context, Api api, MoneyModel money, [String route = '', bool canDecide = true]) async {
  if (await GuardianApps.open(GuardianApp.money, route)) return;
  if (!context.mounted) return;
  await Navigator.of(context).push(MaterialPageRoute(builder: (_) => GetMoneyAppScreen(api: api, money: money, route: route, canDecide: canDecide)));
}

/// "N purchases waiting · Open Guardian Money": shown on Security Center's Today and Family only when something waits.
class MoneyWaitingCard extends StatelessWidget {
  final int mine, family; final VoidCallback onOpen;
  const MoneyWaitingCard({super.key, required this.mine, required this.family, required this.onOpen});

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final parts = [
      if (mine > 0) '$mine purchase${mine == 1 ? '' : 's'} waiting for your OK',
      if (family > 0) '$family family purchase${family == 1 ? '' : 's'} waiting for you',
    ];
    return Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(key: const ValueKey('money-waiting'), onTap: onOpen,
        color: Level.confirm.wash(context), child: Row(children: [
      IconTile(Icons.account_balance_wallet_outlined, color: Level.confirm.ink(context)),
      const SizedBox(width: Gap.m),
      Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(parts.join(' · '), style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
        Text('Open Guardian Money to decide', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
      ])),
      const Icon(Icons.open_in_new),
    ])));
  }
}

/// A row for Explore / Settings: what moved, and a way there.
class MoneyAppRow extends StatelessWidget {
  final VoidCallback onOpen;
  const MoneyAppRow({super.key, required this.onOpen});
  @override
  Widget build(BuildContext context) => G2Row(key: const ValueKey('money-app-row'),
      leading: IconTile(Icons.account_balance_wallet_outlined, color: Level.notify.ink(context), size: 40), title: 'Guardian Money',
      subtitle: 'Purchases, approvals, budget, cards and assistants have their own app', trailing: const Icon(Icons.open_in_new), onTap: onOpen);
}

class GetMoneyAppScreen extends StatefulWidget {
  final Api api; final MoneyModel money;
  /// Where the person was going; Guardian Money opens there once it is installed.
  final String route;
  final bool canDecide;
  const GetMoneyAppScreen({super.key, required this.api, required this.money, this.route = '', this.canDecide = true});
  @override
  State<GetMoneyAppScreen> createState() => _GetMoneyAppScreenState();
}

class _GetMoneyAppScreenState extends State<GetMoneyAppScreen> with WidgetsBindingObserver {
  late final Updater updater = Updater(widget.api, app: GuardianApp.money);
  UpdateInfo? release; bool checking = true;

  @override
  void initState() {
    super.initState();
    widget.money.addListener(_c);
    WidgetsBinding.instance.addObserver(this);
    updater.latest().then((r) { if (mounted) setState(() { release = r; checking = false; }); });
  }
  @override
  void dispose() { widget.money.removeListener(_c); WidgetsBinding.instance.removeObserver(this); super.dispose(); }
  void _c() { if (mounted) setState(() {}); }

  Future<void> _install() async {
    final r = release;
    if (r == null) return;
    await showDialog(context: context, builder: (_) => UpdateDialog(updater: updater, info: r, installing: true));
    await _continueIfInstalled();
  }

  /// Installed (Android's installer runs outside this app, so this is also checked when the screen comes back):
  /// open Guardian Money where the person was going. Opening it is what links it and starts its notifications.
  Future<void> _continueIfInstalled() async {
    if (_left || !await GuardianApps.installed(GuardianApp.money) || !mounted) return;
    _left = true;
    final nav = Navigator.of(context);
    final mine = ModalRoute.of(context);
    if (mine != null) nav.popUntil((r) => r == mine || r.isFirst);        // the install dialog, if it is still up
    await GuardianApps.open(GuardianApp.money, widget.route);
    if (mounted && mine != null && mine.isCurrent && nav.canPop()) nav.pop();
  }
  bool _left = false;

  @override
  void didChangeAppLifecycleState(AppLifecycleState s) { if (s == AppLifecycleState.resumed) _continueIfInstalled(); }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final waiting = widget.money.pending;
    return Scaffold(appBar: AppBar(title: const Text('Guardian Money')), body: PageBody(onRefresh: widget.money.refresh, maxWidth: 720, children: [
      G2Card(color: cs.primaryContainer, border: Colors.transparent, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Container(padding: const EdgeInsets.all(12), decoration: BoxDecoration(color: const Color(0xFF0F6B57), borderRadius: BorderRadius.circular(16)),
              child: const Icon(Icons.account_balance_wallet, color: Colors.white)),
          const SizedBox(width: Gap.m),
          Expanded(child: Text('Money has its own app now', style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800, color: cs.onPrimaryContainer))),
        ]),
        const SizedBox(height: Gap.m),
        Text('Purchase approvals, budget envelopes, cards and assistants live in Guardian Money. Security Center keeps calls, '
            'messages, links, devices and family safety. Guardian Money uses this phone\'s link, so there is nothing to set up again.',
            style: t.bodyLarge?.copyWith(color: cs.onPrimaryContainer)),
        const SizedBox(height: Gap.l),
        if (!widget.api.linked) Text('Link this phone to Guardian at home first (Explore, Settings). Guardian Money is installed from there.',
            style: t.bodyMedium?.copyWith(color: cs.onPrimaryContainer))
        else if (checking) const LinearProgressIndicator()
        else if (release == null) Text('Guardian at home does not have Guardian Money yet. Ask the household admin to publish it.',
            style: t.bodyMedium?.copyWith(color: cs.onPrimaryContainer))
        else FilledButton.icon(key: const ValueKey('install-money'), onPressed: _install, icon: const Icon(Icons.download),
            label: Text('Install Guardian Money ${release!.version}')),
      ])),
      if (waiting.isNotEmpty) ...[
        const G2Section('Waiting now'),
        Padding(padding: const EdgeInsets.only(bottom: Gap.s), child: Text(widget.canDecide ? 'Until Guardian Money is installed you can still decide these here.'
            : 'A verifier decides family purchases. As a caregiver you can see them, not approve them.',
            style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
        for (final p in waiting) Padding(padding: const EdgeInsets.only(bottom: Gap.m),
            child: widget.canDecide || p.level != Level.family ? ApprovalCard(p: p, model: widget.money) : G2Card(child: PurchaseRow(p: p, model: null))),
      ],
    ]));
  }
}
