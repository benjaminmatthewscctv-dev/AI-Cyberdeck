// Area 1: devices on the home network, as the house resolver sees them. Rename is for everyone;
// cutting a device off (quarantine) is an admin decision and goes through the admin session.
// Part 3 adds: which Wi-Fi network a device sits on and the gap when a camera is on the main network (#16/#17),
// a consent toggle for the one-time factory-password check (#18, admin), a firmware version the person types (#18),
// an "It left the house" offboarding button with the node's checklist (#19), and the router checks screen (admin).
import 'package:flutter/material.dart';
import 'admin_api.dart';
import 'api.dart';
import 'router_screen.dart';
import 'theme.dart';

Color _light(Map<String, dynamic> d) {
  final s = (d['light'] ?? d['status'] ?? d['level'] ?? '').toString();
  if (d['quarantined'] == true) return Risk.danger;
  return switch (s) { 'red' || 'danger' => Risk.danger, 'amber' || 'yellow' || 'warning' || 'caution' => Risk.caution, 'green' || 'ok' || 'clear' => Risk.ok, _ => Risk.ok };
}

String _s(dynamic v) => (v ?? '').toString().trim();

/// Gaps for one device, whichever shape the node uses: a list of strings/maps, or a single `gap` text.
List<String> deviceGaps(Map<String, dynamic> d) {
  final out = <String>[];
  final g = d['gaps'] ?? d['gap'];
  if (g is List) { for (final x in g) { out.add(x is Map ? _s(x['text'] ?? x['fix'] ?? x['why']) : _s(x)); } }
  if (g is String) out.add(g);
  if (g is Map) out.add(_s(g['text'] ?? g['fix'] ?? g['why']));
  if (d['default_login_works'] == true && !out.any((x) => x.toLowerCase().contains('factory'))) out.add('Change the factory password on this ${_s(d['vendor']).isNotEmpty ? _s(d['vendor']) : ''} device'.replaceAll('  ', ' '));
  final adv = d['advisory'] ?? d['cve'];
  if (adv is Map) out.add([_s(adv['id']), _s(adv['fix'] ?? adv['text'])].where((s) => s.isNotEmpty).join(': '));
  return out.where((s) => s.isNotEmpty).toList();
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

  /// #18: the firmware version printed in the device's own app or on its label. The node matches it against its advisory table.
  Future<void> _firmware(Map<String, dynamic> d) async {
    final c = TextEditingController(text: _s(d['firmware']));
    final v = await showDialog<String>(context: context, builder: (x) => AlertDialog(
      title: const Text('Firmware version'),
      content: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
        const Text('Open the device\'s own app (or look on its label) and copy the software or firmware version here. Your node checks it against known problems and tells you if an update matters.'),
        const SizedBox(height: 12),
        TextField(controller: c, autofocus: true, autocorrect: false, decoration: const InputDecoration(hintText: '4.36.9.139')),
      ]),
      actions: [TextButton(onPressed: () => Navigator.pop(x), child: const Text('Cancel')), FilledButton(onPressed: () => Navigator.pop(x, c.text.trim()), child: const Text('Save'))]));
    if (v == null || v.isEmpty) return;
    try { await widget.api.deviceFirmware(d['ip'].toString(), v); await _load(); } catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  /// #19: the device left the house (sold, given away, a phone that was replaced). The node marks it, cuts it off and answers with the steps.
  Future<void> _offboard(Map<String, dynamic> d) async {
    final name = _s(d['label']).isNotEmpty ? _s(d['label']) : _s(d['ip']);
    final ok = await showDialog<bool>(context: context, builder: (x) => AlertDialog(
      title: Text('Has $name left the house?'),
      content: const Text('Use this when a device is sold, given away, lost or replaced. It is cut off from the home network and hidden from this list, '
          'and you get the short list of things to do so it cannot still reach your accounts.'),
      actions: [TextButton(onPressed: () => Navigator.pop(x, false), child: const Text('Cancel')), FilledButton(onPressed: () => Navigator.pop(x, true), child: const Text('Yes, it left'))]));
    if (ok != true || !mounted) return;
    try {
      final r = await widget.api.offboardDevice(d['ip'].toString());
      await _load();
      if (!mounted) return;
      final steps = ((r['checklist'] ?? r['steps']) as List?)?.map((e) => e is Map ? _s(e['text'] ?? e['title'] ?? e['step']) : _s(e)).where((s) => s.isNotEmpty).toList() ?? const [];
      await showDialog<void>(context: context, builder: (x) => AlertDialog(
        title: Text('$name is off the network'),
        content: SingleChildScrollView(child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(steps.isEmpty ? (_s(r['message']).isNotEmpty ? _s(r['message']) : 'Factory-reset it, remove it from your accounts and forget the Wi-Fi password on it.') : 'Before it goes:'),
          for (final s in steps) Padding(padding: const EdgeInsets.only(top: 8), child: Text('• $s')),
        ])),
        actions: [FilledButton(onPressed: () => Navigator.pop(x), child: const Text('Done'))]));
    } catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  /// The admin password is typed into an obscured field, sent once to the node, and never kept or shown.
  Future<bool> _signIn(String why) async {
    final c = TextEditingController();
    final go = await showDialog<bool>(context: context, builder: (x) => AlertDialog(
      title: const Text('Admin sign-in'),
      content: Column(mainAxisSize: MainAxisSize.min, children: [
        Text('$why needs the Security Center admin password.'),
        const SizedBox(height: 12),
        TextField(controller: c, autofocus: true, obscureText: true, autocorrect: false, enableSuggestions: false, decoration: const InputDecoration(labelText: 'Admin password')),
      ]),
      actions: [TextButton(onPressed: () => Navigator.pop(x, false), child: const Text('Cancel')), FilledButton(onPressed: () => Navigator.pop(x, true), child: const Text('Sign in'))]));
    if (go != true || c.text.isEmpty) return false;
    try { await admin.signIn(c.text); if (mounted) setState(() {}); return true; }
    catch (e) { if (mounted) setState(() => err = e.toString()); return false; }
  }

  Future<void> _quarantine(Map<String, dynamic> d, bool on) async {
    if (!admin.signedIn && !await _signIn('Cutting a device off from the internet')) return;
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

  /// #18: consent for the one-time factory-default login check against the device's own LAN page.
  Future<void> _consent(Map<String, dynamic> d, bool on) async {
    if (!admin.signedIn && !await _signIn('Allowing the one-time factory-password check')) return;
    if (!mounted) return;
    if (on) {
      final ok = await showDialog<bool>(context: context, builder: (x) => AlertDialog(
        title: const Text('Try the factory password once?'),
        content: Text('Your node will try only the maker\'s published factory login on ${_s(d['label']).isNotEmpty ? _s(d['label']) : 'this device'}\'s own sign-in page, '
            'on your home network, one time. If it works, anyone on the internet who finds the device could get in too, and you will be told to change it. Nothing else is tried.'),
        actions: [TextButton(onPressed: () => Navigator.pop(x, false), child: const Text('Cancel')), FilledButton(onPressed: () => Navigator.pop(x, true), child: const Text('Yes, check it once'))]));
      if (ok != true) return;
    }
    try { await admin.deviceConsent(d['ip'].toString(), on); await _load(); } catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  Future<void> _router() async {
    if (!admin.signedIn && !await _signIn('Reading the router checks')) return;
    if (!mounted) return;
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => RouterChecklistScreen(admin: admin)));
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
            'Renaming, firmware and "it left the house" work for everyone. Cutting a device off, the factory-password check and the router checks ask for the admin password once.',
            style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
        const SizedBox(height: 10),
        Panel(onTap: _router, child: Row(children: [
          Icon(Icons.router_outlined, color: cs.primary, size: 28), const SizedBox(width: 14),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('Router checks', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700)),
            Text('Guest network, UPnP, remote admin, firmware, open ports (admin)', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
          ])),
          const Icon(Icons.chevron_right),
        ])),
        if (err != null) Padding(padding: const EdgeInsets.only(top: 12), child: Text(err!, style: t.bodyLarge?.copyWith(color: Risk.caution))),
        const SectionHeader('Devices'),
        if (loaded && devices.isEmpty) Padding(padding: const EdgeInsets.symmetric(vertical: 16), child: Text(
            'No devices seen yet. They appear as soon as they use the home node for their internet lookups.', style: t.bodyLarge, textAlign: TextAlign.center)),
        for (final d in devices) Padding(padding: const EdgeInsets.only(bottom: 10), child: _DeviceRow(d: d, onRename: () => _rename(d), onQuarantine: (v) => _quarantine(d, v),
            onConsent: (v) => _consent(d, v), onFirmware: () => _firmware(d), onOffboard: () => _offboard(d))),
      ])));
  }
}

class _DeviceRow extends StatelessWidget {
  final Map<String, dynamic> d; final VoidCallback onRename, onFirmware, onOffboard; final ValueChanged<bool> onQuarantine, onConsent;
  const _DeviceRow({required this.d, required this.onRename, required this.onQuarantine, required this.onConsent, required this.onFirmware, required this.onOffboard});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final color = _light(d);
    final q = d['quarantined'] == true;
    final label = _s(d['label']);
    final vendor = _s(d['vendor']);
    final anomalies = ((d['anomalies'] ?? d['new_destinations']) as num?)?.toInt() ?? 0;
    final seen = d['last_seen'];
    final seenSec = seen is num ? (seen > 1e11 ? seen / 1000 : seen) : null;
    final ssid = _s(d['ssid']); final network = _s(d['network']);
    final firmware = _s(d['firmware']);
    final consent = d['consent'] == true || (d['consent'] is Map && (d['consent'] as Map)['checks'] == true) || d['checks_consent'] == true;
    final checked = d['default_credential_checked'] == true || d['default_login_works'] != null;
    final gaps = deviceGaps(d);
    return Panel(padding: const EdgeInsets.fromLTRB(18, 12, 10, 12), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Icon(Icons.circle, size: 14, color: color), const SizedBox(width: 12),
        Expanded(child: Text(label.isNotEmpty ? label : vendor.isNotEmpty ? '$vendor device' : d['ip'].toString(), style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700))),
        IconButton(icon: const Icon(Icons.edit_outlined), tooltip: 'Rename', onPressed: onRename),
        PopupMenuButton<String>(tooltip: 'More', onSelected: (v) { if (v == 'firmware') onFirmware(); if (v == 'left') onOffboard(); }, itemBuilder: (_) => const [
          PopupMenuItem(value: 'firmware', child: ListTile(leading: Icon(Icons.memory_outlined), title: Text('Firmware version'))),
          PopupMenuItem(value: 'left', child: ListTile(leading: Icon(Icons.logout), title: Text('It left the house'))),
        ]),
      ]),
      Text([d['ip'].toString(), if (vendor.isNotEmpty && label.isNotEmpty) vendor, if (seenSec != null) 'seen ${timeAgo(seenSec)}',
            if (d['baseline'] == true || d['learning'] == true) 'still learning its habits'].join(' · '), style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
      if (ssid.isNotEmpty || network.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 2), child: Row(children: [
        Icon(Icons.wifi, size: 16, color: cs.onSurfaceVariant), const SizedBox(width: 6),
        Expanded(child: Text([if (ssid.isNotEmpty) 'Wi-Fi "$ssid"', if (network.isNotEmpty) '$network network'].join(' · '), style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
      ])),
      if (firmware.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 2), child: Text('Firmware $firmware', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
      if (anomalies > 0 && !q) Padding(padding: const EdgeInsets.only(top: 4), child: Text('Started talking to $anomalies new place${anomalies == 1 ? '' : 's'}.', style: t.bodyMedium?.copyWith(color: Risk.caution, fontWeight: FontWeight.w600))),
      for (final g in gaps) Padding(padding: const EdgeInsets.only(top: 4), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        const Padding(padding: EdgeInsets.only(top: 2, right: 6), child: Icon(Icons.arrow_circle_right_outlined, size: 18, color: Risk.caution)),
        Expanded(child: Text(g, style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w600))),
      ])),
      SwitchListTile(contentPadding: EdgeInsets.zero, dense: true, value: q, onChanged: onQuarantine,
          title: Text(q ? 'Cut off from the internet (switch off to reconnect)' : 'Cut off from the internet', style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w600, color: q ? Risk.danger : null))),
      SwitchListTile(contentPadding: EdgeInsets.zero, dense: true, value: consent, onChanged: onConsent,
          title: Text('Factory-password check (once, with permission)', style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w600)),
          subtitle: Text(consent ? (checked ? (d['default_login_works'] == true ? 'The factory password still works. Change it in the device\'s app.' : 'Checked: the factory password no longer works.') : 'Allowed; the node checks on its next pass.')
              : 'Lets the node try the maker\'s factory login on this device one time', style: t.bodySmall)),
    ]));
  }
}
