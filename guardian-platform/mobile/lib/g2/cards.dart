// Guardian 2 — cards (the sandbox issuer; CONTRACT-PART4.md cards.py). Virtual practice cards only: the phone never
// sees a card number, only the last four digits. Lock, controls, and "Try a tap": the full authorization path as if a
// shop's terminal called, with the decision shown live.
import 'package:flutter/material.dart';
import 'decision.dart';
import 'levels.dart';
import 'models.dart';
import 'money_model.dart';
import 'ui.dart';

const _art = [
  [Color(0xFF1B2A6B), Color(0xFF3B5BDB), Color(0xFF7048E8)],
  [Color(0xFF0B4F4A), Color(0xFF0F9C9A), Color(0xFF38D9A9)],
  [Color(0xFF4A1D3F), Color(0xFFB4470C), Color(0xFFF59F00)],
];

/// The card face: brand mark, chip, last four, label, "sandbox" network. A lock veil when frozen.
class CardArt extends StatelessWidget {
  final CardInfo card; final int index; final double? width;
  const CardArt({super.key, required this.card, this.index = 0, this.width});
  @override
  Widget build(BuildContext context) {
    final colors = _art[index % _art.length];
    return AspectRatio(aspectRatio: 1.586, child: AnimatedContainer(duration: motion(context, 300),
      decoration: BoxDecoration(borderRadius: BorderRadius.circular(22),
          gradient: LinearGradient(begin: Alignment.topLeft, end: Alignment.bottomRight, colors: colors),
          boxShadow: [BoxShadow(color: colors[1].withValues(alpha: Theme.of(context).brightness == Brightness.dark ? .18 : .30), blurRadius: 24, offset: const Offset(0, 8))]),
      child: Stack(children: [
        Positioned(right: -40, top: -50, child: Container(width: 200, height: 200, decoration: BoxDecoration(shape: BoxShape.circle, color: Colors.white.withValues(alpha: .07)))),
        Positioned(right: 30, bottom: -70, child: Container(width: 160, height: 160, decoration: BoxDecoration(shape: BoxShape.circle, color: Colors.white.withValues(alpha: .06)))),
        LayoutBuilder(builder: (context, c) {
          final s = (c.maxWidth / 340).clamp(.3, 1.4).toDouble();
          return Padding(padding: EdgeInsets.all(20 * s), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [
              Icon(Icons.shield, color: Colors.white, size: 22 * s), SizedBox(width: 6 * s),
              Expanded(child: Text('Guardian', maxLines: 1, overflow: TextOverflow.clip, softWrap: false,
                  style: TextStyle(color: Colors.white, fontWeight: FontWeight.w800, fontSize: 17 * s, letterSpacing: .3))),
              Container(padding: EdgeInsets.symmetric(horizontal: 8 * s, vertical: 3 * s), decoration: BoxDecoration(color: Colors.white.withValues(alpha: .18), borderRadius: BorderRadius.circular(999)),
                  child: Text('PRACTICE', style: TextStyle(color: Colors.white, fontSize: 10.5 * s, fontWeight: FontWeight.w800, letterSpacing: 1.2))),
            ]),
            const Spacer(),
            Row(children: [
              Container(width: 40 * s, height: 30 * s, decoration: BoxDecoration(borderRadius: BorderRadius.circular(6),
                  gradient: const LinearGradient(colors: [Color(0xFFF7E3A1), Color(0xFFC9A54B)]))),
              SizedBox(width: 10 * s),
              Icon(Icons.contactless_outlined, color: Colors.white.withValues(alpha: .9), size: 26 * s),
            ]),
            SizedBox(height: 14 * s),
            FittedBox(fit: BoxFit.scaleDown, alignment: Alignment.centerLeft, child: Text('••••  ••••  ••••  ${card.last4}', style: TextStyle(color: Colors.white, fontSize: 20 * s, fontWeight: FontWeight.w700, letterSpacing: 1.5,
                fontFeatures: const [FontFeature.tabularFigures()]))),
            SizedBox(height: 8 * s),
            Row(children: [
              Expanded(child: Text(card.label.toUpperCase(), maxLines: 1, overflow: TextOverflow.ellipsis,
                  style: TextStyle(color: Colors.white.withValues(alpha: .9), fontSize: 13 * s, fontWeight: FontWeight.w700, letterSpacing: 1))),
              Text(card.network.toUpperCase(), style: TextStyle(color: Colors.white, fontSize: 13 * s, fontWeight: FontWeight.w900, fontStyle: FontStyle.italic)),
            ]),
          ]));
        }),
        if (card.locked) Positioned.fill(child: Container(decoration: BoxDecoration(borderRadius: BorderRadius.circular(22), color: Colors.black.withValues(alpha: .45)),
            child: const Center(child: Column(mainAxisSize: MainAxisSize.min, children: [
              Icon(Icons.lock, color: Colors.white, size: 36), SizedBox(height: 6),
              Text('Locked', style: TextStyle(color: Colors.white, fontWeight: FontWeight.w800, fontSize: 18)),
            ])))),
      ])));
  }
}

class CardsScreen extends StatefulWidget {
  final MoneyModel money;
  const CardsScreen({super.key, required this.money});
  @override
  State<CardsScreen> createState() => _CardsScreenState();
}

class _CardsScreenState extends State<CardsScreen> {
  int page = 0;
  final ctl = PageController(viewportFraction: .9);
  final Set<String> busy = {};
  @override
  void initState() { super.initState(); widget.money.addListener(_c); }
  @override
  void dispose() { widget.money.removeListener(_c); ctl.dispose(); super.dispose(); }
  void _c() { if (mounted) setState(() {}); }

  Future<void> _create() async {
    final name = TextEditingController(text: 'Everyday');
    final ok = await showDialog<bool>(context: context, builder: (d) => AlertDialog(
      title: const Text('New practice card'),
      content: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
        const Text('A sandbox card to see how Guardian checks every tap. It cannot be used in a real shop, and no money moves.'),
        const SizedBox(height: Gap.m),
        TextField(controller: name, autofocus: true, decoration: const InputDecoration(labelText: 'Name on the card')),
      ]),
      actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')), FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Create'))]));
    if (ok != true) return;
    try { await widget.money.api.createCard(name.text.trim().isEmpty ? 'Everyday' : name.text.trim()); await widget.money.refresh(); }
    catch (e) { if (mounted) say(context, e.toString()); }
  }

  Future<void> _lock(CardInfo c, bool v) async {
    setState(() => busy.add(c.id));
    final i = widget.money.cards.indexWhere((x) => x.id == c.id);
    try {
      await widget.money.api.cardControls(c.id, {'locked': v});
      if (i >= 0) widget.money.cards[i] = c.copyWith(controls: {...c.controls, 'locked': v}, status: v ? 'locked' : 'active');
      if (mounted) say(context, v ? 'Card locked. Every tap is declined until you unlock it.' : 'Card unlocked.');
    } catch (e) { if (mounted) say(context, e.toString()); }
    if (mounted) setState(() => busy.remove(c.id));
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final cards = widget.money.cards;
    final c = cards.isEmpty ? null : cards[page.clamp(0, cards.length - 1)];
    return Scaffold(
      appBar: AppBar(title: const Text('Cards'), actions: [IconButton(onPressed: _create, icon: const Icon(Icons.add_card_outlined), tooltip: 'New practice card')]),
      body: PageBody(onRefresh: widget.money.refresh, maxWidth: 760, children: [
        if (c == null) G2Card(child: EmptyState(icon: Icons.credit_card, title: 'No cards yet',
            body: 'Create a practice card and try a tap: you will see exactly what a shop would get back.', action: 'Create a practice card', onAction: _create))
        else ...[
          SizedBox(height: 230, child: PageView.builder(controller: ctl, itemCount: cards.length, onPageChanged: (i) => setState(() => page = i),
              itemBuilder: (_, i) => Padding(padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 8), child: Center(child: CardArt(card: cards[i], index: i))))),
          if (cards.length > 1) Row(mainAxisAlignment: MainAxisAlignment.center, children: [
            for (var i = 0; i < cards.length; i++) AnimatedContainer(duration: motion(context, 200), margin: const EdgeInsets.all(3), width: i == page ? 18 : 7, height: 7,
                decoration: BoxDecoration(color: i == page ? cs.primary : cs.outlineVariant, borderRadius: BorderRadius.circular(9))),
          ]),
          const SizedBox(height: Gap.l),
          SizedBox(height: 56, child: FilledButton.icon(onPressed: c.locked ? null : () => showTryTap(context, widget.money, c),
              icon: const Icon(Icons.contactless), label: Text(c.locked ? 'Unlock to try a tap' : 'Try a tap'))),
          const SizedBox(height: Gap.m),
          G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.xs), child: Column(children: [
            SwitchListTile(contentPadding: EdgeInsets.zero, value: c.locked, onChanged: busy.contains(c.id) ? null : (v) => _lock(c, v),
                secondary: Icon(c.locked ? Icons.lock : Icons.lock_open_outlined, color: c.locked ? Level.block.ink(context) : null),
                title: const Text('Lock this card', style: TextStyle(fontWeight: FontWeight.w700)),
                subtitle: const Text('Lost it, or something feels wrong? Every tap is declined while it is locked.')),
            const Divider(height: 1),
            ListTile(contentPadding: EdgeInsets.zero, leading: const Icon(Icons.tune), title: const Text('Controls', style: TextStyle(fontWeight: FontWeight.w700)),
                subtitle: Text([
                  c.perTxnMax == null ? 'No per-purchase cap' : 'Up to ${moneyShort(c.perTxnMax)} a purchase',
                  if (c.monthlyMax != null) '${moneyShort(c.monthlyMax)} a month',
                  if (c.blockMcc.isNotEmpty) '${c.blockMcc.length} kind${c.blockMcc.length == 1 ? '' : 's'} of shop blocked',
                ].join(' · ')),
                trailing: const Icon(Icons.chevron_right), onTap: () async { if (await showCardControls(context, widget.money, c)) widget.money.refresh(); }),
          ])),
          const SizedBox(height: Gap.m),
          Text('Practice card: built on Guardian\'s sandbox issuer. When the card partner connects, real taps go through exactly the same check.',
              style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
        ],
      ]));
  }
}

/// Block lists by merchant category code (ISO 18245): the kinds of shop scammers send people to.
const kBlockable = {
  '5947': ('Gift card and novelty shops', Icons.redeem_outlined), '6051': ('Crypto and money orders', Icons.currency_bitcoin),
  '4829': ('Wire transfers', Icons.swap_horiz), '7995': ('Gambling', Icons.casino_outlined),
};

Future<bool> showCardControls(BuildContext context, MoneyModel money, CardInfo c) async {
  final per = TextEditingController(text: c.perTxnMax?.toString() ?? ''), month = TextEditingController(text: c.monthlyMax?.toString() ?? '');
  final block = {...c.blockMcc};
  final ok = await showModalBottomSheet<bool>(context: context, isScrollControlled: true, showDragHandle: true, builder: (s) => StatefulBuilder(builder: (s, set) =>
    SafeArea(child: SingleChildScrollView(padding: EdgeInsets.fromLTRB(Gap.xl, 0, Gap.xl, Gap.xl + MediaQuery.of(s).viewInsets.bottom), child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Text('Card controls', style: Theme.of(s).textTheme.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
      const SizedBox(height: Gap.l),
      TextField(controller: per, keyboardType: const TextInputType.numberWithOptions(decimal: true), decoration: const InputDecoration(labelText: 'Most for one purchase', prefixText: '\$ ')),
      const SizedBox(height: Gap.m),
      TextField(controller: month, keyboardType: const TextInputType.numberWithOptions(decimal: true), decoration: const InputDecoration(labelText: 'Most in a month', prefixText: '\$ ')),
      const SizedBox(height: Gap.m),
      Text('Never at these kinds of shop', style: Theme.of(s).textTheme.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
      for (final e in kBlockable.entries) CheckboxListTile(contentPadding: EdgeInsets.zero, value: block.contains(e.key), secondary: Icon(e.value.$2),
          title: Text(e.value.$1), onChanged: (v) => set(() => v == true ? block.add(e.key) : block.remove(e.key))),
      const SizedBox(height: Gap.m),
      FilledButton(onPressed: () => Navigator.pop(s, true), child: const Text('Save controls')),
    ])))));
  if (ok != true) return false;
  try {
    await money.api.cardControls(c.id, {
      'per_txn_max': num.tryParse(per.text.trim()), 'monthly_max': num.tryParse(month.text.trim()), 'block_mcc': block.toList(),
    });
    return true;
  } catch (e) { if (context.mounted) say(context, e.toString()); return false; }
}

// ------------------------------------------------------------------ Try a tap
const kTapPresets = [
  ('Corner Grocery', '5411', 42.18, 'groceries', Icons.shopping_basket_outlined),
  ('Main Street Diner', '5812', 28.50, 'dining', Icons.restaurant_outlined),
  ('Electronics store', '5732', 649.00, 'shopping', Icons.tv_outlined),
  ('Gift card kiosk', '5947', 500.00, 'gift_cards', Icons.redeem_outlined),
  ('Crypto ATM', '6051', 300.00, 'crypto', Icons.currency_bitcoin),
];

Future<void> showTryTap(BuildContext context, MoneyModel money, CardInfo card) => showModalBottomSheet(context: context, isScrollControlled: true, showDragHandle: true,
    builder: (_) => TryTapSheet(money: money, card: card));

class TryTapSheet extends StatefulWidget {
  final MoneyModel money; final CardInfo card;
  const TryTapSheet({super.key, required this.money, required this.card});
  @override
  State<TryTapSheet> createState() => _TryTapSheetState();
}

class _TryTapSheetState extends State<TryTapSheet> with SingleTickerProviderStateMixin {
  int preset = 0;
  late final amount = TextEditingController(text: kTapPresets[0].$3.toStringAsFixed(2));
  late final AnimationController anim = AnimationController(vsync: this, duration: const Duration(milliseconds: 1300));
  bool tapping = false; Purchase? result; String? err;

  @override
  void dispose() { anim.dispose(); amount.dispose(); super.dispose(); }

  Future<void> _tap() async {
    final p = kTapPresets[preset];
    final a = num.tryParse(amount.text.trim()) ?? p.$3;
    setState(() { tapping = true; result = null; err = null; });
    final show = reduceMotion(context) ? Future<void>.value() : anim.forward(from: 0).orCancel.catchError((_) {});
    try {
      final r = await widget.money.api.cardSimulate(widget.card.id, {'name': p.$1, 'mcc': p.$2}, a);
      await show;
      final approved = r['approved'] == true;
      result = Purchase.fromJson({'merchant': p.$1, 'amount': a, 'category': p.$4, 'channel': 'card',
          'decision': str(r['decision']).isNotEmpty && Level.parse(r['decision']) == null ? r['decision'] : (approved ? 'approved' : 'declined'), ...r});
      widget.money.refresh();
    } catch (e) { await show; err = e.toString(); }
    if (mounted) setState(() => tapping = false);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final r = result;
    final reqId = str(r?.raw['request_id']);
    return SafeArea(child: SingleChildScrollView(padding: EdgeInsets.fromLTRB(Gap.xl, 0, Gap.xl, Gap.xl + MediaQuery.of(context).viewInsets.bottom),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Text('Try a tap', style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
        Text('Pick a shop. Guardian answers the terminal the way it would for a real tap: approved, declined, or "approve it on your phone".', style: t.bodyMedium),
        const SizedBox(height: Gap.l),
        SizedBox(height: 132, child: AnimatedBuilder(animation: anim, builder: (context, _) => _TapStage(progress: tapping ? anim.value : (r == null ? 0 : 1), card: widget.card,
            result: r, colors: _art[0]))),
        const SizedBox(height: Gap.m),
        Wrap(spacing: Gap.s, runSpacing: Gap.s, children: [
          for (var i = 0; i < kTapPresets.length; i++) ChoiceChip(avatar: Icon(kTapPresets[i].$5, size: 18), label: Text(kTapPresets[i].$1), selected: preset == i,
              onSelected: tapping ? null : (_) => setState(() { preset = i; amount.text = kTapPresets[i].$3.toStringAsFixed(2); result = null; })),
        ]),
        const SizedBox(height: Gap.m),
        TextField(controller: amount, enabled: !tapping, keyboardType: const TextInputType.numberWithOptions(decimal: true), decoration: const InputDecoration(labelText: 'Amount', prefixText: '\$ ')),
        const SizedBox(height: Gap.l),
        SizedBox(height: 56, child: FilledButton.icon(onPressed: tapping ? null : _tap, icon: const Icon(Icons.contactless),
            label: Text(tapping ? 'Asking Guardian…' : r == null ? 'Tap the card' : 'Tap again'))),
        if (err != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(err!, style: TextStyle(color: Level.block.ink(context)))),
        AnimatedSwitcher(duration: motion(context, 400), transitionBuilder: (c, a) => ScaleTransition(scale: Tween(begin: .94, end: 1.0).animate(a), child: FadeTransition(opacity: a, child: c)),
          child: r == null ? const SizedBox.shrink() : Padding(key: ValueKey('${r.id}${r.amount}${r.merchant}'), padding: const EdgeInsets.only(top: Gap.l), child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            DecisionPanel(d: r, simulated: true),
            if ((r.level == Level.confirm) && reqId.isNotEmpty && !r.approved) Padding(padding: const EdgeInsets.only(top: Gap.m), child: OutlinedButton.icon(
                icon: const Icon(Icons.fingerprint), label: const Text('Approve on this phone, then tap again'),
                onPressed: () async {
                  final m = await widget.money.decide(context, Purchase.fromJson({...r.raw, 'id': reqId, 'merchant': r.merchant, 'amount': r.amount, 'level': 'confirm'}), true);
                  if (context.mounted && m != null) say(context, m);
                })),
            if (r.level == Level.family && !r.approved) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text('A verifier in your circle has been asked. Once they approve, tap again.', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
          ]))),
      ])));
  }
}

/// The little stage: the card glides to the terminal, waves pulse, the terminal lights in the decision's colour.
class _TapStage extends StatelessWidget {
  final double progress; final CardInfo card; final Purchase? result; final List<Color> colors;
  const _TapStage({required this.progress, required this.card, required this.result, required this.colors});
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final r = result;
    final l = r == null ? null : (r.level ?? (r.approved ? Level.auto : Level.block));
    final light = l?.accent ?? cs.outline;
    final glide = Curves.easeInOutCubic.transform((progress / .55).clamp(0, 1).toDouble());
    final wave = ((progress - .45) / .55).clamp(0, 1).toDouble();
    return LayoutBuilder(builder: (context, c) {
      final w = c.maxWidth;
      return Stack(clipBehavior: Clip.none, children: [
        // terminal
        Positioned(right: 8, top: 6, child: Container(width: 96, height: 120, decoration: BoxDecoration(color: cs.surfaceContainerHighest, borderRadius: BorderRadius.circular(18),
            border: Border.all(color: cs.outlineVariant)),
          child: Column(children: [
            const SizedBox(height: 10),
            AnimatedContainer(duration: motion(context, 250), width: 72, height: 40, decoration: BoxDecoration(color: (l == null ? cs.surface : light.withValues(alpha: .25)),
                borderRadius: BorderRadius.circular(8), border: Border.all(color: l == null ? cs.outlineVariant : light)),
                child: Center(child: l == null ? Icon(Icons.contactless_outlined, color: cs.onSurfaceVariant)
                    : Icon(r!.approved ? Icons.check : r.pending || l == Level.confirm || l == Level.family ? Icons.phone_iphone : Icons.close, color: l.ink(context)))),
            const SizedBox(height: 10),
            for (var row = 0; row < 2; row++) Row(mainAxisAlignment: MainAxisAlignment.center, children: [
              for (var k = 0; k < 3; k++) Container(margin: const EdgeInsets.all(2.5), width: 16, height: 9, decoration: BoxDecoration(color: cs.outlineVariant, borderRadius: BorderRadius.circular(3))),
            ]),
          ]))),
        // waves
        if (wave > 0 && wave < 1) for (var i = 0; i < 3; i++) Positioned(right: 56 - 40.0 * ((wave + i / 3) % 1), top: 26 - 20.0 * ((wave + i / 3) % 1),
            child: IgnorePointer(child: Opacity(opacity: (1 - (wave + i / 3) % 1) * .8, child: Container(width: 80 * ((wave + i / 3) % 1) + 10, height: 80 * ((wave + i / 3) % 1) + 10,
                decoration: BoxDecoration(shape: BoxShape.circle, border: Border.all(color: cs.primary, width: 2)))))),
        // card
        Positioned(left: 4 + (w - 230) * glide, top: 20 + 4 * glide, child: Transform.rotate(angle: -.12 + .12 * glide,
            child: SizedBox(width: 132, child: CardArt(card: card, index: 0)))),
      ]);
    });
  }
}
