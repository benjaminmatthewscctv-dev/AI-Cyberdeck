// Guardian 2 — Ask Guardian (POST /api/f/advisor/ask): questions about the member's own budget, approvals,
// protections and "what does this feature do". The answer's suggestions open the screen they name.
import 'dart:async';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../api.dart';
import 'identity.dart';
import 'models.dart';
import 'ui.dart';

class ChatTurn {
  final bool mine; final String text; final List<({String label, String action})> suggestions; final bool error;
  /// Part 8: actions Guardian can carry out for the member, each only after their tap (and fingerprint when sensitive).
  final List<AdvisorAction> actions;
  const ChatTurn({required this.mine, required this.text, this.suggestions = const [], this.error = false, this.actions = const []});
}

const kAskStarters = [
  'How much is left for groceries?',
  'Why was my last purchase blocked?',
  'Who approves big purchases?',
  'What does Try a tap do?',
  'Is my protection complete?',
  'Make me an email alias for a shop',
  'Is this number safe to call back?',
];

class AskGuardianScreen extends StatefulWidget {
  final Api api; final void Function(String route) open;
  const AskGuardianScreen({super.key, required this.api, required this.open});
  @override
  State<AskGuardianScreen> createState() => _AskGuardianScreenState();
}

class _AskGuardianScreenState extends State<AskGuardianScreen> {
  final turns = <ChatTurn>[];
  final input = TextEditingController();
  final scroll = ScrollController();
  bool thinking = false;
  /// Part 8: an email, its headers or a message pasted with the next question. Guardian treats it as untrusted data: it can
  /// only offer to CHECK what is in it, never to act on instructions inside it.
  String? pasted;

  @override
  void dispose() { input.dispose(); scroll.dispose(); super.dispose(); }

  Future<void> _attachPaste() async {
    String text = '';
    try { text = (await Clipboard.getData('text/plain'))?.text ?? ''; } catch (_) {}
    if (!mounted) return;
    if (text.trim().isEmpty) { say(context, 'Copy the email or message first, then tap this again.'); return; }
    setState(() => pasted = text);
  }

  Future<void> _send([String? q]) async {
    final text = (q ?? input.text).trim();
    if (text.isEmpty || thinking) return;
    input.clear();
    final paste = pasted; pasted = null;
    setState(() { turns.add(ChatTurn(mine: true, text: paste == null ? text : '$text\n(with pasted text)')); thinking = true; });
    _toEnd();
    try {
      final r = paste == null ? await widget.api.advisorAsk(text) : await widget.api.advisorAskPasted(text, paste);
      final sugg = [for (final s in maps(r['suggestions'])) if (str(s['label']).isNotEmpty) (label: str(s['label']), action: str(s['action'] ?? s['route'] ?? s['screen']))];
      final a = str(r['answer'] ?? r['text'] ?? r['reply']);
      turns.add(ChatTurn(mine: false, text: a.isEmpty ? 'I do not have an answer for that yet.' : a, suggestions: sugg, actions: AdvisorAction.fromReply(r)));
    } catch (e) {
      turns.add(ChatTurn(mine: false, error: true, text: e is TimeoutException || e.toString().contains('did not answer')
          ? 'Guardian is taking longer than usual (the PC at home may be busy). Try again in a minute.' : 'Guardian could not answer just now. ${e.toString()}'));
    }
    if (mounted) setState(() => thinking = false);
    _toEnd();
  }

  void _toEnd() => WidgetsBinding.instance.addPostFrameCallback((_) {
    if (scroll.hasClients) scroll.animateTo(scroll.position.maxScrollExtent, duration: motion(context, 250), curve: Curves.easeOut);
  });

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Scaffold(
      appBar: AppBar(title: const Text('Ask Guardian')),
      body: SafeArea(child: Center(child: ConstrainedBox(constraints: const BoxConstraints(maxWidth: 820), child: Column(children: [
        Expanded(child: ListView(controller: scroll, padding: const EdgeInsets.fromLTRB(Gap.l, Gap.s, Gap.l, Gap.l), children: [
          if (turns.isEmpty) ...[
            const SizedBox(height: Gap.l),
            Center(child: Container(padding: const EdgeInsets.all(18), decoration: BoxDecoration(color: cs.primaryContainer, shape: BoxShape.circle),
                child: Icon(Icons.auto_awesome, size: 34, color: cs.onPrimaryContainer))),
            const SizedBox(height: Gap.l),
            Text('Ask about your money and protection', textAlign: TextAlign.center, style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800)),
            const SizedBox(height: Gap.xs),
            Text('Guardian answers from your own budget, approvals and protections. It runs on your PC at home.', textAlign: TextAlign.center,
                style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
            const SizedBox(height: Gap.xl),
          ],
          for (final turn in turns) _Bubble(turn: turn, onAction: widget.open, api: widget.api),
          if (thinking) const _Typing(),
          if (thinking) Padding(padding: const EdgeInsets.only(left: 4, bottom: Gap.m), child: Text('Thinking it over on your PC at home. This can take a few seconds.',
              style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
        ])),
        if (!thinking) SizedBox(height: 52, child: ListView(scrollDirection: Axis.horizontal, padding: const EdgeInsets.symmetric(horizontal: Gap.l), children: [
          for (final s in kAskStarters) Padding(padding: const EdgeInsets.only(right: Gap.s), child: ActionChip(label: Text(s), onPressed: () => _send(s))),
        ])),
        if (pasted != null) Padding(padding: const EdgeInsets.fromLTRB(Gap.l, Gap.xs, Gap.l, 0), child: Align(alignment: Alignment.centerLeft,
            child: InputChip(avatar: const Icon(Icons.content_paste, size: 18), label: Text('Pasted text attached (${pasted!.length} characters)'),
                onDeleted: () => setState(() => pasted = null)))),
        Padding(padding: const EdgeInsets.fromLTRB(Gap.l, Gap.xs, Gap.l, Gap.m), child: Row(children: [
          IconButton(onPressed: thinking ? null : _attachPaste, icon: const Icon(Icons.content_paste_go), tooltip: 'Attach what you copied (an email or message)'),
          Expanded(child: TextField(controller: input, minLines: 1, maxLines: 4, textInputAction: TextInputAction.send, onSubmitted: (_) => _send(),
              decoration: const InputDecoration(hintText: 'Ask a question', prefixIcon: Icon(Icons.chat_bubble_outline)))),
          const SizedBox(width: Gap.s),
          IconButton.filled(onPressed: thinking ? null : _send, icon: const Icon(Icons.arrow_upward), tooltip: 'Send', iconSize: 26,
              style: IconButton.styleFrom(minimumSize: const Size(52, 52))),
        ])),
      ])))));
  }
}

class _Bubble extends StatelessWidget {
  final ChatTurn turn; final void Function(String route) onAction; final Api api;
  const _Bubble({required this.turn, required this.onAction, required this.api});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final mine = turn.mine;
    return TweenAnimationBuilder<double>(tween: Tween(begin: 0, end: 1), duration: motion(context, 260), curve: Curves.easeOutCubic,
      builder: (_, v, child) => Opacity(opacity: v, child: Transform.translate(offset: Offset(0, 8 * (1 - v)), child: child)),
      child: Align(alignment: mine ? Alignment.centerRight : Alignment.centerLeft, child: ConstrainedBox(constraints: const BoxConstraints(maxWidth: 560),
        child: Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: Column(crossAxisAlignment: mine ? CrossAxisAlignment.end : CrossAxisAlignment.start, children: [
          Container(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.m),
            decoration: BoxDecoration(
              color: mine ? cs.primary : turn.error ? cs.errorContainer : cs.surfaceContainerHigh,
              borderRadius: BorderRadius.only(topLeft: const Radius.circular(20), topRight: const Radius.circular(20),
                  bottomLeft: Radius.circular(mine ? 20 : 6), bottomRight: Radius.circular(mine ? 6 : 20))),
            child: Text(turn.text, style: t.bodyLarge?.copyWith(color: mine ? cs.onPrimary : turn.error ? cs.onErrorContainer : cs.onSurface, height: 1.35))),
          if (turn.suggestions.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Wrap(spacing: Gap.s, runSpacing: Gap.s, children: [
            for (final s in turn.suggestions) ActionChip(avatar: const Icon(Icons.open_in_new, size: 16), label: Text(s.label),
                onPressed: s.action.isEmpty ? null : () => onAction(s.action)),
          ])),
          for (final a in turn.actions) ConstrainedBox(constraints: const BoxConstraints(maxWidth: 480), child: ActionCard(api: api, action: a, open: onAction)),
        ])))));
  }
}

class _Typing extends StatefulWidget {
  const _Typing();
  @override
  State<_Typing> createState() => _TypingState();
}

class _TypingState extends State<_Typing> with SingleTickerProviderStateMixin {
  late final c = AnimationController(vsync: this, duration: const Duration(milliseconds: 900));
  @override
  void didChangeDependencies() { super.didChangeDependencies(); if (!reduceMotion(context) && !c.isAnimating) c.repeat(); }
  @override
  void dispose() { c.dispose(); super.dispose(); }
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Align(alignment: Alignment.centerLeft, child: Container(margin: const EdgeInsets.only(bottom: Gap.m), padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: 14),
      decoration: BoxDecoration(color: cs.surfaceContainerHigh, borderRadius: BorderRadius.circular(20)),
      child: AnimatedBuilder(animation: c, builder: (_, __) => Row(mainAxisSize: MainAxisSize.min, children: [
        for (var i = 0; i < 3; i++) Container(margin: const EdgeInsets.symmetric(horizontal: 3), width: 8, height: 8,
            decoration: BoxDecoration(shape: BoxShape.circle, color: cs.onSurfaceVariant.withValues(alpha: .3 + .6 * (((c.value * 3 - i) % 3) < 1 ? 1 : 0)))),
      ]))));
  }
}
