// First run, in plain words: link this phone to Guardian at home → turn on the protections (each says what it does)
// → done. Shown once on a fresh install; a phone that is already linked (an update from an older build) never sees
// it, and finishing or skipping it marks it done for good.
import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../api.dart';
import 'levels.dart';
import 'ui.dart';

const kFirstRunPref = 'first_run_done';

/// One protection the person can switch on during setup.
class SetupProtection {
  final String id, title, what;
  final IconData icon;
  /// Whether it is on now (asks the phone).
  final Future<bool> Function() isOn;
  /// Turn it on: may open an Android permission screen. Returns whether it is on afterwards.
  final Future<bool> Function() turnOn;
  /// Some protections are switched on in Android settings: the button then says so.
  final bool opensSettings;
  const SetupProtection({required this.id, required this.title, required this.what, required this.icon, required this.isOn, required this.turnOn,
      this.opensSettings = false});
}

class FirstRunScreen extends StatefulWidget {
  final Api api;
  final List<SetupProtection> protections;
  /// Opens the pairing-code dialog; true once the phone is linked.
  final Future<bool> Function(BuildContext context) link;
  final int initialStep;
  const FirstRunScreen({super.key, required this.api, required this.protections, required this.link, this.initialStep = 0});

  /// Only on a fresh install: never once it was finished or skipped, never on a phone that is already linked.
  static Future<bool> due(Api api) async {
    try {
      final p = await SharedPreferences.getInstance();
      if (p.getBool(kFirstRunPref) ?? false) return false;
      if (api.linked) { await p.setBool(kFirstRunPref, true); return false; }
      return true;
    } catch (_) { return false; }
  }

  static Future<void> markDone() async {
    try { await (await SharedPreferences.getInstance()).setBool(kFirstRunPref, true); } catch (_) {}
  }

  @override
  State<FirstRunScreen> createState() => _FirstRunScreenState();
}

class _FirstRunScreenState extends State<FirstRunScreen> with WidgetsBindingObserver {
  static const _steps = 4;   // welcome · link · protections · done
  late int step = widget.initialStep;
  final on = <String, bool>{};
  final busy = <String>{};
  bool linking = false;

  @override
  void initState() {
    super.initState();
    if (widget.api.linked && step == 1) step = 2;
    WidgetsBinding.instance.addObserver(this);
    _readProtections();
  }

  @override
  void dispose() { WidgetsBinding.instance.removeObserver(this); super.dispose(); }

  /// Back from an Android settings screen: read what is on now.
  @override
  void didChangeAppLifecycleState(AppLifecycleState s) { if (s == AppLifecycleState.resumed) _readProtections(); }

  Future<void> _readProtections() async {
    for (final p in widget.protections) {
      bool v = false;
      try { v = await p.isOn(); } catch (_) {}
      if (mounted) setState(() => on[p.id] = v);
    }
  }

  Future<void> _turnOn(SetupProtection p) async {
    setState(() => busy.add(p.id));
    bool v = false;
    try { v = await p.turnOn(); } catch (_) {}
    if (!mounted) return;
    setState(() { busy.remove(p.id); on[p.id] = v; });
    if (!v && !p.opensSettings) say(context, '${p.title} is still off. You can turn it on later in Settings.');
  }

  Future<void> _link() async {
    setState(() => linking = true);
    var ok = false;
    try { ok = await widget.link(context); } catch (_) {}
    if (!mounted) return;
    setState(() { linking = false; if (ok || widget.api.linked) step = 2; });
  }

  Future<void> _finish() async {
    await FirstRunScreen.markDone();
    if (mounted) Navigator.of(context).pop(widget.api.linked);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return PopScope(
      canPop: false,
      onPopInvokedWithResult: (didPop, _) { if (!didPop && step > 0 && step < 3) setState(() => step--); },
      child: Scaffold(
        appBar: AppBar(
          automaticallyImplyLeading: false,
          title: Text(step == 3 ? 'All set' : 'Set up Guardian'),
          actions: [if (step < 3) TextButton(onPressed: _finish, child: const Text('Later'))],
        ),
        // One scrolling page (the buttons at the end of it), so the largest text never squeezes the words into a sliver.
        body: SafeArea(child: PageBody(maxWidth: 680, padding: const EdgeInsets.fromLTRB(Gap.l + 2, Gap.s, Gap.l + 2, Gap.xl), children: [
          Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Semantics(
              label: 'Step ${step + 1} of $_steps',
              child: ExcludeSemantics(child: TweenAnimationBuilder<double>(tween: Tween(end: (step + 1) / _steps), duration: motion(context, 350),
                  builder: (_, v, __) => ClipRRect(borderRadius: BorderRadius.circular(6), child: LinearProgressIndicator(value: v, minHeight: 8)))),
            ),
            const SizedBox(height: Gap.s),
            Text('Step ${step + 1} of $_steps', style: t.labelLarge?.copyWith(color: cs.onSurfaceVariant)),
            const SizedBox(height: Gap.m),
            AnimatedSwitcher(duration: motion(context, 250), child: KeyedSubtree(key: ValueKey(step), child: switch (step) {
              0 => _welcome(context),
              1 => _linkStep(context),
              2 => _protectStep(context),
              _ => _done(context),
            })),
            const SizedBox(height: Gap.l),
            _buttons(context),
          ]),
        ])),
      ),
    );
  }

  Widget _buttons(BuildContext context) {
    switch (step) {
      case 0:
        return FilledButton(onPressed: () => setState(() => step = widget.api.linked ? 2 : 1), child: const Text('Get started'));
      case 1:
        return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          FilledButton.icon(onPressed: linking ? null : _link, icon: const Icon(Icons.password_outlined),
              label: Text(linking ? 'Linking…' : 'Enter my pairing code')),
          const SizedBox(height: Gap.s),
          OutlinedButton(onPressed: () => setState(() => step = 2), child: const Text('Skip for now')),
        ]);
      case 2:
        return FilledButton(onPressed: () => setState(() => step = 3), child: const Text('Next'));
      default:
        return FilledButton(onPressed: _finish, child: const Text('Start using Guardian'));
    }
  }

  Widget _heading(BuildContext context, String title, String body) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Semantics(header: true, child: Text(title, style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800, height: 1.2))),
      const SizedBox(height: Gap.s),
      Text(body, style: t.bodyLarge?.copyWith(color: cs.onSurfaceVariant)),
    ]);
  }

  Widget _welcome(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Align(alignment: Alignment.centerLeft, child: IconTile(Icons.shield_outlined, color: cs.primary, size: 64)),
      const SizedBox(height: Gap.l),
      _heading(context, 'Welcome to Guardian',
          'Guardian helps keep scam calls, fake links and risky payments away from you and your family. Setting it up takes about two minutes.'),
      const SizedBox(height: Gap.xl),
      for (final (icon, text) in [
        (Icons.home_outlined, 'Link this phone to Guardian at home'),
        (Icons.toggle_on_outlined, 'Turn on the protections you want'),
        (Icons.check_circle_outline, "That's it. Guardian looks out for you from then on."),
      ]) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: Row(children: [
        IconTile(icon, color: cs.secondary, size: 40), const SizedBox(width: Gap.m),
        Expanded(child: Text(text, style: Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w600))),
      ])),
    ]);
  }

  Widget _linkStep(BuildContext context) {
    final t = Theme.of(context).textTheme;
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      _heading(context, 'Link this phone to Guardian at home',
          'Guardian runs on the computer at home. Linking lets this phone ask it about calls, links and purchases.'),
      const SizedBox(height: Gap.xl),
      G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('Where is my code?', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
        const SizedBox(height: Gap.s),
        Text('The person who set up Guardian sends you a text or email with a pairing code. '
            'Tapping the link in that message links this phone by itself. Or type the code with the button below.', style: t.bodyLarge),
      ])),
      if (widget.api.linked) ...[
        const SizedBox(height: Gap.m),
        G2Card(color: Level.auto.wash(context), child: Row(children: [
          Icon(Icons.check_circle, color: Level.auto.ink(context)), const SizedBox(width: Gap.m),
          Expanded(child: Text('This phone is linked.', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700))),
        ])),
      ],
      const SizedBox(height: Gap.m),
      Text('No code yet? Choose "Skip for now". Protections on this phone still work, and you can link it later in Settings.',
          style: t.bodyMedium?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant)),
    ]);
  }

  Widget _protectStep(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      _heading(context, 'Turn on protections', 'Each one says what it does. Android asks you to allow some of them. You can change any of them later in Settings.'),
      const SizedBox(height: Gap.l),
      for (final p in widget.protections) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(
        border: on[p.id] == true ? Level.auto.accent.withValues(alpha: .55) : null,
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            IconTile(p.icon, color: on[p.id] == true ? Level.auto.ink(context) : cs.primary),
            const SizedBox(width: Gap.m),
            Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(p.title, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
              const SizedBox(height: 2),
              Text(p.what, style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
            ])),
          ]),
          const SizedBox(height: Gap.m),
          if (on[p.id] == true)
            Row(children: [
              Icon(Icons.check_circle, color: Level.auto.ink(context), size: 20), const SizedBox(width: Gap.s),
              Expanded(child: Text('On', style: t.titleSmall?.copyWith(color: Level.auto.ink(context), fontWeight: FontWeight.w800))),
            ])
          else
            Align(alignment: Alignment.centerLeft, child: FilledButton.tonal(
              onPressed: busy.contains(p.id) ? null : () => _turnOn(p),
              child: Text(busy.contains(p.id) ? 'One moment…' : p.opensSettings ? 'Turn on in Android settings' : 'Turn on'),
            )),
        ]),
      )),
    ]);
  }

  Widget _done(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final count = widget.protections.where((p) => on[p.id] == true).length;
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Align(alignment: Alignment.centerLeft, child: IconTile(Icons.verified_user_outlined, color: Level.auto.ink(context), size: 64)),
      const SizedBox(height: Gap.l),
      _heading(context, widget.api.linked ? 'Guardian is looking out for you' : 'This phone is partly set up',
          widget.api.linked
              ? 'Linked to Guardian at home, with $count of ${widget.protections.length} protections on.'
              : '$count of ${widget.protections.length} protections are on. Link this phone to Guardian at home in Settings to get the rest.'),
      const SizedBox(height: Gap.xl),
      G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('What happens now', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
        const SizedBox(height: Gap.s),
        for (final line in [
          'If something looks like a scam, Guardian tells you in plain words, with one thing to do.',
          'Today shows what Guardian did and anything waiting for you.',
          'Protect lists every protection. Settings lets you change them.',
        ]) Padding(padding: const EdgeInsets.only(top: Gap.xs), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Padding(padding: const EdgeInsets.only(top: 3), child: Icon(Icons.check, size: 18, color: cs.primary)), const SizedBox(width: Gap.s),
          Expanded(child: Text(line, style: t.bodyLarge)),
        ])),
      ])),
    ]);
  }
}
