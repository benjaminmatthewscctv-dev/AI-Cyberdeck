import 'package:flutter/material.dart';
import 'account_health.dart';
import 'api.dart';
import 'assurance.dart';
import 'calls.dart';
import 'circle.dart';
import 'computers_screen.dart';
import 'cues.dart';
import 'messages.dart';
import 'theme.dart';
import 'updater.dart';

/// Home: is this phone protected, what needs a person, and the week in numbers.
class HomeTab extends StatelessWidget {
  final Api api; final CircleModel circle; final CallStore calls; final MessageStore messages; final UpdateInfo? update;
  final VoidCallback onOpenMessages, onUpdate, onOpenCircle, onOpenCalls, onOpenSettings, onCheck, onAsk;
  final Future<CallState?> Function() onListen;
  const HomeTab({super.key, required this.api, required this.circle, required this.calls, required this.messages, required this.onOpenMessages, required this.update, required this.onUpdate,
      required this.onOpenCircle, required this.onOpenCalls, required this.onOpenSettings, required this.onCheck, required this.onAsk,
      required this.onListen});

  static const _days = ['M', 'T', 'W', 'T', 'F', 'S', 'S'];

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final d = circle.dash;
    final totals = (d?['totals'] as Map?)?.cast<String, dynamic>() ?? const {};
    final week = ((d?['week'] as List?) ?? []).cast<Map<String, dynamic>>();
    final tactics = ((d?['tactics'] as List?) ?? []).cast<Map<String, dynamic>>();
    final recent = ((d?['recent'] as List?) ?? []).cast<Map<String, dynamic>>();
    final weekAgo = DateTime.now().millisecondsSinceEpoch - 7 * 86400000;
    final phoneCalls = calls.calls.where((c) => c.at > weekAgo && c.category != 'manual').length;
    int n(String k) => ((totals[k] as num?) ?? 0).toInt();

    return SafeArea(child: RefreshIndicator(onRefresh: circle.refresh, child: ListView(padding: const EdgeInsets.fromLTRB(20, 16, 20, 32), children: [
      Row(children: [
        Expanded(child: Text('Security Center', style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800))),
        if (api.linked) Pill(circle.roleLabel, color: circle.isCaregiver ? cs.secondary : circle.isVerifier ? cs.tertiary : cs.primary,
            icon: circle.isCaregiver ? Icons.volunteer_activism_outlined : circle.isVerifier ? Icons.verified_user_outlined : Icons.shield_outlined),
      ]),
      // ---- the protection certificate: green only when the node's own measurement says CERTIFIED
      CertificateCard(api: api, stamp: circle.updated, onOpenTab: (tab) => switch (tab) {
        'circle' => onOpenCircle(), 'settings' => onOpenSettings(), 'messages' => onOpenMessages(), 'calls' => onOpenCalls(), _ => null }),
      const SizedBox(height: 14),
      _Hero(api: api, circle: circle, onOpenSettings: onOpenSettings),

      if (update != null) Padding(padding: const EdgeInsets.only(top: 12), child: Panel(color: cs.primaryContainer, onTap: onUpdate, child: Row(children: [
        Icon(Icons.system_update, color: cs.onPrimaryContainer), const SizedBox(width: 14),
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Update available: ${update!.label}', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700, color: cs.onPrimaryContainer)),
          if (update!.notes.isNotEmpty) Text(update!.notes, maxLines: 2, overflow: TextOverflow.ellipsis, style: t.bodySmall?.copyWith(color: cs.onPrimaryContainer)),
        ])),
        FilledButton(onPressed: onUpdate, style: FilledButton.styleFrom(minimumSize: const Size(0, 40)), child: const Text('Install')),
      ]))),

      // ---- things that need a person
      ArmedBanner(api: api, stamp: circle.updated),                       // payments paused after a remote-control session (area 4)
      for (final a in circle.alerts.take(2)) Padding(padding: const EdgeInsets.only(top: 12), child: Panel(color: Risk.danger.withValues(alpha: .14), onTap: onOpenCircle,
        child: Row(children: [
          const Icon(Icons.warning_amber_rounded, color: Risk.danger, size: 30), const SizedBox(width: 14),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(a['kind'] == 'call' ? '${a['from']} is on a call that looks like a scam' : '${a['from']} needs you now', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
            Text(a['kind'] == 'call' ? 'Call them now. ${a['summary']}' : '${a['summary']}', style: t.bodyMedium, maxLines: 3, overflow: TextOverflow.ellipsis),
          ])),
        ]))),
      if (circle.attention - circle.alerts.length > 0) Padding(padding: const EdgeInsets.only(top: 12), child: Panel(color: Risk.caution.withValues(alpha: .14), onTap: onOpenCircle,
        child: Row(children: [
          const Icon(Icons.mark_chat_unread_outlined, color: Risk.caution), const SizedBox(width: 14),
          Expanded(child: Text('${circle.attention - circle.alerts.length} waiting for your answer in the circle', style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w600))),
          const Icon(Icons.chevron_right),
        ]))),
      if (!circle.isVerifier && circle.holdsWaiting > 0) Padding(padding: const EdgeInsets.only(top: 12), child: Panel(onTap: onOpenCircle, child: Row(children: [
        const Icon(Icons.pause_circle_outline, color: Risk.caution), const SizedBox(width: 14),
        Expanded(child: Text('${circle.holdsWaiting} held site${circle.holdsWaiting == 1 ? '' : 's'} waiting for a verifier', style: t.bodyLarge)),
      ]))),

      if (messages.risky.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 12), child: Panel(color: Risk.warning.withValues(alpha: .14), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        const Icon(Icons.screen_share_outlined, color: Risk.warning), const SizedBox(width: 14),
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Remote-control access on this phone', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
          Text('${messages.risky.join(', ')}. Scammers ask people to install these so they can see and control the phone. Remove anything you did not set up yourself.', style: t.bodyMedium),
        ])),
      ]))),
      if (((d?['network'] as Map?)?['new'] as num? ?? 0) > 0) Padding(padding: const EdgeInsets.only(top: 12), child: Panel(child: Row(children: [
        const Icon(Icons.router_outlined, color: Risk.caution), const SizedBox(width: 14),
        Expanded(child: Text('${(d!['network'] as Map)['new']} new device${(d['network'] as Map)['new'] == 1 ? '' : 's'} joined your home network. Check Network in the admin panel.', style: t.bodyLarge)),
      ]))),

      // ---- quick actions
      const SizedBox(height: 16),
      Row(children: [
        Expanded(child: _Action(icon: Icons.hearing, label: 'Listen to\na call', color: cs.primary, onTap: () async {
          final r = await onListen();
          if (r != null && context.mounted) _afterCall(context, r);
        })),
        const SizedBox(width: 10),
        Expanded(child: _Action(icon: Icons.link, label: 'Check\na link', color: cs.secondary, onTap: onCheck)),
        const SizedBox(width: 10),
        Expanded(child: _Action(icon: Icons.front_hand_outlined, label: 'Ask my\ncircle', color: cs.tertiary, onTap: onAsk)),
      ]),

      // ---- connected apps (Google Voice, texts, chat and social apps)
      Padding(padding: const EdgeInsets.only(top: 10), child: Panel(onTap: onOpenMessages,
        color: messages.recent > 0 ? Risk.warning.withValues(alpha: .14) : null, child: Row(children: [
          Icon(messages.enabled ? Icons.mark_chat_read_outlined : Icons.mark_chat_unread_outlined, color: messages.recent > 0 ? Risk.warning : cs.primary),
          const SizedBox(width: 14),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(messages.recent > 0 ? '${messages.recent} suspicious message${messages.recent == 1 ? '' : 's'} this week' : 'Connected apps',
                style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
            Text(messages.enabled ? 'Checking messages in ${messages.watching} app${messages.watching == 1 ? '' : 's'}'
                : 'Check Google Voice, texts and social apps for scam messages', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          ])),
          const Icon(Icons.chevron_right),
        ]))),

      // ---- account takeover: SIM swap, breaches, the five protections (area 3)
      AccountHealthCard(api: api, stamp: circle.updated),

      // ---- the week in numbers
      if (api.linked) ...[
        SectionHeader('This week', action: circle.updated == null ? null : 'Updated ${_clock(circle.updated!)}', onAction: circle.refresh),
        IntrinsicHeight(child: Row(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Expanded(child: StatTile(icon: Icons.gpp_good_outlined, value: compact(n('stopped')), label: 'Threats stopped', color: Risk.ok)),
          const SizedBox(width: 10),
          Expanded(child: StatTile(icon: Icons.travel_explore, value: compact(n('checked')), label: 'Lookups checked')),
        ])),
        const SizedBox(height: 10),
        IntrinsicHeight(child: Row(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Expanded(child: StatTile(icon: Icons.phone_disabled_outlined, value: '${n('scam_calls')}', label: 'Scam calls caught', color: Risk.danger, onTap: onOpenCalls)),
          const SizedBox(width: 10),
          Expanded(child: StatTile(icon: Icons.phone_callback_outlined, value: '$phoneCalls', label: 'Suspect calls on this phone', color: Risk.warning, onTap: onOpenCalls)),
        ])),
        if (n('ads_blocked') + n('adult_blocked') > 0) Padding(padding: const EdgeInsets.only(top: 10), child: IntrinsicHeight(child: Row(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Expanded(child: StatTile(icon: Icons.block, value: compact(n('ads_blocked')), label: 'Ads and trackers blocked', color: cs.secondary)),
          const SizedBox(width: 10),
          Expanded(child: StatTile(icon: Icons.family_restroom, value: compact(n('adult_blocked')), label: 'Adult sites blocked', color: cs.tertiary)),
        ]))),
        if (week.length == 7) Padding(padding: const EdgeInsets.only(top: 10), child: Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Stopped per day', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
          Text('Blocked sites, held sites and scam calls across the household', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          const SizedBox(height: 12),
          WeekBars(color: cs.primary,
              values: [for (final w in week) ((w['stopped'] as num) + (w['held'] as num) + (w['calls'] as num)).toInt()],
              labels: [for (final w in week) _days[(DateTime.tryParse(w['day'] as String)?.weekday ?? 1) - 1]]),
        ]))),
        Padding(padding: const EdgeInsets.only(top: 10), child: Panel(onTap: onOpenCircle, child: Row(children: [
          Icon(Icons.diversity_3, color: cs.tertiary), const SizedBox(width: 14),
          Expanded(child: Text(circle.verifiers == 0
              ? (circle.isVerifier ? 'You are verifying for this household' : 'No one is verifying for you yet. Add a trusted person.')
              : '${circle.verifiers} trusted ${circle.verifiers == 1 ? 'person verifies' : 'people verify'} for this household', style: t.bodyLarge)),
          const Icon(Icons.chevron_right),
        ]))),
      ],

      if (tactics.isNotEmpty) ...[
        const SectionHeader('What scammers tried (30 days)'),
        Panel(child: Column(children: [
          for (final x in tactics) ShareBar(label: x['label'] as String, value: (x['n'] as num).toInt(),
              top: (tactics.first['n'] as num).toInt(), color: cs.primary),
        ])),
      ],

      if (recent.isNotEmpty) ...[
        const SectionHeader('Recent activity'),
        Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: [
          for (final e in recent.take(6)) ListTile(dense: true,
            leading: Icon(switch (e['status']) { 'pending' => Icons.pause_circle_outline, 'approved' => Icons.check_circle_outline, _ => Icons.block },
                color: switch (e['status']) { 'pending' => Risk.caution, 'approved' => Risk.ok, _ => Risk.danger }),
            title: Text(e['label'] as String, style: const TextStyle(fontWeight: FontWeight.w600)),
            subtitle: Text('${e['device']} · ${timeAgo(e['ts'] as num?)}'),
            trailing: Text(switch (e['status']) { 'pending' => 'Held', 'approved' => 'Allowed', 'denied' => 'Denied', _ => 'Blocked' }, style: t.labelMedium)),
        ])),
      ],

      Warnings(api: api),

      const SectionHeader('Good habit'),
      Panel(child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Icon(Icons.key_outlined, color: cs.primary), const SizedBox(width: 14),
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('The family safe word', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
          const SizedBox(height: 4),
          Text('Agree on one word with your family. If anyone calls saying a relative is in trouble, ask for the word. '
              'Scammers who clone voices cannot know it.', style: t.bodyMedium),
        ])),
      ])),
    ])));
  }

  static String _clock(DateTime d) => '${d.hour.toString().padLeft(2, '0')}:${d.minute.toString().padLeft(2, '0')}';

  void _afterCall(BuildContext context, CallState s) {
    if (s.score < 25) return;
    showDialog(context: context, builder: (_) => AlertDialog(
      title: const Text('Report that call?'),
      content: Text('This call scored ${s.score}. Reporting the number warns other members. No recording is sent.'),
      actions: [
        TextButton(onPressed: () => Navigator.pop(context), child: const Text('Not now')),
        FilledButton(onPressed: () async {
          final n = await _askNumber(context);
          if (n != null && n.isNotEmpty) { try { await api.report(n, s.score >= 75 ? 'scam' : 'spam', s.score); } catch (_) {} }
          if (context.mounted) Navigator.pop(context);
        }, child: const Text('Report number')),
      ]));
  }

  Future<String?> _askNumber(BuildContext context) async {
    final c = TextEditingController();
    return showDialog<String>(context: context, builder: (_) => AlertDialog(
      title: const Text('Which number called?'),
      content: TextField(controller: c, keyboardType: TextInputType.phone, decoration: const InputDecoration(hintText: '(256) 555-0100')),
      actions: [FilledButton(onPressed: () => Navigator.pop(context, c.text), child: const Text('Done'))]));
  }
}

class _Hero extends StatelessWidget {
  final Api api; final CircleModel circle; final VoidCallback onOpenSettings;
  const _Hero({required this.api, required this.circle, required this.onOpenSettings});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final offline = api.linked && circle.error != null;
    final alert = circle.alerts.isNotEmpty;
    final (title, sub, icon, colors) = !api.linked
        ? ('Not linked yet', 'Link this phone to your Security Center, or join a family member\'s circle.', Icons.link_off, kSetup)
        : alert ? ('Someone needs you', 'A person in your circle is on a risky call right now.', Icons.warning_amber_rounded, kAlert)
        : offline ? ('Node not reachable', 'Call checks on this phone still work. Numbers below are the last ones received.', Icons.cloud_off, kOffline)
        : ('You are protected', 'Calls, links and sites are being checked.', Icons.verified_user, kProtected);
    final node = circle.dash?['node'] as String?;
    return Container(
      padding: const EdgeInsets.all(22),
      decoration: BoxDecoration(borderRadius: BorderRadius.circular(28),
          gradient: LinearGradient(begin: Alignment.topLeft, end: Alignment.bottomRight, colors: colors)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Container(padding: const EdgeInsets.all(12), decoration: BoxDecoration(color: Colors.white.withValues(alpha: .2), borderRadius: BorderRadius.circular(18)),
              child: Icon(icon, color: Colors.white, size: 30)),
          const Spacer(),
          if (api.linked && node != null) Container(padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
              decoration: BoxDecoration(color: Colors.white.withValues(alpha: .2), borderRadius: BorderRadius.circular(999)),
              child: Row(mainAxisSize: MainAxisSize.min, children: [
                Icon(offline ? Icons.circle_outlined : Icons.circle, size: 9, color: Colors.white), const SizedBox(width: 6),
                Text(node, style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w600, fontSize: 13)),
              ])),
        ]),
        const SizedBox(height: 18),
        Text(title, style: t.headlineMedium?.copyWith(color: Colors.white, fontWeight: FontWeight.w800)),
        const SizedBox(height: 4),
        Text(sub, style: t.bodyLarge?.copyWith(color: Colors.white.withValues(alpha: .9))),
        if (!api.linked) Padding(padding: const EdgeInsets.only(top: 16), child: FilledButton(
            style: FilledButton.styleFrom(backgroundColor: Colors.white, foregroundColor: kSetup.last),
            onPressed: onOpenSettings, child: const Text('Set up this phone'))),
      ]));
  }
}

class _Action extends StatelessWidget {
  final IconData icon; final String label; final Color color; final VoidCallback onTap;
  const _Action({required this.icon, required this.label, required this.color, required this.onTap});
  @override
  Widget build(BuildContext context) => Panel(onTap: onTap, color: color.withValues(alpha: .13), padding: const EdgeInsets.symmetric(vertical: 16, horizontal: 8),
    child: Column(children: [
      Icon(icon, color: color, size: 28),
      const SizedBox(height: 8),
      Text(label, textAlign: TextAlign.center, style: Theme.of(context).textTheme.labelLarge?.copyWith(fontWeight: FontWeight.w700, height: 1.2)),
    ]));
}

// ------------------------------------------------------------------ latest official scam warnings
/// The newest government scam warnings the node has collected (FTC, FBI). Headlines only until tapped.
class Warnings extends StatefulWidget {
  final Api api;
  const Warnings({super.key, required this.api});
  @override
  State<Warnings> createState() => _WarningsState();
}

class _WarningsState extends State<Warnings> {
  List<Map<String, dynamic>> items = [];
  @override
  void initState() { super.initState(); _load(); }
  Future<void> _load() async {
    if (!widget.api.linked) return;
    try {
      final r = await widget.api.watchLatest();
      final list = ((r['items'] as List?) ?? []).cast<Map<String, dynamic>>();
      if (mounted) setState(() => items = list.take(5).toList());
    } catch (_) { /* no node, no warnings: the tab stays as it was */ }
  }

  String _date(num? ts) {
    if (ts == null) return '';
    final d = DateTime.fromMillisecondsSinceEpoch((ts * 1000).round());
    return '${d.month}/${d.day}';
  }

  @override
  Widget build(BuildContext context) {
    if (items.isEmpty) return const SizedBox.shrink();
    final t = Theme.of(context).textTheme;
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      const SectionHeader('Latest scam warnings'),
      Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: [
        for (final i in items) ListTile(
          leading: const Icon(Icons.campaign_outlined),
          title: Text((i['title'] ?? '').toString(), maxLines: 2, overflow: TextOverflow.ellipsis, style: const TextStyle(fontWeight: FontWeight.w600)),
          subtitle: Text('${i['label'] ?? ''} · ${_date(i['published'] as num?)}'),
          onTap: () => showDialog(context: context, builder: (c) => AlertDialog(
            title: Text((i['title'] ?? '').toString()),
            content: SingleChildScrollView(child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
              Text((i['excerpt'] ?? '').toString()),
              const SizedBox(height: 12),
              SelectableText((i['link'] ?? '').toString(), style: t.bodySmall),
            ])),
            actions: [TextButton(onPressed: () => Navigator.pop(c), child: const Text('Close'))]))),
      ])),
    ]);
  }
}
