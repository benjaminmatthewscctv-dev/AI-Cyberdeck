// Guardian 2 — Money: envelopes (rings and bars, tap for the category), approvals (waiting + history with the level
// and "why"), the sandbox cards with Try a tap, connected assistants, and "I'm about to buy".
import 'package:flutter/material.dart';
import '../api.dart';
import 'cards.dart';
import 'decision.dart';
import 'levels.dart';
import 'models.dart';
import 'money_model.dart';
import 'ui.dart';

const _months = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
String monthLabel(String m) {
  final d = DateTime.tryParse(m.length == 7 ? '$m-01' : m);
  return d == null ? (m.isEmpty ? _months[DateTime.now().month - 1] : m) : _months[d.month - 1];
}

class MoneyHub extends StatelessWidget {
  final MoneyModel money; final void Function(String route) open; final bool caregiver;
  const MoneyHub({super.key, required this.money, required this.open, this.caregiver = false});

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final api = money.api;
    if (!api.linked) {
      return SafeArea(child: PageBody(children: [
        const PageHeader('Money', subtitle: 'Approvals, budget, cards and assistants'),
        const SizedBox(height: Gap.l),
        G2Card(child: EmptyState(icon: Icons.link_off, title: 'Link this phone first', body: 'Money needs your Guardian at home: it checks every purchase before it happens.',
            action: 'Open Settings', onAction: () => open('settings'))),
      ]));
    }
    final b = money.budget;
    final loading = !money.loaded && money.loading;
    final left = <Widget>[
      if (money.pending.isNotEmpty) ...[
        G2Section('Waiting for a decision', action: 'All approvals', onAction: () => open('money.approvals')),
        for (final p in money.pending.take(3)) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: ApprovalCard(p: p, model: money)),
      ],
      G2Section('Envelopes${b != null && b.month.isNotEmpty ? ' · ${monthLabel(b.month)}' : ''}', action: 'See all', onAction: () => open('money.envelopes')),
      if (loading) Skeleton.card()
      else if (b == null || b.envelopes.isEmpty) G2Card(child: EmptyState(icon: Icons.savings_outlined, title: 'No envelopes yet',
          body: 'Give each kind of spending a monthly amount. Going over raises the level, so a surprise needs your OK.', action: 'Set up my budget', onAction: () => open('money.envelopes')))
      else TileGrid(min: 150, children: [for (final e in b.envelopes.take(6)) EnvelopeTile(e: e, onTap: () => open('money.envelope:${e.category}'))]),

      G2Section('Recent purchases', action: money.history.isEmpty ? null : 'History', onAction: () => open('money.approvals')),
      if (loading) Skeleton.card()
      else if (money.history.isEmpty) const G2Card(child: EmptyState(icon: Icons.receipt_long_outlined, title: 'No purchases yet',
          body: 'Every purchase Guardian checks shows here with its level and the reason.'))
      else G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.m, vertical: Gap.s), child: Column(children: [
        for (final p in money.history.take(5)) PurchaseRow(p: p, model: money),
      ])),
    ];
    final right = <Widget>[
      G2Section('Cards', action: money.cards.isEmpty ? null : 'Manage', onAction: () => open('money.cards')),
      if (loading) const Skeleton(height: 190, radius: 22)
      else if (money.cards.isEmpty) G2Card(child: EmptyState(icon: Icons.credit_card, title: 'Try a Guardian card',
          body: 'A practice card shows how every tap is checked before it is approved. No real money moves.',
          action: 'Create a practice card', onAction: () => open('money.cards')))
      else Semantics(button: true, label: 'Your practice card. Open cards', child: GestureDetector(onTap: () => open('money.cards'), child: CardArt(card: money.cards.first, index: 0))),
      if (money.cards.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.m), child: OutlinedButton.icon(onPressed: () => open('money.cards'),
          icon: const Icon(Icons.contactless_outlined), label: const Text('Try a tap'))),

      G2Section('Assistants', action: money.agents.isEmpty ? null : 'Manage', onAction: () => open('money.agents')),
      G2Card(onTap: () => open('money.agents'), child: Row(children: [
        IconTile(Icons.smart_toy_outlined, color: cs.tertiary),
        const SizedBox(width: Gap.m),
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(money.agents.isEmpty ? 'Connect an assistant' : '${money.agents.length} assistant${money.agents.length == 1 ? '' : 's'} connected',
              style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
          Text(money.agents.isEmpty ? 'Let an AI assistant shop for you inside limits you set. Every purchase still asks Guardian first.'
              : money.agents.map((a) => a.name).take(3).join(', '), style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
        ])),
        const Icon(Icons.chevron_right),
      ])),

      if (money.insights.isNotEmpty) ...[
        const G2Section('Guardian noticed'),
        G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          for (final i in money.insights.take(4)) Padding(padding: const EdgeInsets.symmetric(vertical: 6), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Icon(Icons.auto_awesome_outlined, size: 18, color: cs.primary), const SizedBox(width: 10),
            Expanded(child: Text(i, style: t.bodyLarge)),
          ])),
        ])),
      ],
      const G2Section('Your limits'),
      G2Card(onTap: () => open('explore.levels'), child: Row(children: [
        IconTile(Icons.tune, color: Level.confirm.ink(context)), const SizedBox(width: Gap.m),
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('How approvals work', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
          Text(money.policy == null ? 'Five levels, from approved quietly to blocked.'
              : 'Quiet under ${moneyShort(money.policy!.autoUnder)} · your OK over ${moneyShort(money.policy!.confirmOver)} · family over ${moneyShort(money.policy!.familyOver)}',
              style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
        ])),
        const Icon(Icons.chevron_right),
      ])),
    ];

    return SafeArea(child: PageBody(onRefresh: money.refresh, children: [
      PageHeader('Money', subtitle: b == null || b.limit <= 0 ? 'Every purchase is checked before it happens'
          : '${moneyShort(b.spent)} of ${moneyShort(b.limit)} spent in ${monthLabel(b.month)}'),
      if (b != null && b.limit > 0) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Bar(value: b.limit == 0 ? 0 : (b.spent / b.limit).toDouble(),
          color: b.spent > b.limit ? Level.confirm.accent : cs.primary, height: 8)),
      const SizedBox(height: Gap.l),
      Builder(builder: (context) {
        final buy = FilledButton.icon(onPressed: () => open('money.buy'), icon: const Icon(Icons.shopping_cart_checkout), label: const Text("I'm about to buy"));
        final approvals = OutlinedButton.icon(onPressed: () => open('money.approvals'), icon: const Icon(Icons.fact_check_outlined),
            label: Text(money.pending.isEmpty ? 'Approvals' : 'Approvals (${money.pending.length})'));
        return largeText(context)
            ? Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [buy, const SizedBox(height: Gap.s), approvals])
            : Row(children: [Expanded(child: buy), const SizedBox(width: Gap.m), Expanded(child: approvals)]);
      }),
      if (money.error != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(child: ErrorNote(money.error, padding: EdgeInsets.zero, onRetry: money.refresh))),
      TwoPane(left: left, right: right),
    ]));
  }
}

/// One envelope as a tile with a ring.
class EnvelopeTile extends StatelessWidget {
  final Envelope e; final VoidCallback? onTap;
  const EnvelopeTile({super.key, required this.e, this.onTap});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final l = e.hint;
    final color = l == Level.auto ? cs.primary : l.accent;
    return G2Card(onTap: onTap, padding: const EdgeInsets.all(Gap.l), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Wrap(alignment: WrapAlignment.spaceBetween, spacing: Gap.s, runSpacing: Gap.xs, children: [
        Ring(value: e.ratio, color: color, size: 56, stroke: 6, center: Icon(categoryIcon(e.category), size: 22, color: color)),
        if (e.ratio >= .8) LevelBadge(l, compact: true),
      ]),
      const SizedBox(height: Gap.m),
      Text(categoryName(e.category), style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800), maxLines: 1, overflow: TextOverflow.ellipsis),
      Text(e.remaining < 0 ? '${moneyShort(-e.remaining)} over' : '${moneyShort(e.remaining)} left', style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w700,
          color: e.ratio >= .8 ? l.ink(context) : null)),
      Text('of ${moneyShort(e.limit)}', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
    ]));
  }
}

// ------------------------------------------------------------------ all envelopes
class EnvelopesScreen extends StatefulWidget {
  final MoneyModel money; final void Function(String route) open;
  const EnvelopesScreen({super.key, required this.money, required this.open});
  @override
  State<EnvelopesScreen> createState() => _EnvelopesScreenState();
}

class _EnvelopesScreenState extends State<EnvelopesScreen> {
  bool suggesting = false;
  @override
  void initState() { super.initState(); widget.money.addListener(_c); }
  @override
  void dispose() { widget.money.removeListener(_c); super.dispose(); }
  void _c() { if (mounted) setState(() {}); }

  Future<void> _suggest() async {
    setState(() => suggesting = true);
    try {
      final r = await widget.money.api.budgetSuggest();
      final rows = listIn(r, ['envelopes', 'suggestions', 'items']);
      if (!mounted) return;
      if (rows.isEmpty) { say(context, 'Not enough spending yet to suggest a budget. Try again after a few weeks.'); }
      else { await showSuggestedEnvelopes(context, widget.money.api, rows); await widget.money.refresh(); }
    } catch (e) { if (mounted) say(context, plainError(e)); }
    if (mounted) setState(() => suggesting = false);
  }

  @override
  Widget build(BuildContext context) {
    final b = widget.money.budget;
    return Scaffold(
      appBar: AppBar(title: const Text('Envelopes')),
      floatingActionButton: FloatingActionButton.extended(onPressed: () async {
        if (await editEnvelope(context, widget.money.api) && mounted) widget.money.refresh();
      }, icon: const Icon(Icons.add), label: const Text('Add envelope')),
      body: PageBody(onRefresh: widget.money.refresh, maxWidth: 820, children: [
        G2Card(child: Row(children: [
          IconTile(Icons.auto_awesome, color: Theme.of(context).colorScheme.primary), const SizedBox(width: Gap.m),
          Expanded(child: Text('Guardian can suggest monthly amounts from what you spent in the last three months. You accept each one.',
              style: Theme.of(context).textTheme.bodyLarge)),
        ])),
        const SizedBox(height: Gap.s),
        FilledButton.tonalIcon(onPressed: suggesting ? null : _suggest, icon: const Icon(Icons.auto_awesome_outlined), label: Text(suggesting ? 'Thinking…' : 'Suggest my budget')),
        const SizedBox(height: Gap.m),
        if (b == null || b.envelopes.isEmpty) const G2Card(child: EmptyState(icon: Icons.savings_outlined, title: 'No envelopes yet', body: 'Add one, or let Guardian suggest them.'))
        else for (final e in b.envelopes) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: _EnvelopeLine(e: e, onTap: () => widget.open('money.envelope:${e.category}'))),
        const SizedBox(height: 72),
      ]));
  }
}

class _EnvelopeLine extends StatelessWidget {
  final Envelope e; final VoidCallback onTap;
  const _EnvelopeLine({required this.e, required this.onTap});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final l = e.hint; final color = l == Level.auto ? cs.primary : l.accent;
    return G2Card(onTap: onTap, child: Row(children: [
      Ring(value: e.ratio, color: color, size: 52, stroke: 6, center: Icon(categoryIcon(e.category), size: 20, color: color)),
      const SizedBox(width: Gap.l),
      Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Expanded(child: Text(categoryName(e.category), style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800))),
          Text('${moneyShort(e.spent)} / ${moneyShort(e.limit)}', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
        ]),
        const SizedBox(height: 6),
        Bar(value: e.ratio, color: color, height: 8),
        const SizedBox(height: 4),
        Text([e.remaining < 0 ? '${moneyShort(-e.remaining)} over' : '${moneyShort(e.remaining)} left',
              if (e.projected > 0) 'on track for ${moneyShort(e.projected)}', if (e.rollover) 'rolls over'].join(' · '),
            style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
      ])),
    ]));
  }
}

/// Add or change one envelope. Returns true when saved.
Future<bool> editEnvelope(BuildContext context, Api api, {String? category, num? limit, bool rollover = false}) async {
  var cat = category ?? 'groceries';
  var roll = rollover;
  final c = TextEditingController(text: limit == null ? '' : limit.toStringAsFixed(limit % 1 == 0 ? 0 : 2));
  final ok = await showDialog<bool>(context: context, builder: (d) => StatefulBuilder(builder: (d, set) => AlertDialog(
    title: Text(category == null ? 'Add an envelope' : 'Change the ${categoryName(category)} limit'),
    content: SingleChildScrollView(child: Column(mainAxisSize: MainAxisSize.min, children: [
      if (category == null) DropdownButtonFormField<String>(initialValue: cat, isExpanded: true, decoration: const InputDecoration(labelText: 'Kind of spending'),
          items: [for (final e in kCategories.entries) DropdownMenuItem(value: e.key, child: Row(children: [Icon(e.value.$2, size: 20), const SizedBox(width: 10), Text(e.value.$1)]))],
          onChanged: (v) => set(() => cat = v ?? cat)),
      const SizedBox(height: Gap.m),
      TextField(controller: c, autofocus: category != null, keyboardType: const TextInputType.numberWithOptions(decimal: true),
          decoration: const InputDecoration(labelText: 'Each month', prefixText: '\$ ')),
      SwitchListTile(contentPadding: EdgeInsets.zero, value: roll, onChanged: (v) => set(() => roll = v),
          title: const Text('Roll over what is left'), subtitle: const Text('Unspent money carries into next month')),
    ])),
    actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
              FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Save'))])));
  final v = num.tryParse(c.text.trim());
  if (ok != true || v == null || v < 0) return false;
  try { await api.setBudget(cat, v, rollover: roll); return true; }
  catch (e) { if (context.mounted) say(context, plainError(e)); return false; }
}

/// The advisor's proposed envelopes: the member ticks the ones to keep.
Future<void> showSuggestedEnvelopes(BuildContext context, Api api, List<Map<String, dynamic>> rows) async {
  final picked = <int>{for (var i = 0; i < rows.length; i++) i};
  await showModalBottomSheet(context: context, isScrollControlled: true, showDragHandle: true, builder: (c) => StatefulBuilder(builder: (c, set) {
    final t = Theme.of(c).textTheme;
    return SafeArea(child: SingleChildScrollView(padding: const EdgeInsets.fromLTRB(Gap.xl, 0, Gap.xl, Gap.xl), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text('Suggested budget', style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
      Text('From your last 90 days. Untick anything you do not want.', style: t.bodyMedium),
      const SizedBox(height: Gap.m),
      for (var i = 0; i < rows.length; i++) CheckboxListTile(contentPadding: EdgeInsets.zero, value: picked.contains(i),
          onChanged: (v) => set(() => v == true ? picked.add(i) : picked.remove(i)),
          secondary: Icon(categoryIcon(str(rows[i]['category']))),
          title: Text('${categoryName(str(rows[i]['category']))} · ${moneyShort(numOf(rows[i]['limit'] ?? rows[i]['amount']))} a month', style: const TextStyle(fontWeight: FontWeight.w700)),
          subtitle: str(rows[i]['why'] ?? rows[i]['reason']).isEmpty ? null : Text(str(rows[i]['why'] ?? rows[i]['reason']))),
      const SizedBox(height: Gap.m),
      SizedBox(width: double.infinity, child: FilledButton(onPressed: () async {
        for (final i in picked) {
          final cat = str(rows[i]['category']); final lim = numOf(rows[i]['limit'] ?? rows[i]['amount']);
          if (cat.isEmpty || lim == null) continue;
          try { await api.setBudget(cat, lim); } catch (_) {}
        }
        if (c.mounted) Navigator.pop(c);
      }, child: Text('Keep ${picked.length} envelope${picked.length == 1 ? '' : 's'}'))),
    ])));
  }));
}

// ------------------------------------------------------------------ one category
class EnvelopeDetailScreen extends StatefulWidget {
  final MoneyModel money; final String category;
  const EnvelopeDetailScreen({super.key, required this.money, required this.category});
  @override
  State<EnvelopeDetailScreen> createState() => _EnvelopeDetailScreenState();
}

class _EnvelopeDetailScreenState extends State<EnvelopeDetailScreen> {
  @override
  void initState() { super.initState(); widget.money.addListener(_c); }
  @override
  void dispose() { widget.money.removeListener(_c); super.dispose(); }
  void _c() { if (mounted) setState(() {}); }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final m = widget.money; final c = widget.category;
    final e = m.budget?.of(c);
    final rows = m.history.where((p) => p.category == c).toList();
    final l = e?.hint ?? Level.auto;
    final color = l == Level.auto ? cs.primary : l.accent;
    final today = DateTime.now();
    final daysIn = DateTime(today.year, today.month + 1, 0).day;
    return Scaffold(
      appBar: AppBar(title: Text(categoryName(c))),
      body: PageBody(onRefresh: m.refresh, maxWidth: 820, children: [
        G2Card(child: Column(children: [
          Ring(value: e?.ratio ?? 0, color: color, size: 168, stroke: 14, center: Column(mainAxisSize: MainAxisSize.min, children: [
            Icon(categoryIcon(c), color: color, size: 28),
            Text(e == null ? '—' : e.remaining < 0 ? moneyShort(-e.remaining) : moneyShort(e.remaining),
                style: t.headlineMedium?.copyWith(fontWeight: FontWeight.w800)),
            Text(e == null ? 'no envelope' : e.remaining < 0 ? 'over' : 'left', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
          ])),
          const SizedBox(height: Gap.l),
          if (e != null) Wrap(alignment: WrapAlignment.center, spacing: Gap.xl, runSpacing: Gap.s, children: [
            _Fig('Spent', moneyShort(e.spent)), _Fig('Limit', moneyShort(e.limit)),
            if (e.projected > 0) _Fig('Month end', moneyShort(e.projected)),
            _Fig('Days left', '${daysIn - today.day}'),
          ]),
          if (e != null && e.ratio >= .8) Padding(padding: const EdgeInsets.only(top: Gap.l), child: Row(children: [
            LevelBadge(l), const SizedBox(width: Gap.s),
            Expanded(child: Text(e.ratio > 1 ? 'Over the envelope: new purchases here wait for your OK.' : 'Nearly used: you will be told about each purchase here.', style: t.bodyMedium)),
          ])),
          const SizedBox(height: Gap.l),
          SizedBox(width: double.infinity, child: FilledButton.tonalIcon(icon: const Icon(Icons.edit_outlined), label: Text(e == null ? 'Create this envelope' : 'Change limit'),
              onPressed: () async { if (await editEnvelope(context, m.api, category: c, limit: e?.limit, rollover: e?.rollover ?? false)) m.refresh(); })),
        ])),
        const G2Section('Purchases this month'),
        if (rows.isEmpty) const G2Card(child: EmptyState(icon: Icons.receipt_long_outlined, title: 'Nothing here yet'))
        else G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.m, vertical: Gap.s), child: Column(children: [for (final p in rows) PurchaseRow(p: p, model: m)])),
      ]));
  }
}

class _Fig extends StatelessWidget {
  final String label, value;
  const _Fig(this.label, this.value);
  @override
  Widget build(BuildContext context) => Column(children: [
    Text(value, style: Theme.of(context).textTheme.titleLarge?.copyWith(fontWeight: FontWeight.w800)),
    Text(label, style: Theme.of(context).textTheme.bodySmall?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant)),
  ]);
}

// ------------------------------------------------------------------ approvals
class ApprovalsScreen extends StatefulWidget {
  final MoneyModel money; final int initialTab;
  const ApprovalsScreen({super.key, required this.money, this.initialTab = 0});
  @override
  State<ApprovalsScreen> createState() => _ApprovalsScreenState();
}

class _ApprovalsScreenState extends State<ApprovalsScreen> {
  Level? filter;
  @override
  void initState() { super.initState(); widget.money.addListener(_c); }
  @override
  void dispose() { widget.money.removeListener(_c); super.dispose(); }
  void _c() { if (mounted) setState(() {}); }

  @override
  Widget build(BuildContext context) {
    final m = widget.money;
    final hist = m.history.where((p) => filter == null || p.level == filter).toList();
    return DefaultTabController(length: 2, initialIndex: widget.initialTab, child: Scaffold(
      appBar: AppBar(title: const Text('Approvals'), bottom: TabBar(tabs: [Tab(text: 'Waiting (${m.pending.length})'), const Tab(text: 'History')])),
      body: TabBarView(children: [
        PageBody(onRefresh: m.refresh, maxWidth: 820, children: [
          if (m.pending.isEmpty) const G2Card(child: EmptyState(icon: Icons.task_alt, title: 'Nothing is waiting',
              body: 'When a purchase needs your OK or the family\'s, it waits here. Requests expire on their own: 30 minutes at a till, a day online.'))
          else for (final p in m.pending) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: ApprovalCard(p: p, model: m)),
        ]),
        PageBody(onRefresh: m.refresh, maxWidth: 820, children: [
          SingleChildScrollView(scrollDirection: Axis.horizontal, child: Row(children: [
            ChoiceChip(label: const Text('All'), selected: filter == null, onSelected: (_) => setState(() => filter = null)),
            for (final l in Level.values) Padding(padding: const EdgeInsets.only(left: Gap.s), child: ChoiceChip(
                avatar: Icon(l.icon, size: 16, color: l.ink(context)), label: Text('${l.code} ${l.short}'), selected: filter == l,
                onSelected: (_) => setState(() => filter = filter == l ? null : l))),
          ])),
          const SizedBox(height: Gap.m),
          if (hist.isEmpty) const G2Card(child: EmptyState(icon: Icons.receipt_long_outlined, title: 'No purchases to show'))
          else G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.m, vertical: Gap.s), child: Column(children: [for (final p in hist) PurchaseRow(p: p, model: m)])),
          const SizedBox(height: Gap.s),
          Text('Tap any purchase to see why it got its level.', textAlign: TextAlign.center, style: Theme.of(context).textTheme.bodySmall),
        ]),
      ])));
  }
}

// ------------------------------------------------------------------ I'm about to buy
Future<void> showAboutToBuy(BuildContext context, MoneyModel money) => showModalBottomSheet(context: context, isScrollControlled: true, showDragHandle: true,
    builder: (_) => AboutToBuySheet(money: money));

class AboutToBuySheet extends StatefulWidget {
  final MoneyModel money;
  const AboutToBuySheet({super.key, required this.money});
  @override
  State<AboutToBuySheet> createState() => _AboutToBuySheetState();
}

class _AboutToBuySheetState extends State<AboutToBuySheet> {
  final merchant = TextEditingController(), amount = TextEditingController(), note = TextEditingController();
  String category = 'shopping';
  bool busy = false; Purchase? result; String? err;

  @override
  void dispose() { merchant.dispose(); amount.dispose(); note.dispose(); super.dispose(); }

  Future<void> _ask() async {
    final a = num.tryParse(amount.text.replaceAll(RegExp(r'[^0-9.]'), ''));
    final name = merchant.text.trim();
    if (name.isEmpty || a == null || a <= 0) { setState(() => err = 'Enter the shop and the amount.'); return; }
    setState(() { busy = true; err = null; result = null; });
    final looksDomain = RegExp(r'^[a-z0-9-]+(\.[a-z0-9-]+)+$', caseSensitive: false).hasMatch(name);
    final item = (name: note.text.trim().isEmpty ? categoryName(category) : note.text.trim(), qty: 1, price: a);
    try {
      final r = await widget.money.api.purchaseRequest({
        'actor': {'kind': 'human', 'name': 'me'},
        'merchant': {'name': name, if (looksDomain) 'domain': name.toLowerCase()},
        'amount': a, 'currency': 'USD', 'channel': 'app', 'category': category,
        'items': [{'name': item.name, 'qty': 1, 'price': a, 'category': category}],
        'cart_hash': cartHash(merchant: name, items: [item], total: a),
        if (note.text.trim().isNotEmpty) 'note': note.text.trim(),
      });
      result = Purchase.fromJson({'merchant': name, 'amount': a, 'category': category, ...r});
      widget.money.refresh();
    } catch (e) { err = plainError(e); }
    if (mounted) setState(() => busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final r = result;
    return SafeArea(child: SingleChildScrollView(padding: EdgeInsets.fromLTRB(Gap.xl, 0, Gap.xl, Gap.xl + MediaQuery.of(context).viewInsets.bottom),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Text("I'm about to buy", style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
        Text('Ask Guardian first. You get the level and the reason, and anything big waits for the right OK.', style: t.bodyMedium),
        const SizedBox(height: Gap.l),
        TextField(controller: merchant, textCapitalization: TextCapitalization.words, decoration: const InputDecoration(labelText: 'Where (shop or website)', prefixIcon: Icon(Icons.storefront_outlined))),
        const SizedBox(height: Gap.m),
        TextField(controller: amount, keyboardType: const TextInputType.numberWithOptions(decimal: true), decoration: const InputDecoration(labelText: 'How much', prefixText: '\$ ')),
        const SizedBox(height: Gap.m),
        DropdownButtonFormField<String>(initialValue: category, isExpanded: true, decoration: const InputDecoration(labelText: 'What kind'),
            items: [for (final e in kCategories.entries) DropdownMenuItem(value: e.key, child: Row(children: [Icon(e.value.$2, size: 20), const SizedBox(width: 10), Text(e.value.$1)]))],
            onChanged: (v) => setState(() => category = v ?? category)),
        const SizedBox(height: Gap.m),
        TextField(controller: note, decoration: const InputDecoration(labelText: 'What is it? (optional)')),
        const SizedBox(height: Gap.l),
        FilledButton.icon(onPressed: busy ? null : _ask, icon: const Icon(Icons.shield_outlined), label: Text(busy ? 'Checking…' : 'Check with Guardian')),
        if (err != null) ErrorNote(err),
        AnimatedSwitcher(duration: motion(context, 350), transitionBuilder: (c, a) => FadeTransition(opacity: a, child: SizeTransition(sizeFactor: a, child: c)),
          child: r == null ? const SizedBox.shrink() : Padding(key: ValueKey(r.id), padding: const EdgeInsets.only(top: Gap.l), child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            DecisionPanel(d: r),
            if (r.pending && r.level == Level.confirm && r.id.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.m), child: FilledButton.icon(
                icon: const Icon(Icons.fingerprint), label: const Text('Approve it now'),
                onPressed: () async { final m = await widget.money.decide(context, r, true); if (context.mounted && m != null) { say(context, m); Navigator.pop(context); } })),
            if (r.pending && r.level == Level.family) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text('Your circle has been asked. You will see their answer in Money.', style: t.bodyMedium)),
            if (r.approved) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text('Go ahead. Guardian will recognise this purchase for the next 15 minutes.', style: t.bodyMedium)),
          ]))),
      ])));
  }
}
