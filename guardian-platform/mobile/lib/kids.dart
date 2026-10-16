// Area 5: a child's phone.
//   • ChildPhonePanel — Settings: "This is a child's phone" and the purchase limit (the node turns on gaming-scam
//                       blocking for this phone; the notification listener starts watching store receipts)
//   • KidCardScreen   — the calm card a child sees when a purchase alert fires ("this looks like a scam, here's why")
import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'api.dart';
import 'phone_guard.dart';
import 'theme.dart';

/// The kids profile is mirrored in prefs so the launch flags (assurance.dart) can report child mode without a round trip.
const kChildModePref = 'child_mode';

class ChildPhonePanel extends StatefulWidget {
  final Api api; final VoidCallback? onChanged;
  const ChildPhonePanel({super.key, required this.api, this.onChanged});
  @override
  State<ChildPhonePanel> createState() => _ChildPhonePanelState();
}

class _ChildPhonePanelState extends State<ChildPhonePanel> {
  bool child = false, busy = false, loaded = false;
  /// Part 3 #25: the parent's consent for message-pattern checks. Off by default; the phone never scans without it.
  bool patterns = false;
  final limit = TextEditingController(text: '20');
  final label = TextEditingController();
  String? err;

  @override
  void initState() { super.initState(); _load(); }
  @override
  void dispose() { limit.dispose(); label.dispose(); super.dispose(); }

  Future<void> _load() async {
    if (!widget.api.linked) return;
    try {
      final r = await widget.api.kidsProfile();
      child = r['child'] == true;
      patterns = r['patterns_consent'] == true || r['patterns'] == true;
      if (r['purchase_limit'] != null) limit.text = (r['purchase_limit'] as num).toStringAsFixed(0);
      if ((r['label'] ?? '').toString().isNotEmpty) label.text = r['label'].toString();
      err = null;
      await _remember(child);
    } catch (e) { err = e.toString(); }
    if (mounted) setState(() => loaded = true);
    await _mirrorPatterns(child && patterns);                                     // after the screen has what it needs
  }

  /// The listener scans only while the mirror says so; the pattern list comes from the node (ids + regexes).
  Future<void> _mirrorPatterns(bool on) async {
    Map<String, dynamic>? list;
    if (on) { try { list = await widget.api.kidsPatterns(); } catch (_) {} }
    await PhoneGuard.setKidPatterns(on, list);
  }

  Future<void> _setPatterns(bool v) async {
    if (v) {
      final ok = await showDialog<bool>(context: context, builder: (d) => AlertDialog(
        title: const Text('Check messages for grooming patterns?'),
        content: const SingleChildScrollView(child: Text(
            'What is read: the notifications of the connected chat apps on this phone, on the phone itself.\n\n'
            'What is looked for: a short list of patterns from your node, such as "add me on Snap", "don\'t tell your parents", "send a pic" or "Robux code".\n\n'
            'What leaves the phone: only which pattern matched and in which app, never the words, never who wrote them.\n\n'
            'Who sees it: you (the parent) get the kind of pattern, the app and the time. Your child sees a calm card explaining why it matters.\n\n'
            'You can turn this off here at any time.')),
        actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Not now')), FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('I consent'))]));
      if (ok != true || !mounted) return;
    }
    setState(() { busy = true; patterns = v; err = null; });
    try {
      await widget.api.setKidsProfile(true, patterns: v);
      await _mirrorPatterns(v);
    } catch (e) { err = e.toString(); patterns = !v; await _mirrorPatterns(patterns); }
    if (mounted) setState(() => busy = false);
    widget.onChanged?.call();
  }

  static Future<void> _remember(bool on) async {
    try { await (await SharedPreferences.getInstance()).setBool(kChildModePref, on); } catch (_) {}
  }

  Future<void> _save(bool on) async {
    setState(() { busy = true; child = on; err = null; });
    final lim = num.tryParse(limit.text.trim()) ?? 20;
    try {
      await widget.api.setKidsProfile(on, label: label.text.trim().isEmpty ? null : label.text.trim(), purchaseLimit: lim);
      await PhoneGuard.setChild(on, lim);
      await _remember(on);
      if (!on) { patterns = false; await _mirrorPatterns(false); }               // child mode off: no pattern scanning either
    } catch (e) { err = e.toString(); }
    if (mounted) setState(() => busy = false);
    widget.onChanged?.call();
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      SwitchListTile(contentPadding: EdgeInsets.zero, value: child, onChanged: (!widget.api.linked || busy) ? null : _save,
          title: const Text("This is a child's phone", style: TextStyle(fontWeight: FontWeight.w700)),
          subtitle: Text(widget.api.linked ? 'Blocks "free Robux" and other gaming scam sites, and tells a parent about big purchases' : 'Link this phone first')),
      if (child) ...[
        const SizedBox(height: 6),
        TextField(controller: label, textCapitalization: TextCapitalization.words, decoration: const InputDecoration(labelText: "Child's name (as parents will see it)"),
            onSubmitted: (_) => _save(true)),
        const SizedBox(height: 10),
        TextField(controller: limit, keyboardType: const TextInputType.numberWithOptions(decimal: true),
            decoration: const InputDecoration(labelText: 'Tell a parent about purchases over (\$)'), onSubmitted: (_) => _save(true)),
        const SizedBox(height: 8),
        Text('Store receipts are read from Google Play notifications on this phone only; nothing else the child does is read.',
            style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
        const SizedBox(height: 8),
        OutlinedButton(onPressed: busy ? null : () => _save(true), child: Text(busy ? 'Saving…' : 'Save')),
        const SizedBox(height: 6),
        SwitchListTile(contentPadding: EdgeInsets.zero, value: patterns, onChanged: busy ? null : _setPatterns,
            title: const Text('Check messages for grooming patterns', style: TextStyle(fontWeight: FontWeight.w600)),
            subtitle: Text(patterns
                ? 'On. Only the kind of pattern and the app leave this phone, never the words. Your child sees a calm card when one matches.'
                : 'Off. With your consent, chat notifications on this phone are checked for "move to another app", secrecy, photo requests and gift-card asks.',
                style: t.bodySmall)),
      ],
      if (err != null) Padding(padding: const EdgeInsets.only(top: 8), child: Text(err!, style: const TextStyle(color: Risk.danger))),
      if (!loaded && widget.api.linked) Padding(padding: const EdgeInsets.only(top: 4), child: Text('Checking…', style: t.bodySmall)),
    ]));
  }
}

/// Opened from the "About that purchase" notification on a child's phone, or (Part 3 #25) when a message matched a
/// grooming pattern ([kind] "pattern"). Big, calm, no blame.
class KidCardScreen extends StatefulWidget {
  final Api api;
  final String kind;
  /// The card the node sent with the alert ({title, lines}); fetched from GET /api/f/kids/card when absent.
  final Map<String, dynamic>? initial;
  const KidCardScreen({super.key, required this.api, this.kind = 'purchase', this.initial});
  @override
  State<KidCardScreen> createState() => _KidCardScreenState();
}

class _KidCardScreenState extends State<KidCardScreen> {
  Map<String, dynamic>? card; String? err;
  @override
  void initState() { super.initState(); card = widget.initial; if (card == null) _load(); }
  Future<void> _load() async {
    try { card = await widget.api.kidsCard(); err = null; } catch (e) { err = e.toString(); }
    if (mounted) setState(() {});
  }
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final pattern = widget.kind == 'pattern';
    final title = (card?['title'] ?? (pattern ? 'Something in that chat is a warning sign' : 'Hang on a second')).toString();
    final lines = ((card?['lines'] as List?) ?? const []).map((e) => e.toString()).toList();
    return Scaffold(
      appBar: AppBar(title: const Text('Security Center')),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        Panel(color: cs.primaryContainer, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(pattern ? Icons.chat_bubble_outline : Icons.sports_esports_outlined, size: 40, color: cs.onPrimaryContainer),
          const SizedBox(height: 12),
          Text(title, style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800, color: cs.onPrimaryContainer)),
          const SizedBox(height: 10),
          if (card == null && err == null) Text('One moment…', style: t.bodyLarge?.copyWith(color: cs.onPrimaryContainer)),
          if (err != null) Text(pattern ? 'A message on this phone used words that people who trick kids use. Nobody read your chat; the phone only noticed the pattern.'
              : 'A parent was told about a purchase on this phone. If you meant it, that is fine. If not, tell them now.', style: t.bodyLarge?.copyWith(color: cs.onPrimaryContainer)),
          for (final l in lines) Padding(padding: const EdgeInsets.only(bottom: 8), child: Text(l, style: t.bodyLarge?.copyWith(color: cs.onPrimaryContainer))),
        ])),
        const SizedBox(height: 16),
        Panel(child: Text(pattern
            ? 'You are not in trouble, and this is not your fault. Someone asking you to move to another app, keep a secret from your parents, or send a photo '
              'is the oldest trick there is. Do not send anything. Tell a grown-up you trust; they will be glad you did.'
            : 'Nobody is in trouble. Free Robux, V-Bucks or skins in exchange for your password or a "small fee" is always a trick. '
              'Real games never ask for that.', style: t.bodyLarge)),
        const SizedBox(height: 16),
        FilledButton(onPressed: () => Navigator.of(context).maybePop(), child: const Text('Got it')),
      ]));
  }
}
