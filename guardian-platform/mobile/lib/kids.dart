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
      if (r['purchase_limit'] != null) limit.text = (r['purchase_limit'] as num).toStringAsFixed(0);
      if ((r['label'] ?? '').toString().isNotEmpty) label.text = r['label'].toString();
      err = null;
      await _remember(child);
    } catch (e) { err = e.toString(); }
    if (mounted) setState(() => loaded = true);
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
      ],
      if (err != null) Padding(padding: const EdgeInsets.only(top: 8), child: Text(err!, style: const TextStyle(color: Risk.danger))),
      if (!loaded && widget.api.linked) Padding(padding: const EdgeInsets.only(top: 4), child: Text('Checking…', style: t.bodySmall)),
    ]));
  }
}

/// Opened from the "About that purchase" notification on a child's phone. Big, calm, no blame.
class KidCardScreen extends StatefulWidget {
  final Api api;
  const KidCardScreen({super.key, required this.api});
  @override
  State<KidCardScreen> createState() => _KidCardScreenState();
}

class _KidCardScreenState extends State<KidCardScreen> {
  Map<String, dynamic>? card; String? err;
  @override
  void initState() { super.initState(); _load(); }
  Future<void> _load() async {
    try { card = await widget.api.kidsCard(); err = null; } catch (e) { err = e.toString(); }
    if (mounted) setState(() {});
  }
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final title = (card?['title'] ?? 'Hang on a second').toString();
    final lines = ((card?['lines'] as List?) ?? const []).map((e) => e.toString()).toList();
    return Scaffold(
      appBar: AppBar(title: const Text('Security Center')),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        Panel(color: cs.primaryContainer, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(Icons.sports_esports_outlined, size: 40, color: cs.onPrimaryContainer),
          const SizedBox(height: 12),
          Text(title, style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800, color: cs.onPrimaryContainer)),
          const SizedBox(height: 10),
          if (card == null && err == null) Text('One moment…', style: t.bodyLarge?.copyWith(color: cs.onPrimaryContainer)),
          if (err != null) Text('A parent was told about a purchase on this phone. If you meant it, that is fine. If not, tell them now.', style: t.bodyLarge?.copyWith(color: cs.onPrimaryContainer)),
          for (final l in lines) Padding(padding: const EdgeInsets.only(bottom: 8), child: Text(l, style: t.bodyLarge?.copyWith(color: cs.onPrimaryContainer))),
        ])),
        const SizedBox(height: 16),
        Panel(child: Text('Nobody is in trouble. Free Robux, V-Bucks or skins in exchange for your password or a "small fee" is always a trick. '
            'Real games never ask for that.', style: t.bodyLarge)),
        const SizedBox(height: 16),
        FilledButton(onPressed: () => Navigator.of(context).maybePop(), child: const Text('Got it')),
      ]));
  }
}
