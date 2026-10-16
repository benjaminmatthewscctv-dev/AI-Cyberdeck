// Part 3 #16/#17: the router checklist (admin). GET /api/f/net/audit → router_checks {id|name: {ok, why, fix}}
// plus whatever the node says about its UniFi link. Unconfigured nodes say so in plain words.
import 'package:flutter/material.dart';
import 'admin_api.dart';
import 'theme.dart';

const kRouterCheckWords = {
  'guest_isolation_on': 'Guests cannot see your other devices',
  'upnp_off': 'Devices cannot open holes in the router by themselves (UPnP off)',
  'wan_admin_off': 'The router cannot be managed from the internet',
  'firmware_current': 'The router\'s software is up to date',
  'no_iot_port_forwards': 'No camera or gadget is reachable from the internet',
};

String _s(dynamic v) => (v ?? '').toString().trim();

/// router_checks as a map by id or a list of {id, ok, why, fix} → a list of maps with an id.
List<Map<String, dynamic>> routerChecksOf(dynamic v) {
  final out = <Map<String, dynamic>>[];
  if (v is Map) { for (final e in v.entries) { final x = e.value; out.add({'id': e.key.toString(), if (x is Map) ...x.cast<String, dynamic>(), if (x is bool) 'ok': x}); } }
  if (v is List) { for (final x in v) { if (x is Map) out.add(x.cast<String, dynamic>()); } }
  return out;
}

class RouterChecklistScreen extends StatefulWidget {
  final AdminApi admin;
  const RouterChecklistScreen({super.key, required this.admin});
  @override
  State<RouterChecklistScreen> createState() => _RouterChecklistScreenState();
}

class _RouterChecklistScreenState extends State<RouterChecklistScreen> {
  Map<String, dynamic>? r; String? err;
  @override
  void initState() { super.initState(); _load(); }
  Future<void> _load() async {
    try { r = await widget.admin.netAudit(); err = null; } catch (e) { err = e.toString(); }
    if (mounted) setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final checks = routerChecksOf(r?['router_checks'] ?? r?['checks']);
    final configured = r == null || (r!['configured'] != false && _s(r!['status']) != 'unconfigured');
    final passing = checks.where((c) => c['ok'] == true).length;
    final when = r?['ts'] ?? r?['checked_at'] ?? r?['last_run'];
    final cl = r?['clients'] ?? r?['devices'];
    final clients = cl is List ? cl.length : cl is num ? cl.toInt() : null;
    return Scaffold(
      appBar: AppBar(title: const Text('Router checks')),
      body: RefreshIndicator(onRefresh: _load, child: ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 32), children: [
        Panel(child: Text('Once a week the node reads your router\'s settings (read-only) and checks the five things that keep a stranger '
            'out of the house network. Anything that fails comes with the fix to do in the router app.', style: t.bodyLarge)),
        if (err != null) Padding(padding: const EdgeInsets.only(top: 12), child: Text(err!, style: t.bodyMedium?.copyWith(color: Risk.caution))),
        if (r != null && !configured) Padding(padding: const EdgeInsets.only(top: 12), child: Panel(color: Risk.caution.withValues(alpha: .13), child: Text(
            _s(r!['how'] ?? r!['message'] ?? r!['detail']).isNotEmpty ? _s(r!['how'] ?? r!['message'] ?? r!['detail'])
                : 'The node is not connected to the router yet. Whoever looks after Security Center adds the router address and a read-only key on the PC.',
            style: t.bodyLarge))),
        if (r != null && configured) ...[
          SectionHeader(checks.isEmpty ? 'Checks' : '$passing of ${checks.length} checks pass'),
          Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: [
            if (checks.isEmpty) Padding(padding: const EdgeInsets.all(14), child: Text('The first weekly audit has not run yet.', style: t.bodyLarge)),
            for (final c in checks) ListTile(
              leading: Icon(c['ok'] == true ? Icons.check_circle_outline : Icons.cancel_outlined, color: c['ok'] == true ? Risk.ok : Risk.caution),
              title: Text(kRouterCheckWords[_s(c['id'])] ?? _s(c['label'] ?? c['name'] ?? c['id']).replaceAll('_', ' '), style: const TextStyle(fontWeight: FontWeight.w600)),
              subtitle: (_s(c['why']).isNotEmpty || (_s(c['fix']).isNotEmpty && c['ok'] != true))
                  ? Text([if (_s(c['why']).isNotEmpty) _s(c['why']), if (c['ok'] != true && _s(c['fix']).isNotEmpty) 'Fix: ${_s(c['fix'])}'].join('\n')) : null,
              isThreeLine: c['ok'] != true && _s(c['why']).isNotEmpty && _s(c['fix']).isNotEmpty),
          ])),
          if (when != null || clients != null) Padding(padding: const EdgeInsets.only(top: 10), child: Text(
              [if (when is num) 'Last audit ${timeAgo(when)}', if (clients != null) '$clients device${clients == 1 ? '' : 's'} seen on the router'].join(' · '),
              style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
        ],
      ])));
  }
}
