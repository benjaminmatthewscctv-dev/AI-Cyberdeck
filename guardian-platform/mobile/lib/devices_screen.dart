// Area 1: devices on the home network, as the house resolver sees them. Rename is for everyone;
// cutting a device off (quarantine) is an admin decision and goes through the admin session.
import 'package:flutter/material.dart';
import 'admin_api.dart';
import 'api.dart';
import 'theme.dart';

Color _light(Map<String, dynamic> d) {
  final s = (d['light'] ?? d['status'] ?? d['level'] ?? '').toString();
  if (d['quarantined'] == true) return Risk.danger;
  return switch (s) { 'red' || 'danger' => Risk.danger, 'amber' || 'yellow' || 'warning' || 'caution' => Risk.caution, 'green' || 'ok' || 'clear' => Risk.ok, _ => Risk.ok };
}

class HomeDevicesScreen extends StatefulWidget {
  final Api api; final AdminApi? admin;
  const HomeDevicesScreen({super.key, required this.api, this.admin});
  @override
  State<HomeDevicesScreen> createState() => _HomeDevicesScreenState();
}

class _HomeDevicesScreenState extends State<HomeDevicesScreen> {
  late final AdminApi admin = widget.admin ?? AdminApi(widget.api);
  List<Map<String, dynamic>> devices = [];
  String? err; bool loaded = false, adminReady = false;

  @override
  void initState() {
    super.initState();
    admin.load().then((_) { if (mounted) setState(() => adminReady = true); });
    _load();
  }

  Future<void> _load() async {
    try {
      final r = await widget.api.devices();
      devices = ((r['devices'] as List?) ?? const []).whereType<Map>().map((e) => e.cast<String, dynamic>()).toList();
      err = null;
    } catch (e) { err = e.toString(); }
    if (mounted) setState(() => loaded = true);
  }

  Future<void> _rename(Map<String, dynamic> d) async {
    final c = TextEditingController(text: (d['label'] ?? '').toString());
    final name = await showDialog<String>(context: context, builder: (x) => AlertDialog(
      title: const Text('Name this device'),
      content: TextField(controller: c, autofocus: true, textCapitalization: TextCapitalization.sentences, decoration: const InputDecoration(hintText: 'Living room TV')),
      actions: [TextButton(onPressed: () => Navigator.pop(x), child: const Text('Cancel')), FilledButton(onPressed: () => Navigator.pop(x, c.text.trim()), child: const Text('Save'))]));
    if (name == null || name.isEmpty) return;
    try { await widget.api.labelDevice(d['ip'].toString(), name); await _load(); } catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  /// The admin password is typed into an obscured field, sent once to the node, and never kept or shown.
  Future<bool> _signIn() async {
    final c = TextEditingController();
    final go = await showDialog<bool>(context: context, builder: (x) => AlertDialog(
      title: const Text('Admin sign-in'),
      content: Column(mainAxisSize: MainAxisSize.min, children: [
        const Text('Cutting a device off from the internet needs the Security Center admin password.'),
        const SizedBox(height: 12),
        TextField(controller: c, autofocus: true, obscureText: true, autocorrect: false, enableSuggestions: false, decoration: const InputDecoration(labelText: 'Admin password')),
      ]),
      actions: [TextButton(onPressed: () => Navigator.pop(x, false), child: const Text('Cancel')), FilledButton(onPressed: () => Navigator.pop(x, true), child: const Text('Sign in'))]));
    if (go != true || c.text.isEmpty) return false;
    try { await admin.signIn(c.text); if (mounted) setState(() {}); return true; }
    catch (e) { if (mounted) setState(() => err = e.toString()); return false; }
  }

  Future<void> _quarantine(Map<String, dynamic> d, bool on) async {
    if (!admin.signedIn && !await _signIn()) return;
    if (!mounted) return;
    if (on) {
      final ok = await showDialog<bool>(context: context, builder: (x) => AlertDialog(
        title: Text('Cut off ${(d['label'] ?? d['ip']).toString()}?'),
        content: const Text('It will not be able to reach the internet until you switch this back. Use it when a device starts behaving strangely.'),
        actions: [TextButton(onPressed: () => Navigator.pop(x, false), child: const Text('Cancel')), FilledButton(onPressed: () => Navigator.pop(x, true), child: const Text('Cut it off'))]));
      if (ok != true) return;
    }
    try { await admin.quarantine(d['ip'].toString(), on); await _load(); } catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Scaffold(
      appBar: AppBar(title: const Text('Home devices')),
      body: RefreshIndicator(onRefresh: _load, child: ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 32), children: [
        Panel(child: Text('Every TV, camera, speaker and plug on your home network. Green means it is talking to the places it always has; '
            'amber means it started reaching new places; red means it is cut off. Give each one a name so a warning makes sense.', style: t.bodyLarge)),
        if (adminReady && !admin.signedIn) Padding(padding: const EdgeInsets.only(top: 10), child: Text(
            'Renaming works for everyone. To cut a device off, the admin password is asked for once.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
        if (err != null) Padding(padding: const EdgeInsets.only(top: 12), child: Text(err!, style: t.bodyLarge?.copyWith(color: Risk.caution))),
        const SectionHeader('Devices'),
        if (loaded && devices.isEmpty) Padding(padding: const EdgeInsets.symmetric(vertical: 16), child: Text(
            'No devices seen yet. They appear as soon as they use the home node for their internet lookups.', style: t.bodyLarge, textAlign: TextAlign.center)),
        for (final d in devices) Padding(padding: const EdgeInsets.only(bottom: 10), child: _DeviceRow(d: d, onRename: () => _rename(d), onQuarantine: (v) => _quarantine(d, v))),
      ])));
  }
}

class _DeviceRow extends StatelessWidget {
  final Map<String, dynamic> d; final VoidCallback onRename; final ValueChanged<bool> onQuarantine;
  const _DeviceRow({required this.d, required this.onRename, required this.onQuarantine});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final color = _light(d);
    final q = d['quarantined'] == true;
    final label = (d['label'] ?? '').toString().trim();
    final vendor = (d['vendor'] ?? '').toString().trim();
    final anomalies = ((d['anomalies'] ?? d['new_destinations']) as num?)?.toInt() ?? 0;
    final seen = d['last_seen'];
    final seenSec = seen is num ? (seen > 1e11 ? seen / 1000 : seen) : null;
    return Panel(padding: const EdgeInsets.fromLTRB(18, 12, 10, 12), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Icon(Icons.circle, size: 14, color: color), const SizedBox(width: 12),
        Expanded(child: Text(label.isNotEmpty ? label : vendor.isNotEmpty ? '$vendor device' : d['ip'].toString(), style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700))),
        IconButton(icon: const Icon(Icons.edit_outlined), tooltip: 'Rename', onPressed: onRename),
      ]),
      Text([d['ip'].toString(), if (vendor.isNotEmpty && label.isNotEmpty) vendor, if (seenSec != null) 'seen ${timeAgo(seenSec)}',
            if (d['baseline'] == true || d['learning'] == true) 'still learning its habits'].join(' · '), style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
      if (anomalies > 0 && !q) Padding(padding: const EdgeInsets.only(top: 4), child: Text('Started talking to $anomalies new place${anomalies == 1 ? '' : 's'}.', style: t.bodyMedium?.copyWith(color: Risk.caution, fontWeight: FontWeight.w600))),
      SwitchListTile(contentPadding: EdgeInsets.zero, dense: true, value: q, onChanged: onQuarantine,
          title: Text(q ? 'Cut off from the internet (switch off to reconnect)' : 'Cut off from the internet', style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w600, color: q ? Risk.danger : null))),
    ]));
  }
}
