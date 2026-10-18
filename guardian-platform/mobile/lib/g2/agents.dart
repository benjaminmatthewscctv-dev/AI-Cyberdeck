// Guardian 2 — assistants (CONTRACT-PART4.md agents.py + the MCP server). An AI assistant that shops for the member
// gets its own token and limits; every purchase it tries goes through the same check (at least L1, a new shop L2,
// gift cards / crypto / wires blocked unless allowed). The token is shown once, here, with the config to paste.
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'levels.dart';
import 'models.dart';
import 'money_model.dart';
import 'ui.dart';

/// The desktop-app config (stdio shim tools/guardian_mcp_stdio.py) and the direct HTTP config, ready to paste.
String mcpStdioSnippet(String server, String token) => const JsonEncoder.withIndent('  ').convert({
  'mcpServers': {'guardian': {'command': 'python', 'args': ['guardian_mcp_stdio.py'], 'env': {'GUARDIAN_URL': server, 'GUARDIAN_AGENT_TOKEN': token}}},
});
String mcpHttpSnippet(String server, String token) => const JsonEncoder.withIndent('  ').convert({
  'mcpServers': {'guardian': {'type': 'http', 'url': '$server/mcp', 'headers': {'Authorization': 'Bearer $token'}}},
});

class AgentsScreen extends StatefulWidget {
  final MoneyModel money;
  const AgentsScreen({super.key, required this.money});
  @override
  State<AgentsScreen> createState() => _AgentsScreenState();
}

class _AgentsScreenState extends State<AgentsScreen> {
  @override
  void initState() { super.initState(); widget.money.addListener(_c); }
  @override
  void dispose() { widget.money.removeListener(_c); super.dispose(); }
  void _c() { if (mounted) setState(() {}); }

  Future<void> _revoke(AgentInfo a) async {
    final ok = await showDialog<bool>(context: context, builder: (d) => AlertDialog(
      title: Text('Disconnect ${a.name}?'),
      content: const Text('Its token stops working at once. It can no longer ask Guardian to approve anything.'),
      actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
                FilledButton(style: FilledButton.styleFrom(backgroundColor: Level.block.ink(context)), onPressed: () => Navigator.pop(d, true), child: const Text('Disconnect'))]));
    if (ok != true) return;
    try { await widget.money.api.revokeAgent(a.id); await widget.money.refresh(); if (mounted) say(context, '${a.name} disconnected'); }
    catch (e) { if (mounted) say(context, e.toString()); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final list = widget.money.agents;
    return Scaffold(
      appBar: AppBar(title: const Text('Assistants')),
      floatingActionButton: FloatingActionButton.extended(onPressed: () => push(context, ConnectAssistantScreen(money: widget.money)),
          icon: const Icon(Icons.add_link), label: const Text('Connect an assistant')),
      body: PageBody(onRefresh: widget.money.refresh, maxWidth: 820, children: [
        G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [IconTile(Icons.smart_toy_outlined, color: cs.tertiary), const SizedBox(width: Gap.m),
            Expanded(child: Text('Assistants that buy for you', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)))]),
          const SizedBox(height: Gap.s),
          Text('An AI assistant can ask Guardian before it pays. You set what it may spend and where. A shop it has not used before waits for your OK; '
              'gift cards, crypto and wires are blocked unless you allow them.', style: t.bodyMedium),
        ])),
        const G2Section('Connected'),
        if (list.isEmpty) const G2Card(child: EmptyState(icon: Icons.link_off, title: 'No assistants connected', body: 'Connect one to give it its own token and limits.'))
        else for (final a in list) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            IconTile(Icons.smart_toy_outlined, color: cs.tertiary, size: 40), const SizedBox(width: Gap.m),
            Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(a.name, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
              Text([if (a.lastUsed != null) 'last asked ${agoOf(a.lastUsed)}' else 'not used yet', if (a.spentToday > 0) '${moneyShort(a.spentToday)} today'].join(' · '),
                  style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
            ])),
            IconButton(tooltip: 'Disconnect', onPressed: () => _revoke(a), icon: const Icon(Icons.link_off)),
          ]),
          const SizedBox(height: Gap.m),
          Wrap(spacing: Gap.s, runSpacing: Gap.s, children: [
            _Limit(Icons.payments_outlined, a.perPurchaseMax == null ? 'Any amount per purchase' : 'Up to ${moneyShort(a.perPurchaseMax)} each'),
            _Limit(Icons.today_outlined, a.dailyMax == null ? 'No daily cap' : '${moneyShort(a.dailyMax)} a day'),
            _Limit(Icons.category_outlined, a.categories.isEmpty ? 'Any ordinary category' : a.categories.map(categoryName).join(', ')),
            if (a.confirmNew) const _Limit(Icons.fingerprint, 'New shops need your OK'),
          ]),
          Align(alignment: Alignment.centerRight, child: TextButton.icon(onPressed: () => push(context, ConnectAssistantScreen(money: widget.money, editing: a)),
              icon: const Icon(Icons.tune), label: const Text('Change limits'))),
        ]))),
        const SizedBox(height: 72),
      ]));
  }
}

class _Limit extends StatelessWidget {
  final IconData icon; final String text;
  const _Limit(this.icon, this.text);
  @override
  Widget build(BuildContext context) => Container(padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
      decoration: BoxDecoration(color: Theme.of(context).colorScheme.surfaceContainerHighest, borderRadius: BorderRadius.circular(10)),
      child: Row(mainAxisSize: MainAxisSize.min, children: [Icon(icon, size: 16), const SizedBox(width: 6), Flexible(child: Text(text, style: const TextStyle(fontWeight: FontWeight.w600)))]));
}

/// Connect an assistant (or change one's limits): name and limits, then the token shown once with the snippet to copy.
class ConnectAssistantScreen extends StatefulWidget {
  final MoneyModel money; final AgentInfo? editing;
  const ConnectAssistantScreen({super.key, required this.money, this.editing});
  @override
  State<ConnectAssistantScreen> createState() => _ConnectAssistantScreenState();
}

class _ConnectAssistantScreenState extends State<ConnectAssistantScreen> {
  late final name = TextEditingController(text: widget.editing?.name ?? '');
  late final per = TextEditingController(text: (widget.editing?.perPurchaseMax ?? 50).toString());
  late final daily = TextEditingController(text: (widget.editing?.dailyMax ?? 100).toString());
  late final Set<String> cats = {...?widget.editing?.categories, if (widget.editing == null) ...['groceries', 'shopping', 'subscriptions']};
  late bool confirmNew = widget.editing?.confirmNew ?? true;
  bool busy = false, http = false; String? err;
  Map<String, dynamic>? created;

  Map<String, dynamic> get _limits => {
    'per_purchase_max': num.tryParse(per.text.trim()), 'daily_max': num.tryParse(daily.text.trim()),
    'allowed_categories': cats.toList(), 'allowed_merchants': widget.editing?.merchants ?? <String>[], 'require_confirm_new_merchant': confirmNew,
  };

  Future<void> _save() async {
    if (widget.editing == null && name.text.trim().isEmpty) { setState(() => err = 'Give the assistant a name you will recognise.'); return; }
    setState(() { busy = true; err = null; });
    try {
      if (widget.editing != null) {
        await widget.money.api.agentLimits(widget.editing!.id, _limits);
        await widget.money.refresh();
        if (mounted) { say(context, 'Limits saved'); Navigator.pop(context); }
        return;
      }
      created = await widget.money.api.createAgent(name.text.trim(), _limits);
      widget.money.refresh();
    } catch (e) { err = e.toString(); }
    if (mounted) setState(() => busy = false);
  }

  void _copy(String text, String what) { Clipboard.setData(ClipboardData(text: text)); say(context, '$what copied'); }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final token = str(created?['token']);
    final server = widget.money.api.server;
    return Scaffold(
      appBar: AppBar(title: Text(widget.editing != null ? 'Limits for ${widget.editing!.name}' : created == null ? 'Connect an assistant' : 'Assistant connected')),
      body: PageBody(maxWidth: 760, children: [
        if (created == null) ...[
          if (widget.editing == null) ...[
            Text('1. Name it', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
            const SizedBox(height: Gap.s),
            TextField(controller: name, textCapitalization: TextCapitalization.words, decoration: const InputDecoration(labelText: 'Assistant name', hintText: 'Shopping helper')),
            const SizedBox(height: Gap.xl),
          ],
          Text(widget.editing == null ? '2. Set its limits' : 'Its limits', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
          const SizedBox(height: Gap.s),
          Row(children: [
            Expanded(child: TextField(controller: per, keyboardType: const TextInputType.numberWithOptions(decimal: true), decoration: const InputDecoration(labelText: 'Most per purchase', prefixText: '\$ '))),
            const SizedBox(width: Gap.m),
            Expanded(child: TextField(controller: daily, keyboardType: const TextInputType.numberWithOptions(decimal: true), decoration: const InputDecoration(labelText: 'Most per day', prefixText: '\$ '))),
          ]),
          const SizedBox(height: Gap.l),
          Text('Where it may shop', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
          const SizedBox(height: Gap.s),
          Wrap(spacing: Gap.s, runSpacing: Gap.s, children: [
            for (final e in kCategories.entries.where((e) => !kRiskyCategories.contains(e.key) && e.key != 'other'))
              FilterChip(avatar: Icon(e.value.$2, size: 18), label: Text(e.value.$1), selected: cats.contains(e.key),
                  onSelected: (v) => setState(() => v ? cats.add(e.key) : cats.remove(e.key))),
          ]),
          const SizedBox(height: Gap.s),
          SwitchListTile(contentPadding: EdgeInsets.zero, value: confirmNew, onChanged: (v) => setState(() => confirmNew = v),
              title: const Text('Ask me before a new shop', style: TextStyle(fontWeight: FontWeight.w700)),
              subtitle: const Text('Recommended. The first purchase at any shop waits for your fingerprint OK.')),
          Container(padding: const EdgeInsets.all(Gap.m), decoration: BoxDecoration(color: Level.block.wash(context), borderRadius: BorderRadius.circular(14)),
              child: Row(children: [Icon(Icons.block, color: Level.block.ink(context)), const SizedBox(width: Gap.m),
                Expanded(child: Text('Gift cards, crypto and money transfers are always blocked for assistants.', style: t.bodyMedium))])),
          const SizedBox(height: Gap.xl),
          FilledButton.icon(onPressed: busy ? null : _save, icon: Icon(widget.editing == null ? Icons.key_outlined : Icons.save_outlined),
              label: Text(busy ? 'One moment…' : widget.editing == null ? 'Create its token' : 'Save limits')),
          if (err != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(err!, style: TextStyle(color: Level.block.ink(context)))),
        ] else ...[
          G2Card(color: Level.auto.wash(context), border: Level.auto.accent, child: Row(children: [
            Icon(Icons.check_circle, color: Level.auto.ink(context), size: 30), const SizedBox(width: Gap.m),
            Expanded(child: Text('${name.text.trim()} can now ask Guardian before it buys. Copy its token now: it is shown only once.', style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w600))),
          ])),
          const G2Section('Its token'),
          G2Card(child: Row(children: [
            Expanded(child: SelectableText(token.isEmpty ? '(the node did not return a token)' : token, style: t.titleMedium?.copyWith(fontFamily: 'monospace', fontWeight: FontWeight.w700))),
            IconButton.filledTonal(onPressed: token.isEmpty ? null : () => _copy(token, 'Token'), icon: const Icon(Icons.copy), tooltip: 'Copy token'),
          ])),
          const G2Section('Add Guardian to the assistant'),
          SegmentedButton<bool>(segments: const [ButtonSegment(value: false, label: Text('Desktop app')), ButtonSegment(value: true, label: Text('HTTP'))],
              selected: {http}, showSelectedIcon: false, onSelectionChanged: (s) => setState(() => http = s.first)),
          const SizedBox(height: Gap.s),
          Text(http ? 'For assistants that speak MCP over HTTP: paste this into its MCP settings.'
              : 'For desktop assistant apps: save tools/guardian_mcp_stdio.py from your Guardian install next to the app and paste this into its MCP config.',
              style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
          const SizedBox(height: Gap.s),
          Container(width: double.infinity, padding: const EdgeInsets.all(Gap.l), decoration: BoxDecoration(color: const Color(0xFF0F172A), borderRadius: BorderRadius.circular(16)),
              child: SelectableText(http ? mcpHttpSnippet(server, token) : mcpStdioSnippet(server, token),
                  style: const TextStyle(fontFamily: 'monospace', color: Color(0xFFE2E8F0), fontSize: 13, height: 1.45))),
          const SizedBox(height: Gap.m),
          FilledButton.tonalIcon(onPressed: () => _copy(http ? mcpHttpSnippet(server, token) : mcpStdioSnippet(server, token), 'Config'),
              icon: const Icon(Icons.copy_all), label: const Text('Copy the config')),
          const SizedBox(height: Gap.l),
          Text('The assistant gets six tools: request a purchase, check its status, verify a shop, see the budget left, explain a decision, and read its own limits.',
              style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          const SizedBox(height: Gap.l),
          OutlinedButton(onPressed: () => Navigator.pop(context), child: const Text('Done')),
        ],
      ]));
  }
}
