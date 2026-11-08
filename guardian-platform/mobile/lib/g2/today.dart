// Guardian 2 — Today: a greeting with the advisor's one-line briefing, the protection certificate chip, what is
// waiting for this person's OK (fingerprint approve), the budget pulse and a timeline of the last 20 things.
import 'package:flutter/material.dart';
import '../api.dart';
import '../assurance.dart';
import '../calls.dart';
import '../circle.dart';
import '../computers_screen.dart';
import '../messages.dart';
import '../theme.dart';
import '../updater.dart';
import 'decision.dart';
import 'exposure.dart';
import 'home_tunnel.dart';
import 'identity.dart';
import 'intervention_card.dart';
import 'levels.dart';
import 'models.dart';
import 'money_model.dart';
import 'optout.dart';
import 'ui.dart';

class TodayTab extends StatelessWidget {
  final Api api; final CircleModel circle; final MoneyModel money; final CallStore calls; final MessageStore messages;
  final UpdateInfo? update; final VoidCallback? onUpdate;
  /// Opens an app route ("money.cards", "ask", "family"…): see the router in main.dart.
  final void Function(String route) open;
  final VoidCallback onListen, onCheck, onAsk;
  const TodayTab({super.key, required this.api, required this.circle, required this.money, required this.calls, required this.messages,
      required this.open, required this.onListen, required this.onCheck, required this.onAsk, this.update, this.onUpdate});

  Future<void> _refresh() async { await Future.wait([circle.refresh(), money.refresh()]); }

  String _greeting() {
    final h = DateTime.now().hour;
    return h < 5 ? 'Good evening' : h < 12 ? 'Good morning' : h < 18 ? 'Good afternoon' : 'Good evening';
  }

  String? _name() {
    String n = '';
    for (final p in circle.profiles) { if (p['you'] == true) n = str(p['label']); }
    if (n.isEmpty) n = str(circle.view?['me']?['name']);
    n = n.replaceAll(RegExp(r"'s (phone|iphone|pixel|galaxy)$", caseSensitive: false), '').trim();
    return n.isEmpty || n.contains('phone') ? null : n.split(' ').first;
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final name = _name();
    final mine = money.mine;
    final now = DateTime.now();
    const days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
    const months = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

    final problem = api.linked ? (circle.error ?? money.error) : null;
    final left = <Widget>[
      _Briefing(api: api, money: money, offline: isOffline(problem), onAsk: () => open('ask'), onSetup: () => open('settings')),
      if (problem != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(child: ErrorNote(problem, padding: EdgeInsets.zero, onRetry: _refresh))),
      if (api.linked) CertificateChip(api: api, stamp: circle.updated, onOpenTab: (tab) => open(tab)),
      HomeTunnelChip(stamp: circle.updated, onOpen: () => open('protect.tunnel')),
      if (api.linked) ExposureTodayCard(api: api, stamp: circle.updated, onOpen: () => open('protect.exposure')),
      if (api.linked) OptoutTodayCard(api: api, stamp: circle.updated, onOpen: () => open('protect.optout')),
      if (api.linked) IdentityTodayCard(api: api, stamp: circle.updated, onOpen: () => open('identity')),
      if (update != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(color: cs.primaryContainer, onTap: onUpdate, child: Row(children: [
        Icon(Icons.system_update, color: cs.onPrimaryContainer), const SizedBox(width: Gap.m),
        Expanded(child: Text('Update available: ${update!.label}', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700, color: cs.onPrimaryContainer))),
        FilledButton(onPressed: onUpdate, child: const Text('Install')),
      ]))),
      if (api.linked) ArmedBanner(api: api, stamp: circle.updated),
      for (final a in circle.alerts.take(2)) Padding(padding: const EdgeInsets.only(top: Gap.m), child: InterventionCard(
        title: a['kind'] == 'call' ? '${str(a['from'])} is on a call that looks like a scam' : '${str(a['from'])} needs you now',
        body: a['kind'] == 'call' ? 'Call them now. ${str(a['summary'])}' : str(a['summary']),
        action: a['kind'] == 'call' ? 'See what is happening' : 'Answer them',
        onAction: () => open('family.circle'),
      )),

      if (api.linked) ...[
        G2Section('Needs your OK', action: money.history.isEmpty ? null : 'History', onAction: () => open('money.approvals'),
            trailing: mine.isEmpty ? null : _CountBubble(mine.length, Level.confirm)),
        if (!money.loaded && money.loading) Skeleton.card(lines: 2)
        else if (mine.isEmpty) G2Card(child: Row(children: [
          IconTile(Icons.check_circle_outline, color: Level.auto.ink(context)), const SizedBox(width: Gap.m),
          Expanded(child: Text('Nothing is waiting for you. Big or unusual purchases will appear here for a quick fingerprint OK.', style: t.bodyLarge)),
        ]))
        else for (final p in mine.take(3)) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: ApprovalCard(p: p, model: money)),
        if (money.forFamily.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.s), child: G2Card(onTap: () => open('family'), child: Row(children: [
          IconTile(Icons.diversity_3, color: Level.family.ink(context)), const SizedBox(width: Gap.m),
          Expanded(child: Text('${money.forFamily.length} family purchase${money.forFamily.length == 1 ? '' : 's'} waiting for you as a verifier', style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w600))),
          const Icon(Icons.chevron_right),
        ]))),
      ],

      const G2Section('Quick actions'),
      TileGrid(min: 150, children: [
        _Action(icon: Icons.shopping_cart_checkout, label: "I'm about to buy", sub: 'Check store or price', color: Level.notify.ink(context), onTap: () => open('money.buy')),
        _Action(icon: Icons.link, label: 'Check a link', sub: 'Scan any web address', color: cs.primary, onTap: onCheck),
        _Action(icon: Icons.hearing, label: 'Listen to a call', sub: 'Live scam detector', color: cs.tertiary, onTap: onListen),
        _Action(icon: Icons.front_hand_outlined, label: 'Ask my circle', sub: 'Get a second opinion', color: cs.secondary, onTap: onAsk),
      ]),
    ];

    final pulse = money.budget?.nearest(3) ?? const <Envelope>[];
    final right = <Widget>[
      if (api.linked) ...[
        G2Section('Budget pulse', action: 'All envelopes', onAction: () => open('money.envelopes')),
        if (!money.loaded && money.loading) Skeleton.card()
        else if (pulse.isEmpty) G2Card(child: EmptyState(icon: Icons.savings_outlined, title: 'No budget yet',
            body: 'Envelopes keep each kind of spending in its lane. Guardian can suggest them from the last three months.', action: 'Set up my budget', onAction: () => open('money.envelopes')))
        else G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
          for (final e in pulse) _PulseRow(e: e, onTap: () => open('money.envelope:${e.category}')),
        ])),
      ],
      G2Section('Timeline', action: api.linked ? 'This week in numbers' : null, onAction: () => open('overview')),
      _Timeline(items: _timeline(context)),
    ];

    return SafeArea(child: PageBody(onRefresh: _refresh, children: [
      PageHeader('${_greeting()}${name != null ? ', $name' : ''}', subtitle: '${days[now.weekday - 1]}, ${months[now.month - 1]} ${now.day}',
          trailing: api.linked ? Pill(circle.roleLabel, color: circle.isCaregiver ? cs.secondary : circle.isVerifier ? cs.tertiary : cs.primary,
              icon: circle.isCaregiver ? Icons.volunteer_activism_outlined : circle.isVerifier ? Icons.verified_user_outlined : Icons.shield_outlined) : null),
      const SizedBox(height: Gap.m),
      TwoPane(left: left, right: right),
    ]));
  }

  List<_TL> _timeline(BuildContext context) {
    final out = <_TL>[];
    for (final p in money.history.take(20)) {
      final l = p.level;
      out.add(_TL(p.at ?? DateTime(2000), p.declined ? Icons.block : p.pending ? Icons.hourglass_top : p.byAgent ? Icons.smart_toy_outlined : categoryIcon(p.category),
          p.declined ? Level.block.ink(context) : l?.ink(context) ?? Level.auto.ink(context),
          '${p.declined ? (l == Level.block ? 'Blocked' : 'Declined') : p.pending ? 'Waiting' : 'Paid'} ${fmtMoney(p.amount, currency: p.currency)} at ${p.merchant.isEmpty ? 'a shop' : p.merchant}',
          [if (p.reasons.isNotEmpty && !p.approved) p.reasons.first else categoryName(p.category), if (p.byAgent) 'by an assistant'].join(' · '),
          () => showPurchaseSheet(context, p, model: money), l));
    }
    for (final e in ((circle.dash?['recent'] as List?) ?? const []).whereType<Map>()) {
      final s = str(e['status']);
      out.add(_TL(whenOf(e['ts']) ?? DateTime(2000), s == 'pending' ? Icons.pause_circle_outline : s == 'approved' ? Icons.check_circle_outline : Icons.gpp_bad_outlined,
          s == 'pending' ? Level.confirm.ink(context) : s == 'approved' ? Level.auto.ink(context) : Level.block.ink(context),
          '${s == 'pending' ? 'Held' : s == 'approved' ? 'Allowed' : 'Blocked'}: ${str(e['label'])}', str(e['device']), () => open('family.circle'), null));
    }
    for (final c in calls.calls.where((c) => c.category != 'manual').take(10)) {
      final scam = c.category == 'scam' || c.action == 'reject';
      out.add(_TL(DateTime.fromMillisecondsSinceEpoch(c.at), scam ? Icons.phone_disabled_outlined : Icons.phone_callback_outlined,
          scam ? Level.block.ink(context) : Level.confirm.ink(context), scam ? 'Scam call stopped' : 'Suspect call', c.number, () => open('protect.calls'), null));
    }
    for (final m in messages.messages.take(10)) {
      out.add(_TL(DateTime.fromMillisecondsSinceEpoch(m.at), Icons.sms_failed_outlined, m.score >= 75 ? Level.block.ink(context) : Level.family.ink(context),
          'Suspicious message in ${m.app}', m.host.isNotEmpty ? m.host : 'scored ${m.score}', () => open('protect.messages'), null));
    }
    out.sort((a, b) => b.at.compareTo(a.at));
    return out.take(20).toList();
  }

}

class _CountBubble extends StatelessWidget {
  final int n; final Level l;
  const _CountBubble(this.n, this.l);
  @override
  Widget build(BuildContext context) => Container(margin: const EdgeInsets.only(right: 4), padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 2),
      decoration: BoxDecoration(color: l.accent, borderRadius: BorderRadius.circular(999)),
      child: Text('$n', style: const TextStyle(color: Colors.black, fontWeight: FontWeight.w800)));
}

/// The hero: the advisor's line for today, or a "set up" card on an unlinked phone.
class _Briefing extends StatelessWidget {
  final Api api; final MoneyModel money; final VoidCallback onAsk, onSetup; final bool offline;
  const _Briefing({required this.api, required this.money, required this.onAsk, required this.onSetup, this.offline = false});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final linked = api.linked;
    final text = !linked ? 'Link this phone to your Guardian at home, or join a family member\'s circle.'
        : offline ? 'Protection on this phone keeps working while Guardian at home is not answering.'
        : money.briefing ?? (money.loaded ? 'All quiet. Guardian is checking calls, links and purchases for you.' : null);
    return Container(
      padding: const EdgeInsets.all(Gap.xl - 2),
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(24),
        gradient: LinearGradient(begin: Alignment.topLeft, end: Alignment.bottomRight, colors: linked ? kProtected : kSetup),
        border: Border.all(color: Colors.white.withValues(alpha: .16)),
        boxShadow: [BoxShadow(color: kProtected.first.withValues(alpha: .28), blurRadius: 22, offset: const Offset(0, 10))],
      ),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Wrap(spacing: Gap.s, runSpacing: Gap.s, crossAxisAlignment: WrapCrossAlignment.center, alignment: WrapAlignment.spaceBetween, children: [
          Row(mainAxisSize: MainAxisSize.min, children: [Container(
            padding: const EdgeInsets.all(8),
            decoration: BoxDecoration(
              color: Colors.white.withValues(alpha: .18),
              borderRadius: BorderRadius.circular(11),
              border: Border.all(color: Colors.white.withValues(alpha: .22)),
            ),
            child: Icon(linked ? Icons.shield_rounded : Icons.link_off_rounded, color: Colors.white, size: 19),
          ),
          const SizedBox(width: Gap.s),
          Flexible(
            child: Text(
              linked ? 'Your briefing' : 'Not linked yet',
              style: t.labelLarge?.copyWith(color: Colors.white, fontWeight: FontWeight.w800, letterSpacing: .2),
            ),
          )]),
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
            decoration: BoxDecoration(
              color: Colors.black.withValues(alpha: .22),
              borderRadius: BorderRadius.circular(999),
              border: Border.all(color: Colors.white.withValues(alpha: .22)),
            ),
            child: Row(mainAxisSize: MainAxisSize.min, children: [
              Container(
                width: 7,
                height: 7,
                decoration: BoxDecoration(
                  color: linked && !offline ? const Color(0xFF34D399) : const Color(0xFFFBBF24),
                  shape: BoxShape.circle,
                ),
              ),
              const SizedBox(width: 6),
              Text(
                !linked ? 'Set up' : offline ? 'Offline' : 'On',
                style: t.labelSmall?.copyWith(color: Colors.white, fontWeight: FontWeight.w800, letterSpacing: .6),
              ),
            ]),
          ),
        ]),
        const SizedBox(height: Gap.m),
        if (text == null) ...[
          Container(height: 18, decoration: BoxDecoration(color: Colors.white.withValues(alpha: .25), borderRadius: BorderRadius.circular(8))),
          const SizedBox(height: 8),
          FractionallySizedBox(widthFactor: .6, child: Container(height: 18, decoration: BoxDecoration(color: Colors.white.withValues(alpha: .25), borderRadius: BorderRadius.circular(8)))),
        ] else AnimatedSwitcher(duration: motion(context, 200), child: Text(text, key: ValueKey(text),
            style: t.titleLarge?.copyWith(color: Colors.white, fontWeight: FontWeight.w700, height: 1.32))),
        const SizedBox(height: Gap.l),
        FilledButton.icon(
          onPressed: linked ? onAsk : onSetup,
          icon: Icon(linked ? Icons.chat_bubble_outline_rounded : Icons.settings_outlined, size: 19),
          style: FilledButton.styleFrom(
            backgroundColor: Colors.white,
            foregroundColor: const Color(0xFF0A2463),
            minimumSize: const Size(0, 46),
            elevation: 0,
            shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(13)),
          ),
          label: Text(linked ? 'Ask Guardian' : 'Set up this phone', style: const TextStyle(fontWeight: FontWeight.w800)),
        ),
      ]),
    );
  }
}

/// The protection certificate as a single chip-like line: green only when the node says CERTIFIED.
class CertificateChip extends StatefulWidget {
  final Api api; final DateTime? stamp; final void Function(String tab)? onOpenTab;
  const CertificateChip({super.key, required this.api, this.stamp, this.onOpenTab});
  @override
  State<CertificateChip> createState() => _CertificateChipState();
}

class _CertificateChipState extends State<CertificateChip> {
  static Map<String, dynamic>? _cachedCard;
  Map<String, dynamic>? card = _cachedCard;
  bool failed = false;
  @override
  void initState() { super.initState(); _load(); }
  @override
  void didUpdateWidget(CertificateChip old) { super.didUpdateWidget(old); if (old.stamp != widget.stamp) _load(); }
  Future<void> _load() async {
    try {
      final r = await widget.api.assuranceCard();
      _cachedCard = r;
      if (mounted) setState(() { card = r; failed = false; });
    } catch (_) {
      if (mounted) setState(() => failed = true);
    }
  }
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final (title, detail, ok) = certificateWords(card);
    final unknown = card == null;
    final color = ok ? Level.auto.ink(context) : unknown ? cs.onSurfaceVariant : Level.confirm.ink(context);
    return Padding(padding: const EdgeInsets.only(top: Gap.m), child: Material(color: Colors.transparent, child: InkWell(
      borderRadius: BorderRadius.circular(16),
      onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => CertificateScreen(api: widget.api, onOpenTab: widget.onOpenTab))).then((_) => _load()),
      child: Container(padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 11),
        decoration: BoxDecoration(borderRadius: BorderRadius.circular(16), color: color.withValues(alpha: .09), border: Border.all(color: color.withValues(alpha: .35))),
        child: Row(children: [
          Icon(ok ? Icons.verified_user_rounded : unknown ? Icons.hourglass_empty : Icons.report_gmailerrorred_outlined, color: color, size: 20),
          const SizedBox(width: 10),
          Expanded(child: Text(unknown && failed ? 'Certificate not available right now' : ok ? title : detail.isNotEmpty ? '$title · $detail' : title,
              maxLines: 2, overflow: TextOverflow.ellipsis, style: t.labelLarge?.copyWith(color: color, fontWeight: FontWeight.w700))),
          Icon(Icons.chevron_right_rounded, color: color, size: 20),
        ])))));
  }
}

class _PulseRow extends StatelessWidget {
  final Envelope e; final VoidCallback onTap;
  const _PulseRow({required this.e, required this.onTap});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final l = e.hint;
    final over = e.remaining < 0;
    return InkWell(onTap: onTap, borderRadius: BorderRadius.circular(14), child: Padding(padding: const EdgeInsets.symmetric(vertical: Gap.m), child: Column(children: [
      SpreadRow(gap: Gap.s, leading: Icon(categoryIcon(e.category), size: 20, color: l.ink(context)),
        main: Text(categoryName(e.category), style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
        trailing: Text(over ? '${moneyShort(-e.remaining)} over' : '${moneyShort(e.remaining)} left',
            style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800, color: over || e.ratio >= .8 ? l.ink(context) : null)),
      ),
      const SizedBox(height: 8),
      Bar(value: e.ratio, color: l == Level.auto ? cs.primary : l.accent),
      const SizedBox(height: 4),
      Align(alignment: Alignment.centerLeft, child: Text('${moneyShort(e.spent)} of ${moneyShort(e.limit)}${e.estimated ? ' (some estimated)' : ''}',
          style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
    ])));
  }
}

class _Action extends StatelessWidget {
  final IconData icon; final String label; final String? sub; final Color color; final VoidCallback onTap;
  const _Action({required this.icon, required this.label, this.sub, required this.color, required this.onTap});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final cs = Theme.of(context).colorScheme;
    return G2Card(
      onTap: onTap,
      padding: const EdgeInsets.symmetric(vertical: 14, horizontal: Gap.m),
      child: Row(children: [
        IconTile(icon, color: color, size: 40),
        const SizedBox(width: Gap.m),
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            mainAxisSize: MainAxisSize.min,
            children: [
              Text(label, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800, height: 1.18), maxLines: 2, overflow: TextOverflow.ellipsis),
              if (sub != null) ...[
                const SizedBox(height: 2),
                Text(sub!, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant, height: 1.15), maxLines: 1, overflow: TextOverflow.ellipsis),
              ],
            ],
          ),
        ),
      ]),
    );
  }
}

class _TL {
  final DateTime at; final IconData icon; final Color color; final String title, sub; final VoidCallback? onTap; final Level? level;
  _TL(this.at, this.icon, this.color, this.title, this.sub, this.onTap, this.level);
}

class _Timeline extends StatelessWidget {
  final List<_TL> items;
  const _Timeline({required this.items});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    if (items.isEmpty) {
      return const G2Card(child: EmptyState(icon: Icons.timeline, title: 'Nothing yet today',
          body: 'Purchases, blocked sites, calls and checks will line up here as they happen.'));
    }
    return G2Card(padding: const EdgeInsets.fromLTRB(Gap.m, Gap.s, Gap.m, Gap.s), child: Column(children: [
      for (var i = 0; i < items.length; i++) InkWell(onTap: items[i].onTap, borderRadius: BorderRadius.circular(12), child: IntrinsicHeight(child: Row(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        SizedBox(width: 40, child: Column(children: [
          Container(width: 2, height: 10, color: i == 0 ? Colors.transparent : cs.outlineVariant),
          Container(width: 32, height: 32, decoration: BoxDecoration(color: items[i].color.withValues(alpha: .14), shape: BoxShape.circle),
              child: Icon(items[i].icon, size: 17, color: items[i].color)),
          Expanded(child: Container(width: 2, color: i == items.length - 1 ? Colors.transparent : cs.outlineVariant)),
        ])),
        const SizedBox(width: Gap.s),
        Expanded(child: Padding(padding: const EdgeInsets.symmetric(vertical: 10), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(items[i].title, style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w600), maxLines: 2, overflow: TextOverflow.ellipsis),
          Text([if (items[i].sub.isNotEmpty) items[i].sub, agoOf(items[i].at)].join(' · '), style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant), maxLines: 1, overflow: TextOverflow.ellipsis),
        ]))),
        if (items[i].level != null) Center(child: LevelBadge(items[i].level, compact: true)),
      ]))),
    ]));
  }
}
