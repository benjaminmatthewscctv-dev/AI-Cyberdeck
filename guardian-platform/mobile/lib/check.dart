import 'package:flutter/material.dart';
import 'api.dart';
import 'cues.dart';
import 'theme.dart';

final _link = RegExp(r'https?://\S+|\b(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/\S*)?', caseSensitive: false);

/// Paste (or share in) a link or a whole message before acting on it. The wording is scored on the phone;
/// a link is checked by the node. Nothing is opened.
class CheckScreen extends StatefulWidget {
  final Api api; final void Function(String text)? onAsk; final String initial;
  const CheckScreen({super.key, required this.api, this.onAsk, this.initial = ''});
  @override
  State<CheckScreen> createState() => _CheckScreenState();
}

class _CheckScreenState extends State<CheckScreen> {
  late final c = TextEditingController(text: widget.initial);
  Map<String, dynamic>? r; String? err; bool busy = false, done = false;
  CallState? words;

  @override
  void initState() { super.initState(); if (widget.initial.trim().isNotEmpty) WidgetsBinding.instance.addPostFrameCallback((_) => _go()); }

  Future<void> _go() async {
    final v = c.text.trim();
    if (v.isEmpty) return;
    setState(() { busy = true; err = null; r = null; done = false; });
    final isMessage = v.contains(RegExp(r'\s'));
    words = isMessage ? (CallState()..feed(v)) : null;                     // the wording of a message, on the phone
    final url = _link.firstMatch(v)?.group(0)?.replaceAll(RegExp(r'[.,)!?]+$'), '');
    if (url != null && widget.api.linked) {
      try { r = await widget.api.check(url.toLowerCase().startsWith('http') ? url : 'https://$url'); }
      catch (e) { err = e.toString(); }
    } else if (url != null) {
      err = 'Link this phone in Settings to have the link itself checked.';
    }
    if (mounted) setState(() { busy = false; done = true; });
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final action = r?['action'] as String?;
    final score = words?.score ?? 0;
    final bad = action == 'block' || action == 'hold' || score >= 75;
    final careful = !bad && (action == 'warn' || score >= 25);
    final color = bad ? Risk.danger : careful ? Risk.caution : Risk.ok;
    final nothing = done && r == null && words == null;
    return Scaffold(
      appBar: AppBar(title: const Text('Check a link or message')),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        Text('Got a link or a message you are not sure about? Paste it here before you act on it. '
            'You can also share it to Security Center from any app.', style: t.bodyLarge),
        const SizedBox(height: 16),
        TextField(controller: c, keyboardType: TextInputType.multiline, minLines: 1, maxLines: 6, autofocus: widget.initial.isEmpty,
            decoration: const InputDecoration(hintText: 'Paste the link or the message', prefixIcon: Icon(Icons.content_paste))),
        const SizedBox(height: 12),
        FilledButton(onPressed: busy ? null : _go, child: Text(busy ? 'Checking…' : 'Check it')),
        const SizedBox(height: 20),
        if (err != null) Padding(padding: const EdgeInsets.only(bottom: 12), child: Text(err!, style: t.bodyLarge?.copyWith(color: Risk.caution))),
        if (done && !nothing) Panel(color: color.withValues(alpha: .13), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Icon(bad ? Icons.dangerous_outlined : careful ? Icons.warning_amber_rounded : Icons.check_circle_outline, color: color, size: 30),
            const SizedBox(width: 12),
            Expanded(child: Text(bad ? 'Do not act on this' : careful ? 'Be careful with this' : 'Nothing suspicious found',
                style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800, color: color))),
          ]),
          if (words != null) for (final cue in words!.cues.where((x) => x.key != 'combo').map((x) => x.label).toSet())
            Padding(padding: const EdgeInsets.only(top: 8), child: Text('• $cue', style: t.bodyLarge)),
          if (words != null) for (final combo in words!.combosHit)
            Padding(padding: const EdgeInsets.only(top: 8), child: Text('• $combo', style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w700))),
          for (final reason in (r?['reasons'] as List? ?? [])) Padding(padding: const EdgeInsets.only(top: 8), child: Text('• Link: $reason', style: t.bodyLarge)),
          if (!bad && !careful) Padding(padding: const EdgeInsets.only(top: 8), child: Text(
              'That is not proof it is safe. If it asks for money, codes or a login, ask someone you trust first.', style: t.bodyMedium)),
          if (widget.onAsk != null && (bad || careful)) Padding(padding: const EdgeInsets.only(top: 14), child: OutlinedButton.icon(
              icon: const Icon(Icons.front_hand_outlined), label: const Text('Ask my circle about it'),
              onPressed: () => widget.onAsk!(c.text.trim()))),
        ])),
      ]));
  }
}
