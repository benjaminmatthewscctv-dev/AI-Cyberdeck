// Guardian 2 — "How approvals work": the five levels, interactive. Drag the amount and watch the level change, using
// this member's own policy (GET /api/f/purchases/policy). The real decision also weighs the budget, the shop, scam
// signs and the AI, which may only raise a level.
import 'dart:math' as math;
import 'package:flutter/material.dart';
import '../api.dart';
import 'levels.dart';
import 'models.dart';
import 'ui.dart';

class HowApprovalsScreen extends StatefulWidget {
  final Api api; final Policy? policy; final double? initialAmount;
  const HowApprovalsScreen({super.key, required this.api, this.policy, this.initialAmount});
  @override
  State<HowApprovalsScreen> createState() => _HowApprovalsScreenState();
}

class _HowApprovalsScreenState extends State<HowApprovalsScreen> {
  Policy? policy;
  bool fromNode = false, agent = false, newShop = true;
  String kind = 'ordinary';
  late double v;     // slider position 0..1 (amount grows with its square: fine control at small amounts)

  @override
  void initState() {
    super.initState();
    policy = widget.policy;
    fromNode = widget.policy != null;
    final start = widget.initialAmount ?? ((policy ?? const Policy()).confirmOver * .6).toDouble();
    v = math.sqrt((start / _max).clamp(0, 1));
    if (widget.policy == null && widget.api.linked) {
      widget.api.purchasePolicy().then((r) { if (mounted) setState(() { policy = Policy.fromJson(r); fromNode = true; }); }).catchError((_) {});
    }
    if (widget.api.linked) widget.api.purchaseLevels().then((r) { LevelTexts.apply(r); if (mounted) setState(() {}); }).catchError((_) {});
  }

  Policy get p => policy ?? const Policy();
  double get _max {
    final f = (policy ?? const Policy()).familyOver.toDouble();
    final top = math.max(50.0, f * 1.6);
    final step = top > 1000 ? 500.0 : top > 200 ? 50.0 : 10.0;
    return (top / step).ceil() * step;
  }
  num get amount {
    final a = _max * v * v;
    return a < 20 ? a.round() : a < 200 ? (a / 5).round() * 5 : (a / 10).round() * 10;
  }
  String get category => switch (kind) { 'gift' => 'gift_cards', 'blocked' => p.blocked.isNotEmpty ? p.blocked.first : 'gift_cards', _ => 'shopping' };

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final l = p.levelFor(amount, category: category, agent: agent, newMerchant: newShop);
    String range(Level x) => switch (x) {
      Level.auto => p.autoUnder <= 0 ? 'never on its own' : 'up to ${moneyShort(p.autoUnder)}',
      Level.notify => '${moneyShort(p.autoUnder)} to ${moneyShort(p.confirmOver)}',
      Level.confirm => '${moneyShort(p.confirmOver)} to ${moneyShort(p.familyOver)}',
      Level.family => 'over ${moneyShort(p.familyOver)}, gift cards, crypto, wires',
      Level.block => 'scam evidence, or a blocked category' };
    return Scaffold(
      appBar: AppBar(title: const Text('How approvals work')),
      body: PageBody(maxWidth: 820, children: [
        Text('Every purchase gets one of five levels before money leaves. Slide the amount to see where yours fall.', style: t.bodyLarge),
        if (!fromNode) Padding(padding: const EdgeInsets.only(top: Gap.xs), child: Text('Showing the usual limits; yours load when your Guardian answers.',
            style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
        const SizedBox(height: Gap.l),
        AnimatedContainer(duration: motion(context, 300), curve: Curves.easeOutCubic, padding: const EdgeInsets.all(Gap.xl),
          decoration: BoxDecoration(color: l.wash(context), borderRadius: BorderRadius.circular(26), border: Border.all(color: l.accent, width: 2)),
          child: Column(children: [
            Text(fmtMoney(amount, cents: false), style: t.displaySmall?.copyWith(fontWeight: FontWeight.w900, fontFeatures: const [FontFeature.tabularFigures()])),
            const SizedBox(height: Gap.s),
            AnimatedSwitcher(duration: motion(context, 250), transitionBuilder: (c, a) => ScaleTransition(scale: Tween(begin: .9, end: 1.0).animate(a), child: FadeTransition(opacity: a, child: c)),
              child: Column(key: ValueKey(l), children: [
                Row(mainAxisSize: MainAxisSize.min, children: [
                  Icon(l.icon, color: l.ink(context), size: 30), const SizedBox(width: Gap.s),
                  Flexible(child: Text('${l.code} · ${l.headline}', textAlign: TextAlign.center, style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800, color: l.ink(context)))),
                ]),
                const SizedBox(height: Gap.s),
                Text(LevelTexts.of(l), textAlign: TextAlign.center, style: t.bodyLarge),
              ])),
            const SizedBox(height: Gap.m),
            SliderTheme(data: SliderTheme.of(context).copyWith(activeTrackColor: l.accent, thumbColor: l.accent, inactiveTrackColor: l.accent.withValues(alpha: .25), trackHeight: 8),
                child: Semantics(label: 'Amount', value: fmtMoney(amount, cents: false), child: Slider(value: v, onChanged: (x) => setState(() => v = x)))),
            Row(children: [Text('\$0', style: t.labelMedium), const Spacer(), Text(fmtMoney(_max, cents: false), style: t.labelMedium)]),
          ])),
        const SizedBox(height: Gap.l),
        Wrap(spacing: Gap.s, runSpacing: Gap.s, children: [
          ChoiceChip(label: const Text('An ordinary shop'), selected: kind == 'ordinary', onSelected: (_) => setState(() => kind = 'ordinary')),
          ChoiceChip(label: const Text('Gift card or crypto'), selected: kind == 'gift', onSelected: (_) => setState(() => kind = 'gift')),
          if (p.blocked.isNotEmpty) ChoiceChip(label: Text('${categoryName(p.blocked.first)} (blocked for you)'), selected: kind == 'blocked', onSelected: (_) => setState(() => kind = 'blocked')),
        ]),
        SwitchListTile(contentPadding: EdgeInsets.zero, value: agent, onChanged: (x) => setState(() => agent = x),
            title: const Text('Bought by an assistant', style: TextStyle(fontWeight: FontWeight.w700)), subtitle: const Text('Assistants are always at least L1')),
        if (agent) SwitchListTile(contentPadding: EdgeInsets.zero, value: newShop, onChanged: (x) => setState(() => newShop = x),
            title: const Text('A shop it has not used before', style: TextStyle(fontWeight: FontWeight.w700)), subtitle: const Text('A new shop needs your OK')),
        const G2Section('The five levels'),
        G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.m, vertical: Gap.s), child: Column(children: [
          for (final x in Level.values) AnimatedContainer(duration: motion(context, 250), margin: const EdgeInsets.symmetric(vertical: 3),
            padding: const EdgeInsets.all(Gap.m), decoration: BoxDecoration(color: x == l ? x.wash(context) : Colors.transparent, borderRadius: BorderRadius.circular(16),
                border: Border.all(color: x == l ? x.accent : Colors.transparent)),
            child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Container(width: 6, height: 44, decoration: BoxDecoration(color: x.accent, borderRadius: BorderRadius.circular(3))),
              const SizedBox(width: Gap.m),
              Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text('${x.code} · ${x.short}', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800, color: x.ink(context))),
                Text(range(x), style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w600)),
                Text(x.headline, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
              ])),
            ])),
        ])),
        const SizedBox(height: Gap.l),
        G2Card(child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(Icons.auto_awesome_outlined, color: cs.tertiary), const SizedBox(width: Gap.m),
          Expanded(child: Text('The real check also looks at your budget, whether Guardian knows the shop, scam signs such as a remote-control session or a '
              'call in progress, and the time of day. Guardian\'s AI may raise a level when something looks off. It never lowers one.', style: t.bodyMedium)),
        ])),
      ]));
  }
}
