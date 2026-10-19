// Guardian 2 — Explore → Manage → "Quick actions" (CONTRACT-PART5.md): setup from anywhere, in a tap. The live setup
// checklist, Send a test alert, Restart Guardian (a confirm sheet, then "Back in N s" until the PC answers again) and
// Settings and keys. Keys are write-only: the node says set / not set (a web address shows its host at most), the
// inputs start empty every time and nothing typed is kept after Save.
import 'dart:async';
import 'package:flutter/material.dart';
import '../admin_api.dart';
import '../theme.dart';
import 'models.dart';
import 'ui.dart';

/// Green when done, amber when it needs a look, grey when it is unknown or optional.
Color? checkColor(dynamic ok) => ok == true ? Risk.ok : ok == false ? Risk.caution : null;

/// What a checklist item's `action` asks for: test-alert, restart, settings, link (or "" when unknown).
/// The node may send a plain id ("restart") or {id|kind, label}.
({String kind, String label}) actionOf(dynamic a) {
  final id = (a is Map ? str(a['id'] ?? a['kind'] ?? a['type'] ?? a['action']) : str(a)).toLowerCase();
  final label = a is Map ? str(a['label'] ?? a['title']) : '';
  final kind = id.contains('test') || id.contains('alert') || id.contains('notif') ? 'test-alert'
      : id.contains('restart') ? 'restart'
      : id.contains('setting') || id.contains('key') || id.contains('env') ? 'settings'
      : id.contains('link') || id.contains('extension') || id.contains('browser') ? 'link'
      : '';
  const fallback = {'test-alert': 'Send a test alert', 'restart': 'Restart Guardian', 'settings': 'Open settings', 'link': 'How to link'};
  // linking happens in the browser on the PC, so the phone only explains how
  return (kind: kind, label: kind == 'link' ? fallback['link']! : label.isNotEmpty ? label : (fallback[kind] ?? ''));
}

class QuickActionsScreen extends StatefulWidget {
  final AdminApi admin;
  const QuickActionsScreen({super.key, required this.admin});
  @override
  State<QuickActionsScreen> createState() => _QuickActionsScreenState();
}

class _QuickActionsScreenState extends State<QuickActionsScreen> {
  List<Map<String, dynamic>> checks = [];
  String? err;
  bool loaded = false, sending = false;

  @override
  void initState() { super.initState(); _load(); }

  Future<void> _load() async {
    try { checks = await widget.admin.quickStatus(); err = null; }
    catch (e) { err = e.toString(); }
    if (mounted) setState(() => loaded = true);
  }

  Future<void> _testAlert() async {
    if (sending) return;
    setState(() => sending = true);
    try {
      final r = await widget.admin.quickTestAlert();
      if (!mounted) return;
      say(context, r['sent'] == true ? 'Test alert sent. It should reach your phone in a moment.'
          : 'The test alert did not go out${str(r['error']).isEmpty ? '' : ': ${str(r['error'])}'}');
    } catch (e) {
      if (mounted) say(context, e.toString());
    } finally {
      if (mounted) setState(() => sending = false);
    }
    _load();
  }

  Future<void> _restart() async {
    if (await restartGuardian(context, widget.admin)) _load();
  }

  Future<void> _settings() async {
    await push(context, QuickSettingsScreen(admin: widget.admin));
    _load();
  }

  void _how(String kind) {
    if (kind == 'test-alert') { _testAlert(); return; }
    if (kind == 'restart') { _restart(); return; }
    if (kind == 'settings') { _settings(); return; }
    if (kind == 'link') {
      showModalBottomSheet<void>(context: context, showDragHandle: true, builder: (s) => SafeArea(child: Padding(
        padding: const EdgeInsets.fromLTRB(Gap.xl, 0, Gap.xl, Gap.xl), child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text('Link a browser', style: Theme.of(s).textTheme.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
          const SizedBox(height: Gap.m),
          const Text('On the computer, open the Guardian admin panel in Chrome, go to Quick setup and press "Link this browser". '
              'The extension picks up everything itself. Nothing to copy.'),
          const SizedBox(height: Gap.l),
          FilledButton(onPressed: () => Navigator.pop(s), child: const Text('OK')),
        ]))));
    }
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final done = checks.where((c) => c['ok'] == true).length;
    return Scaffold(appBar: AppBar(title: const Text('Quick actions')), body: PageBody(onRefresh: _load, maxWidth: 820, children: [
      const PageHeader('Quick actions', subtitle: 'Set up and look after Guardian from anywhere.'),
      const G2Section('Do it now'),
      G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
        G2Row(leading: IconTile(Icons.notifications_active_outlined, color: cs.primary, size: 40), title: 'Send a test alert',
            subtitle: 'Checks that warnings reach this phone.', onTap: sending ? null : _testAlert,
            trailing: sending ? const SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2.5)) : const Icon(Icons.send_outlined)),
        const Divider(height: 1),
        G2Row(leading: IconTile(Icons.restart_alt, color: cs.tertiary, size: 40), title: 'Restart Guardian',
            subtitle: 'About 15 seconds. Use it after changing a setting.', onTap: _restart, trailing: const Icon(Icons.chevron_right)),
        const Divider(height: 1),
        G2Row(leading: IconTile(Icons.key_outlined, color: cs.secondary, size: 40), title: 'Settings and keys',
            subtitle: 'Alerts, router, mail and other add-ons. Keys are never shown.', onTap: _settings, trailing: const Icon(Icons.chevron_right)),
      ])),
      G2Section('Setup checklist', trailing: loaded && checks.isNotEmpty ? Text('$done of ${checks.length} ready', style: TextStyle(color: cs.onSurfaceVariant)) : null),
      if (err != null) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: Text(err!, style: const TextStyle(color: Risk.danger))),
      if (!loaded) Skeleton.card(lines: 4)
      else if (checks.isEmpty && err == null) const G2Card(child: EmptyState(icon: Icons.checklist, title: 'Nothing to show yet', body: 'Pull down to try again.'))
      else if (checks.isNotEmpty) G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
        for (var i = 0; i < checks.length; i++) ...[
          if (i > 0) const Divider(height: 1),
          _CheckRow(item: checks[i], onAction: _how),
        ],
      ])),
    ]));
  }
}

class _CheckRow extends StatelessWidget {
  final Map<String, dynamic> item; final void Function(String kind) onAction;
  const _CheckRow({required this.item, required this.onAction});
  @override
  Widget build(BuildContext context) {
    final a = actionOf(item['action']);
    final ok = item['ok'];
    final words = ok == true ? 'ready' : ok == false ? 'needs a look' : 'not set up';
    return Semantics(label: '${str(item['title'])}, $words', child: G2Row(dense: true,
      leading: SizedBox(width: 24, child: Center(child: StatusDot(checkColor(ok), size: 12))),
      title: str(item['title']).isEmpty ? str(item['id']) : str(item['title']),
      subtitle: str(item['detail']),
      trailing: a.kind.isEmpty ? null : TextButton(onPressed: () => onAction(a.kind), child: Text(a.label)),
    ));
  }
}

// ------------------------------------------------------------------ restart
/// The confirm sheet, then the restart and the "Back in N s" sheet. True when the restart was asked for.
Future<bool> restartGuardian(BuildContext context, AdminApi admin) async {
  final go = await showModalBottomSheet<bool>(context: context, showDragHandle: true, builder: (s) => SafeArea(child: Padding(
    padding: const EdgeInsets.fromLTRB(Gap.xl, 0, Gap.xl, Gap.xl), child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Text('Restart Guardian?', style: Theme.of(s).textTheme.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
      const SizedBox(height: Gap.m),
      const Text('Guardian on the home PC stops for about 15 seconds and starts again by itself. '
          'Checks pause for that short time. New settings take effect when it is back.'),
      const SizedBox(height: Gap.l),
      FilledButton.icon(onPressed: () => Navigator.pop(s, true), icon: const Icon(Icons.restart_alt), label: const Text('Restart now')),
      const SizedBox(height: Gap.s),
      TextButton(onPressed: () => Navigator.pop(s, false), child: const Text('Cancel')),
    ]))));
  if (go != true || !context.mounted) return false;
  Map<String, dynamic> r;
  try {
    r = await admin.quickRestart();
  } catch (e) {
    if (context.mounted) say(context, e.toString());
    return false;
  }
  if (!context.mounted) return true;
  final backIn = (numOf(r['back_in_s']) ?? 15).round().clamp(3, 120);
  await showModalBottomSheet<void>(context: context, isDismissible: false, enableDrag: false, showDragHandle: false,
      builder: (s) => SafeArea(child: RestartProgress(admin: admin, backIn: backIn)));
  return true;
}

/// Counts down from [backIn] and asks /api/health every 2 s (from 3 s on) until the node answers again.
class RestartProgress extends StatefulWidget {
  final AdminApi admin; final int backIn; final int giveUpAfter;
  const RestartProgress({super.key, required this.admin, required this.backIn, this.giveUpAfter = 120});
  @override
  State<RestartProgress> createState() => _RestartProgressState();
}

class _RestartProgressState extends State<RestartProgress> {
  Timer? timer;
  int elapsed = 0;
  bool back = false, gaveUp = false, asking = false, sawDown = false;

  @override
  void initState() {
    super.initState();
    timer = Timer.periodic(const Duration(seconds: 1), (_) => _tick());
  }

  @override
  void dispose() { timer?.cancel(); super.dispose(); }

  Future<void> _tick() async {
    if (!mounted || back || gaveUp) return;
    setState(() => elapsed++);
    if (elapsed >= widget.giveUpAfter) { timer?.cancel(); setState(() => gaveUp = true); return; }
    if (elapsed < 3 || elapsed % 2 == 0 || asking) return;
    asking = true;
    final up = await widget.admin.health();
    asking = false;
    if (!mounted || back || gaveUp) return;
    if (!up) { sawDown = true; return; }
    // the old process may still answer for a moment after replying: count it as back once it went away or time is up
    if (sawDown || elapsed >= widget.backIn) { timer?.cancel(); setState(() => back = true); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final left = widget.backIn - elapsed;
    final title = back ? 'Guardian is back' : gaveUp ? 'Guardian has not answered yet' : left > 0 ? 'Back in $left s' : 'Almost back…';
    final body = back ? 'It restarted and is answering again.'
        : gaveUp ? 'It may still be starting. Check that the home PC is on, then pull down on Quick actions to look again.'
        : 'Guardian is restarting on the home PC.';
    return Padding(padding: const EdgeInsets.fromLTRB(Gap.xl, Gap.xl, Gap.xl, Gap.xl), child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Row(children: [
        if (back) const Icon(Icons.check_circle, color: Risk.ok, size: 30)
        else if (gaveUp) const Icon(Icons.info_outline, color: Risk.caution, size: 30)
        else const SizedBox(width: 26, height: 26, child: CircularProgressIndicator(strokeWidth: 3)),
        const SizedBox(width: Gap.m),
        Expanded(child: Semantics(liveRegion: true, child: Text(title, style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800)))),
      ]),
      const SizedBox(height: Gap.m),
      Text(body, style: t.bodyLarge),
      const SizedBox(height: Gap.l),
      FilledButton(onPressed: () => Navigator.pop(context), child: Text(back || gaveUp ? 'Done' : 'Hide')),
    ]));
  }
}

// ------------------------------------------------------------------ settings and keys
class QuickSettingsScreen extends StatefulWidget {
  final AdminApi admin;
  const QuickSettingsScreen({super.key, required this.admin});
  @override
  State<QuickSettingsScreen> createState() => _QuickSettingsScreenState();
}

class _QuickSettingsScreenState extends State<QuickSettingsScreen> {
  List<Map<String, dynamic>> rows = [];
  String? err;
  bool loaded = false, restartNeeded = false;
  String? saving;
  final inputs = <String, TextEditingController>{};

  @override
  void initState() { super.initState(); _load(); }

  @override
  void dispose() { for (final c in inputs.values) { c.dispose(); } super.dispose(); }

  TextEditingController _input(String key) => inputs.putIfAbsent(key, TextEditingController.new);

  Future<void> _load() async {
    try { rows = await widget.admin.quickSettings(); err = null; }
    catch (e) { err = e.toString(); }
    if (mounted) setState(() => loaded = true);
  }

  Future<void> _write(String key, String value) async {
    if (saving != null) return;
    setState(() => saving = key);
    try {
      final r = await widget.admin.setQuickSetting(key, value);
      _input(key).clear();                                   // never keep what was typed
      final i = rows.indexWhere((x) => str(x['key']) == key);
      if (i >= 0) rows[i] = {...rows[i], 'set': r['set'] == true};
      if (r['restart_needed'] != false) restartNeeded = true;
      if (mounted) say(context, value.isEmpty ? 'Cleared' : 'Saved');
      _load();
    } catch (e) {
      if (mounted) say(context, e.toString());
    } finally {
      if (mounted) setState(() => saving = null);
    }
  }

  Future<void> _clear(Map<String, dynamic> row) async {
    final ok = await showDialog<bool>(context: context, builder: (d) => AlertDialog(
      title: Text('Clear ${str(row['label'])}?'),
      content: const Text('Guardian stops using it after the next restart.'),
      actions: [
        TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
        FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Clear')),
      ]));
    if (ok == true) await _write(str(row['key']), '');
  }

  Future<void> _restart() async {
    if (await restartGuardian(context, widget.admin) && mounted) setState(() => restartNeeded = false);
  }

  @override
  Widget build(BuildContext context) {
    final groups = <String, List<Map<String, dynamic>>>{};
    for (final r in rows) { groups.putIfAbsent(str(r['group']).isEmpty ? 'Other' : str(r['group']), () => []).add(r); }
    return Scaffold(appBar: AppBar(title: const Text('Settings and keys')), body: PageBody(onRefresh: _load, maxWidth: 820, children: [
      const PageHeader('Settings and keys', subtitle: 'Type a new value and press Save. Saved keys are never shown again, here or anywhere.'),
      if (restartNeeded) Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(color: Risk.caution.withValues(alpha: .13), border: Risk.caution.withValues(alpha: .5), child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        const Row(children: [
          Icon(Icons.restart_alt, color: Risk.caution),
          SizedBox(width: Gap.m),
          Expanded(child: Text('Restart Guardian to apply', style: TextStyle(fontWeight: FontWeight.w700))),
        ]),
        const SizedBox(height: Gap.s),
        const Text('Saved settings take effect after a restart. It takes about 15 seconds.'),
        const SizedBox(height: Gap.m),
        Align(alignment: Alignment.centerRight, child: FilledButton.tonal(onPressed: _restart, child: const Text('Restart to apply'))),
      ]))),
      if (err != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(err!, style: const TextStyle(color: Risk.danger))),
      if (!loaded) ...[const SizedBox(height: Gap.l), Skeleton.card(lines: 4)],
      for (final g in groups.entries) ...[
        G2Section(g.key),
        for (final r in g.value) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: _SettingCard(
          row: r, input: _input(str(r['key'])), busy: saving == str(r['key']),
          onSave: () { final v = _input(str(r['key'])).text.trim(); if (v.isNotEmpty) _write(str(r['key']), v); },
          onClear: () => _clear(r))),
      ],
    ]));
  }
}

class _SettingCard extends StatelessWidget {
  final Map<String, dynamic> row; final TextEditingController input; final bool busy; final VoidCallback onSave, onClear;
  const _SettingCard({required this.row, required this.input, required this.busy, required this.onSave, required this.onClear});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final isSet = row['set'] == true;
    final hint = str(row['hint']);
    final key = str(row['key']);
    return G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Text(str(row['label']).isEmpty ? key : str(row['label']), style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
      const SizedBox(height: Gap.xs),
      Row(children: [
        StatusDot(isSet ? Risk.ok : null),
        const SizedBox(width: Gap.s),
        Flexible(child: Text(isSet ? (hint.isEmpty ? 'Set' : 'Set · $hint') : 'Not set', overflow: TextOverflow.ellipsis,
            style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant, fontWeight: FontWeight.w600))),
      ]),
      if (str(row['help']).isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.xs), child: Text(str(row['help']), style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
      const SizedBox(height: Gap.m),
      TextField(key: ValueKey('setting-$key'), controller: input, obscureText: true, autocorrect: false, enableSuggestions: false,
          keyboardType: TextInputType.visiblePassword,
          decoration: InputDecoration(labelText: isSet ? 'New value' : 'Value', helperText: key, border: const OutlineInputBorder()),
          onSubmitted: (_) => onSave()),
      const SizedBox(height: Gap.s),
      Row(mainAxisAlignment: MainAxisAlignment.end, children: [
        if (isSet) TextButton(onPressed: busy ? null : onClear, child: const Text('Clear')),
        const SizedBox(width: Gap.s),
        FilledButton(onPressed: busy ? null : onSave, child: Text(busy ? 'Saving…' : 'Save')),
      ]),
    ]));
  }
}
