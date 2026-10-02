import 'package:flutter/material.dart';
import 'api.dart';
import 'theme.dart';

/// Paste a link before opening it. The node checks it; nothing is opened on the phone.
class CheckScreen extends StatefulWidget {
  final Api api; final void Function(String link)? onAsk;
  const CheckScreen({super.key, required this.api, this.onAsk});
  @override
  State<CheckScreen> createState() => _CheckScreenState();
}

class _CheckScreenState extends State<CheckScreen> {
  final c = TextEditingController();
  Map<String, dynamic>? r; String? err; bool busy = false;

  Future<void> _go() async {
    final v = c.text.trim();
    if (v.isEmpty) return;
    setState(() { busy = true; err = null; r = null; });
    try { r = await widget.api.check(v.startsWith('http') ? v : 'https://$v'); }
    catch (e) { err = e.toString(); }
    if (mounted) setState(() => busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final action = r?['action'] as String?;
    final color = switch (action) { 'block' || 'hold' => Risk.danger, 'warn' => Risk.caution, 'allow' => Risk.ok, _ => null };
    return Scaffold(
      appBar: AppBar(title: const Text('Check a link')),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        Text('Someone sent you a link? Paste it here before you open it.', style: t.bodyLarge),
        const SizedBox(height: 16),
        TextField(controller: c, keyboardType: TextInputType.url, autofocus: true,
            decoration: const InputDecoration(hintText: 'Paste the link', prefixIcon: Icon(Icons.link)), onSubmitted: (_) => _go()),
        const SizedBox(height: 12),
        FilledButton(onPressed: busy || !widget.api.linked ? null : _go,
            child: Text(busy ? 'Checking…' : widget.api.linked ? 'Check it' : 'Link this phone first')),
        const SizedBox(height: 20),
        if (err != null) Text(err!, style: t.bodyLarge?.copyWith(color: Risk.danger)),
        if (r != null) Panel(color: color?.withValues(alpha: .13), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Icon(switch (action) { 'block' || 'hold' => Icons.dangerous_outlined, 'warn' => Icons.warning_amber_rounded, _ => Icons.check_circle_outline }, color: color, size: 30),
            const SizedBox(width: 12),
            Expanded(child: Text(switch (action) { 'block' || 'hold' => 'Do not open this', 'warn' => 'Be careful with this', _ => 'Looks fine' },
                style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800, color: color))),
          ]),
          for (final reason in (r!['reasons'] as List? ?? [])) Padding(padding: const EdgeInsets.only(top: 8), child: Text('• $reason', style: t.bodyLarge)),
          if (widget.onAsk != null && action != 'allow') Padding(padding: const EdgeInsets.only(top: 14), child: OutlinedButton.icon(
              icon: const Icon(Icons.front_hand_outlined), label: const Text('Ask my circle about it'),
              onPressed: () => widget.onAsk!(c.text.trim()))),
        ])),
      ]));
  }
}
