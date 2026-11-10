// Guardian Money's own screens (build 17): linking (borrowing Security Center's link, or an invite code), the Family
// tab (purchases waiting for this phone as a verifier, the kids' allowances), the More tab and Settings. Home is
// MoneyHub and Budget is EnvelopesScreen, shared with the code Security Center used before the split.
import 'package:flutter/material.dart';
import 'package:permission_handler/permission_handler.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../api.dart';
import '../apps.dart';
import '../circle.dart';
import '../pairing.dart';
import '../theme.dart' show Pill;
import '../updater.dart';
import 'decision.dart';
import 'explore.dart';
import 'family.dart';
import 'levels.dart';
import 'money_model.dart';
import 'ui.dart';

/// How this app got its link: 'security' (borrowed from Security Center: kept in step with it) or 'code' (its own
/// invite code: left alone, even with Security Center on the phone).
const kLinkSourcePref = 'link_source';
Future<String> linkSource() async {
  try { return (await SharedPreferences.getInstance()).getString(kLinkSourcePref) ?? ''; } catch (_) { return ''; }
}
Future<void> setLinkSource(String v) async {
  try { await (await SharedPreferences.getInstance()).setString(kLinkSourcePref, v); } catch (_) {}
}

/// Borrow this phone's link from Security Center and save it. Null on success, else the words to show.
/// Security Center may hold addresses this build can't use (plain http from a testing build); only the usable ones
/// are kept, with the built-in home address as the way home (Api.migrateServers).
Future<String?> linkFromSecurityCenter(Api api) async {
  final r = await GuardianApps.linkFromSecurity();
  if (r.error != null || r.servers.isEmpty || r.token.isEmpty) return GuardianApps.linkErrorWords(r.error);
  final usable = Api.migrateServers(r.servers);
  if (usable.isEmpty) return 'Security Center is linked to an address this app cannot use. Link with an invite code instead.';
  try {
    await api.save(usable.first, r.token, backupAddr: usable.length > 1 ? usable[1] : '');
    await setLinkSource('security');
    return null;
  } catch (e) {
    return plainError(e);
  }
}

/// Keep a borrowed link in step with Security Center (it was linked again, or to another home). True when the link
/// changed. Never touches a link this app made with its own invite code.
Future<bool> resyncLinkFromSecurity(Api api) async {
  if (await linkSource() != 'security') return false;
  final before = '${api.token}|${api.servers.join(',')}';
  if (await linkFromSecurityCenter(api) != null) return false;
  return before != '${api.token}|${api.servers.join(',')}';
}

/// This household does not run the Money app (the node's "Apps for this household").
class MoneyNotEnabledScreen extends StatelessWidget {
  final Future<void> Function() onRetry;
  const MoneyNotEnabledScreen({super.key, required this.onRetry});
  @override
  Widget build(BuildContext context) => Scaffold(body: SafeArea(child: PageBody(maxWidth: 560, onRefresh: onRetry, children: [
    const SizedBox(height: Gap.xl),
    G2Card(child: EmptyState(icon: Icons.account_balance_wallet_outlined, title: 'Not switched on for this household',
        body: 'Guardian Money is linked, but this household does not use it yet. The household admin can turn it on at home: '
            'Quick setup, Apps for this household.', action: 'Check again', onAction: onRetry)),
  ])));
}

/// Shown instead of the tabs until this app is linked.
class MoneyLinkScreen extends StatefulWidget {
  final Api api; final VoidCallback onLinked;
  const MoneyLinkScreen({super.key, required this.api, required this.onLinked});
  @override
  State<MoneyLinkScreen> createState() => _MoneyLinkScreenState();
}

class _MoneyLinkScreenState extends State<MoneyLinkScreen> {
  bool? security; bool busy = false; String? note;

  @override
  void initState() {
    super.initState();
    GuardianApps.installed(GuardianApp.security).then((v) { if (mounted) setState(() => security = v); });
  }

  Future<void> _borrow() async {
    setState(() { busy = true; note = null; });
    final err = await linkFromSecurityCenter(widget.api);
    if (!mounted) return;
    setState(() { busy = false; note = err; });
    if (err == null) widget.onLinked();
  }

  Future<void> _code() async {
    final ok = await showPairingDialog(context, api: widget.api);
    if (!ok) return;
    await setLinkSource('code');
    if (mounted) widget.onLinked();
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Scaffold(body: SafeArea(child: PageBody(maxWidth: 560, children: [
      const SizedBox(height: Gap.xl),
      Center(child: Container(padding: const EdgeInsets.all(18), decoration: BoxDecoration(color: cs.primary, borderRadius: BorderRadius.circular(24)),
          child: Icon(Icons.account_balance_wallet, color: cs.onPrimary, size: 40))),
      const SizedBox(height: Gap.l),
      Text('Guardian Money', textAlign: TextAlign.center, style: t.headlineMedium?.copyWith(fontWeight: FontWeight.w800)),
      const SizedBox(height: Gap.s),
      Text('Every purchase checked before it happens, a budget that keeps spending in its lane, and a second pair of eyes for the big ones.',
          textAlign: TextAlign.center, style: t.bodyLarge?.copyWith(color: cs.onSurfaceVariant)),
      const SizedBox(height: Gap.xl),
      if (security == true) ...[
        FilledButton.icon(key: const ValueKey('link-from-security'), onPressed: busy ? null : _borrow,
            icon: busy ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2)) : const Icon(Icons.link),
            label: const Text("Use this phone's Security Center link")),
        Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text('Same family member, same approvals. Nothing to type.',
            textAlign: TextAlign.center, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
        const SizedBox(height: Gap.l),
        OutlinedButton.icon(onPressed: busy ? null : _code, icon: const Icon(Icons.qr_code_scanner), label: const Text('Link with an invite code instead')),
      ] else if (security == false) ...[
        FilledButton.icon(key: const ValueKey('link-with-code'), onPressed: _code, icon: const Icon(Icons.qr_code_scanner), label: const Text('Link with an invite code')),
        Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text('Ask the household admin for a code, or scan the one on Guardian at home.',
            textAlign: TextAlign.center, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
      ] else const Center(child: CircularProgressIndicator()),
      if (note != null) Padding(padding: const EdgeInsets.only(top: Gap.l), child: G2Card(color: Level.confirm.wash(context), child: Text(note!, style: t.bodyMedium))),
    ])));
  }
}

/// Guardian Money's Family tab: family purchases waiting for this phone, and each child's or teen's allowance.
class MoneyFamilyTab extends StatelessWidget {
  final Api api; final CircleModel circle; final MoneyModel money; final void Function(String route) open;
  const MoneyFamilyTab({super.key, required this.api, required this.circle, required this.money, required this.open});

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final waiting = money.forFamily;
    final kids = [for (final p in circle.profiles.where((p) => p['type'] == 'child' || p['type'] == 'teen')) p];
    final left = <Widget>[
      G2Section('Waiting for you', trailing: waiting.isEmpty ? null : const LevelBadge(Level.family, compact: true)),
      if (waiting.isEmpty) G2Card(child: Row(children: [
        IconTile(Icons.task_alt, color: Level.auto.ink(context)), const SizedBox(width: Gap.m),
        Expanded(child: Text(circle.verifiers == 0 && !circle.isVerifier
            ? 'Nobody verifies for this family yet. Add a trusted person under "People who sign off".'
            : 'No family purchase is waiting. When one needs a second pair of eyes, it shows here and on your lock screen.', style: t.bodyLarge)),
      ]))
      else ...[
        Padding(padding: const EdgeInsets.only(bottom: Gap.s), child: Text(circle.canDecide ? 'A family member wants to make these purchases. You are their second pair of eyes.'
            : 'A verifier decides these. As a caregiver you can see them, not approve them.', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
        for (final p in waiting) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: circle.canDecide ? ApprovalCard(p: p, model: money)
            : G2Card(child: PurchaseRow(p: p, model: null))),
      ],
      Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(key: const ValueKey('money-circle'), onTap: () => open('family.circle'), child: Row(children: [
        IconTile(Icons.diversity_3_outlined, color: Level.family.ink(context)), const SizedBox(width: Gap.m),
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('People who sign off', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
          Text(circle.verifiers == 0 ? 'Invite someone you trust to approve the big purchases'
              : '${circle.verifiers} trusted ${circle.verifiers == 1 ? 'person verifies' : 'people verify'} for this household', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
        ])),
        const Icon(Icons.chevron_right),
      ]))),
      G2Card(onTap: () => open('explore.levels'), child: Row(children: [
        Row(mainAxisSize: MainAxisSize.min, children: [for (final l in Level.values) Container(width: 8, height: 34, margin: const EdgeInsets.only(right: 3),
            decoration: BoxDecoration(color: l.accent, borderRadius: BorderRadius.circular(4)))]),
        const SizedBox(width: Gap.m),
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Who signs off on what', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
          Text('Slide an amount and watch the level change', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
        ])),
        const Icon(Icons.chevron_right),
      ])),
    ];
    final right = <Widget>[
      const G2Section('Allowances'),
      if (kids.isEmpty) G2Card(child: Row(children: [
        IconTile(Icons.child_care_outlined, color: cs.secondary), const SizedBox(width: Gap.m),
        Expanded(child: Text("No child or teen phones yet. Set a person's type to child or teen in the circle; their allowance shows here.", style: t.bodyMedium)),
      ]))
      else TileGrid(min: 160, children: [for (final k in kids) KidMoneyTile(api: api, profile: k)]),
    ];
    return SafeArea(child: PageBody(onRefresh: () async { await Future.wait([circle.refresh(), money.refresh()]); }, children: [
      PageHeader('Family', subtitle: 'Family purchases and allowances',
          trailing: api.linked ? Pill(circle.roleLabel, color: circle.isCaregiver ? cs.secondary : circle.isVerifier ? cs.tertiary : cs.primary) : null),
      const SizedBox(height: Gap.s),
      TwoPane(left: left, right: right),
    ]));
  }
}

/// Guardian Money's More tab: every money feature with its tour, the history, Ask Guardian, Settings and the way back
/// to Security Center.
class MoneyMoreTab extends StatelessWidget {
  final void Function(String route) open;
  /// Part 10: false when the household does not run Security Center; the row that opens it is left out.
  final bool showSecurity;
  const MoneyMoreTab({super.key, required this.open, this.showSecurity = true});

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    const g = kMoneyFeatures;
    return SafeArea(child: PageBody(children: [
      const PageHeader('More', subtitle: 'Everything Guardian Money can do'),
      const SizedBox(height: Gap.m),
      TileGrid(min: 200, children: [for (final f in g.features) FeatureCard(f: f, color: g.color(context), onTap: () => showTour(context, f, g.color(context), open))]),
      const G2Section('Your Guardian Money'),
      G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.m, vertical: Gap.s), child: Column(children: [
        G2Row(leading: IconTile(Icons.receipt_long_outlined, color: cs.primary, size: 40), title: 'Purchase history',
            subtitle: 'Every purchase Guardian checked, with its level and why', trailing: const Icon(Icons.chevron_right), onTap: () => open('money.history')),
        G2Row(leading: IconTile(Icons.chat_bubble_outline, color: cs.primary, size: 40), title: 'Ask Guardian',
            subtitle: '"How much is left for groceries?" "Why was that blocked?"', trailing: const Icon(Icons.chevron_right), onTap: () => open('ask')),
        G2Row(leading: IconTile(Icons.replay, color: cs.onSurfaceVariant, size: 40), title: 'Answer the first questions again',
            subtitle: 'Who this phone is for, your goals, who signs off', trailing: const Icon(Icons.chevron_right), onTap: () => open('onboarding')),
        G2Row(key: const ValueKey('money-settings'), leading: IconTile(Icons.tune, color: cs.primary, size: 40), title: 'Settings',
            subtitle: 'The link to Guardian at home, notifications, updates', trailing: const Icon(Icons.chevron_right), onTap: () => open('settings')),
        if (showSecurity) G2Row(key: const ValueKey('open-security'), leading: IconTile(Icons.shield_outlined, color: cs.tertiary, size: 40), title: 'Security Center',
            subtitle: 'Calls, messages, links, devices and family safety', trailing: const Icon(Icons.open_in_new), onTap: () => open('security')),
      ])),
    ]));
  }
}

class MoneySettingsScreen extends StatefulWidget {
  final Api api; final Updater updater; final VoidCallback onLinked; final Future<void> Function() onCheckUpdate;
  const MoneySettingsScreen({super.key, required this.api, required this.updater, required this.onLinked, required this.onCheckUpdate});
  @override
  State<MoneySettingsScreen> createState() => _MoneySettingsScreenState();
}

class _MoneySettingsScreenState extends State<MoneySettingsScreen> {
  String version = ''; bool? notifications; bool busy = false; String? note;

  @override
  void initState() {
    super.initState();
    Updater.installedLabel().then((v) { if (mounted) setState(() => version = v); });
    Permission.notification.isGranted.then((v) { if (mounted) setState(() => notifications = v); });
  }

  Future<void> _refreshLink() async {
    setState(() { busy = true; note = null; });
    final err = await linkFromSecurityCenter(widget.api);
    if (!mounted) return;
    setState(() { busy = false; note = err ?? 'Linked with Security Center\'s link.'; });
    if (err == null) widget.onLinked();
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final host = Uri.tryParse(widget.api.primary)?.host ?? '';
    return Scaffold(appBar: AppBar(title: const Text('Settings')), body: PageBody(maxWidth: 720, children: [
      const G2Section('Guardian at home'),
      G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          IconTile(widget.api.linked ? Icons.link : Icons.link_off, color: widget.api.linked ? Level.auto.ink(context) : Level.confirm.ink(context)),
          const SizedBox(width: Gap.m),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(widget.api.linked ? 'Linked' : 'Not linked', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
            if (host.isNotEmpty) Text(host, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          ])),
        ]),
        const SizedBox(height: Gap.m),
        Wrap(spacing: Gap.s, runSpacing: Gap.s, children: [
          FilledButton.tonalIcon(onPressed: busy ? null : _refreshLink, icon: const Icon(Icons.sync), label: const Text("Use Security Center's link")),
          OutlinedButton.icon(onPressed: busy ? null : () async {
            final ok = await showPairingDialog(context, api: widget.api);
            if (!ok) return;
            await setLinkSource('code');
            widget.onLinked();
            if (mounted) setState(() => note = 'Linked with its own invite code. It no longer follows Security Center\'s link.');
          }, icon: const Icon(Icons.qr_code_scanner), label: const Text('Invite code')),
        ]),
        if (note != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(note!, style: t.bodyMedium)),
      ])),
      const G2Section('Notifications'),
      G2Card(child: Row(children: [
        IconTile(Icons.notifications_active_outlined, color: cs.primary), const SizedBox(width: Gap.m),
        Expanded(child: Text(notifications == true ? 'On: a purchase that needs you shows on the lock screen with Approve and Decline.'
            : 'Off: purchases that need you only show when this app is open.', style: t.bodyMedium)),
        if (notifications == false) TextButton(onPressed: () async {
          final ok = (await Permission.notification.request()).isGranted;
          if (mounted) setState(() => notifications = ok);
        }, child: const Text('Turn on')),
      ])),
      const G2Section('Updates'),
      G2Card(child: Row(children: [
        IconTile(Icons.system_update_outlined, color: cs.primary), const SizedBox(width: Gap.m),
        Expanded(child: Text('Guardian Money ${version.isEmpty ? '' : version}', style: t.bodyMedium)),
        TextButton(onPressed: widget.onCheckUpdate, child: const Text('Check now')),
      ])),
    ]));
  }
}
