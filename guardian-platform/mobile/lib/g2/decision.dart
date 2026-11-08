// Guardian 2: how a purchase and its decision look everywhere (Today, Money, Family, Try a tap, "I'm about to buy").
//   • ApprovalCard   — a waiting request: amount, who, why, big Approve (fingerprint first) / Decline
//   • PurchaseRow    — one line of history with the level badge; tap for "why"
//   • DecisionPanel  — the live result of a request or a simulated tap
//   • showPurchaseSheet — the full "why": every reason, the best option, the budget after, the AI's part
import 'package:flutter/material.dart';
import 'levels.dart';
import 'models.dart';
import 'money_model.dart';
import 'ui.dart';

String _actor(Purchase p) => p.byAgent ? (p.actorName.isNotEmpty ? '${p.actorName} (assistant)' : 'An assistant') : p.who;

class ApprovalCard extends StatefulWidget {
  final Purchase p; final MoneyModel model;
  const ApprovalCard({super.key, required this.p, required this.model});
  @override
  State<ApprovalCard> createState() => _ApprovalCardState();
}

class _ApprovalCardState extends State<ApprovalCard> {
  bool busy = false;
  @override
  void initState() {
    super.initState();
    widget.model.loadAdvice(widget.p.id).then((_) { if (mounted) setState(() {}); });   // the advisor's words, when it has them
  }
  Future<void> _go(bool approve) async {
    setState(() => busy = true);
    final m = await widget.model.decide(context, widget.p, approve);
    if (!mounted) return;
    setState(() => busy = false);
    if (m != null) say(context, m);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final p = widget.p; final l = p.level ?? Level.confirm;
    final who = _actor(p);
    final adv = widget.model.adviceFor(p.id);
    final best = str(adv?['best_option']).isNotEmpty ? str(adv!['best_option']) : p.advice;
    final explain = str(adv?['explanation']);
    return G2Card(border: l.accent.withValues(alpha: .55), onTap: () => showPurchaseSheet(context, p, model: widget.model),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Wrap(alignment: WrapAlignment.spaceBetween, crossAxisAlignment: WrapCrossAlignment.center, spacing: Gap.s, runSpacing: Gap.xs, children: [
          LevelBadge(l),
          if (p.expiresAt != null) Row(mainAxisSize: MainAxisSize.min, children: [
            Icon(Icons.schedule, size: 16, color: cs.onSurfaceVariant), const SizedBox(width: 4),
            Flexible(child: Text('Ends ${agoOf(p.expiresAt)}', style: t.labelMedium?.copyWith(color: cs.onSurfaceVariant))),
          ]),
        ]),
        const SizedBox(height: Gap.m),
        Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          IconTile(p.byAgent ? Icons.smart_toy_outlined : categoryIcon(p.category), color: l.ink(context)),
          const SizedBox(width: Gap.m),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(p.merchant.isEmpty ? 'A purchase' : p.merchant, style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800), maxLines: 2, overflow: TextOverflow.ellipsis),
            Text([if (who.isNotEmpty) who, if (p.category.isNotEmpty) categoryName(p.category), if (p.at != null) agoOf(p.at)].join(' · '),
                style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
            if (largeText(context)) Text(money(p.amount, currency: p.currency), style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
          ])),
          if (!largeText(context)) ...[
            const SizedBox(width: Gap.s),
            Text(money(p.amount, currency: p.currency), style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800, fontFeatures: const [FontFeature.tabularFigures()])),
          ],
        ]),
        if (p.reasons.isNotEmpty) ...[
          const SizedBox(height: Gap.m),
          for (final r in p.reasons.take(2)) Padding(padding: const EdgeInsets.only(bottom: 4), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Padding(padding: const EdgeInsets.only(top: 3), child: Icon(Icons.info_outline, size: 16, color: l.ink(context))), const SizedBox(width: 8),
            Expanded(child: Text(r, style: t.bodyMedium)),
          ])),
        ],
        if (explain.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.xs), child: Text(explain, style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
        if (best.isNotEmpty) Container(margin: const EdgeInsets.only(top: Gap.s), padding: const EdgeInsets.all(Gap.m),
            decoration: BoxDecoration(color: cs.primaryContainer.withValues(alpha: .55), borderRadius: BorderRadius.circular(14)),
            child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Icon(Icons.lightbulb_outline, size: 18, color: cs.onPrimaryContainer), const SizedBox(width: 8),
              Expanded(child: Text(best, style: t.bodyMedium?.copyWith(color: cs.onPrimaryContainer, fontWeight: FontWeight.w600))),
            ])),
        const SizedBox(height: Gap.l),
        Row(children: [
          Expanded(child: OutlinedButton.icon(onPressed: busy ? null : () => _go(false), icon: const Icon(Icons.close), label: const Text('Decline'))),
          const SizedBox(width: Gap.m),
          Expanded(child: FilledButton.icon(onPressed: busy ? null : () => _go(true), icon: const Icon(Icons.fingerprint),
              style: FilledButton.styleFrom(backgroundColor: Level.auto.ink(context), foregroundColor: Colors.white),
              label: Text(busy ? 'One moment…' : 'Approve'))),
        ]),
      ]));
  }
}

class PurchaseRow extends StatelessWidget {
  final Purchase p; final MoneyModel? model;
  const PurchaseRow({super.key, required this.p, this.model});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final l = p.level;
    final color = p.declined ? Level.block.ink(context) : l?.ink(context) ?? cs.primary;
    return G2Row(
      onTap: () => showPurchaseSheet(context, p, model: model),
      leading: IconTile(p.byAgent ? Icons.smart_toy_outlined : categoryIcon(p.category), color: color, size: 40),
      title: p.merchant.isEmpty ? 'A purchase' : p.merchant,
      subtitle: [p.statusWords, if (p.byAgent) _actor(p), if (p.at != null) agoOf(p.at)].join(' · '),
      trailing: Column(crossAxisAlignment: CrossAxisAlignment.end, mainAxisSize: MainAxisSize.min, children: [
        Text(money(p.amount, currency: p.currency), style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800,
            decoration: p.declined ? TextDecoration.lineThrough : null, color: p.declined ? cs.onSurfaceVariant : null)),
        const SizedBox(height: 4),
        LevelBadge(l, compact: true),
      ]));
  }
}

/// The live outcome of a request or a simulated tap.
class DecisionPanel extends StatelessWidget {
  final Purchase d; final bool simulated;
  const DecisionPanel({super.key, required this.d, this.simulated = false});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final l = d.level ?? (d.approved ? Level.auto : d.declined ? Level.block : Level.confirm);
    final (icon, head) = d.approved ? (Icons.check_circle, simulated ? 'Approved at the till' : 'Approved')
        : d.pending ? (Icons.hourglass_top, l == Level.family ? 'Waiting for family' : 'Waiting for your OK')
        : (Icons.cancel, l == Level.block ? 'Blocked' : simulated ? 'Declined at the till' : 'Declined');
    final b = d.budget;
    return Container(padding: const EdgeInsets.all(Gap.l + 2), decoration: BoxDecoration(color: l.wash(context), borderRadius: BorderRadius.circular(22),
        border: Border.all(color: l.accent.withValues(alpha: .5))),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Icon(icon, color: l.ink(context), size: 34), const SizedBox(width: Gap.m),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(head, style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800, color: l.ink(context))),
            Text('${money(d.amount, currency: d.currency)}${d.merchant.isNotEmpty ? ' at ${d.merchant}' : ''}', style: t.bodyLarge),
            const SizedBox(height: Gap.s),
            LevelBadge(l),
          ])),
        ]),
        if (d.reasons.isNotEmpty) ...[
          const SizedBox(height: Gap.m),
          Text('Why', style: t.labelLarge?.copyWith(color: cs.onSurfaceVariant, fontWeight: FontWeight.w700)),
          for (final r in d.reasons) Padding(padding: const EdgeInsets.only(top: 4), child: Text('• $r', style: t.bodyMedium)),
        ],
        if (d.advice.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(Icons.lightbulb_outline, size: 18, color: cs.primary), const SizedBox(width: 8),
          Expanded(child: Text(d.advice, style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w600))),
        ])),
        if (b.isNotEmpty && numOf(b['limit']) != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(
            '${categoryName(str(b['envelope'] ?? d.category))}: ${money(numOf(b['after'] ?? b['spent']), currency: d.currency)} of ${money(numOf(b['limit']), currency: d.currency)} after this',
            style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
        if (simulated) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text('A practice tap. No money moved.',
            style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant, fontStyle: FontStyle.italic))),
      ]));
  }
}

Future<void> showPurchaseSheet(BuildContext context, Purchase p, {MoneyModel? model}) => showModalBottomSheet(context: context, isScrollControlled: true, showDragHandle: true,
  builder: (c) {
    final t = Theme.of(c).textTheme; final cs = Theme.of(c).colorScheme;
    final l = p.level;
    final raised = Level.parse(p.ai['raised_to']);
    final adv = model?.adviceFor(p.id);
    final best = str(adv?['best_option']).isNotEmpty ? str(adv!['best_option']) : p.advice;
    return SafeArea(child: SingleChildScrollView(padding: const EdgeInsets.fromLTRB(Gap.xl, 0, Gap.xl, Gap.xl), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Expanded(child: Text(p.merchant.isEmpty ? 'A purchase' : p.merchant, style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800))),
        Text(money(p.amount, currency: p.currency), style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
      ]),
      const SizedBox(height: 4),
      Text([p.statusWords, if (_actor(p).isNotEmpty) _actor(p), if (p.category.isNotEmpty) categoryName(p.category), if (p.at != null) agoOf(p.at)].join(' · '),
          style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
      if (l != null) ...[
        const SizedBox(height: Gap.l),
        Container(padding: const EdgeInsets.all(Gap.m + 2), decoration: BoxDecoration(color: l.wash(c), borderRadius: BorderRadius.circular(16)), child: Row(children: [
          Icon(l.icon, color: l.ink(c)), const SizedBox(width: Gap.m),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('${l.code} · ${l.headline}', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800, color: l.ink(c))),
            Text(LevelTexts.of(l), style: t.bodyMedium),
          ])),
        ])),
      ],
      const SizedBox(height: Gap.l),
      Text('Why', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
      if (p.reasons.isEmpty) Padding(padding: const EdgeInsets.only(top: 4), child: Text('Inside your limits and your budget, at a shop Guardian knows.', style: t.bodyLarge)),
      for (final r in p.reasons) Padding(padding: const EdgeInsets.only(top: 6), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        const Padding(padding: EdgeInsets.only(top: 6), child: Icon(Icons.circle, size: 7)), const SizedBox(width: 10),
        Expanded(child: Text(r, style: t.bodyLarge)),
      ])),
      if (str(adv?['explanation']).isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(str(adv!['explanation']), style: t.bodyLarge)),
      if (best.isNotEmpty) ...[
        const SizedBox(height: Gap.l),
        Text('Best option', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
        Padding(padding: const EdgeInsets.only(top: 4), child: Text(best, style: t.bodyLarge)),
        if (str(adv?['why']).isNotEmpty) Padding(padding: const EdgeInsets.only(top: 4), child: Text(str(adv!['why']), style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
      ],
      if (p.ai['used'] == true || raised != null) Padding(padding: const EdgeInsets.only(top: Gap.l), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Icon(Icons.auto_awesome_outlined, size: 18, color: cs.tertiary), const SizedBox(width: 8),
        Expanded(child: Text(raised != null ? 'Guardian\'s AI raised this to ${raised.code}${str(p.ai['note']).isNotEmpty ? ': ${p.ai['note']}' : '.'} It can raise a level, never lower one.'
            : 'Guardian\'s AI looked at this too. It can raise a level, never lower one.', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
      ])),
      if (p.decidedBy != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text('Decided by ${p.decidedBy}', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
      if (p.pending && model != null) ...[
        const SizedBox(height: Gap.xl),
        Row(children: [
          Expanded(child: OutlinedButton(onPressed: () async { final m = await model.decide(c, p, false); if (c.mounted) { Navigator.pop(c); if (m != null) say(context, m); } }, child: const Text('Decline'))),
          const SizedBox(width: Gap.m),
          Expanded(child: FilledButton.icon(icon: const Icon(Icons.fingerprint), label: const Text('Approve'),
              onPressed: () async { final m = await model.decide(c, p, true); if (c.mounted) { Navigator.pop(c); if (m != null) say(context, m); } })),
        ]),
      ],
    ])));
  });
