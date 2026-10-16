// Part 3 #11: the keep / delete card for an app that was just installed. InstallGuard.kt watched the install,
// read the new app's permissions and installer, asked the node (/api/f/downloads/scan, kind "apk") and queued
// the verdict; this screen shows it and records the decision. Delete opens Android's own uninstall screen.
import 'package:flutter/material.dart';
import 'api.dart';
import 'phone_guard.dart';
import 'theme.dart';

String _s(dynamic v) => (v ?? '').toString().trim();

Color verdictColor(String v) => switch (v.toLowerCase()) {
  'danger' || 'block' || 'bad' => Risk.danger, 'warn' || 'warning' || 'suspicious' || 'caution' => Risk.caution, 'ok' || 'safe' || 'clean' || 'allow' => Risk.ok, _ => Risk.caution };

String verdictWords(String v, String label) => switch (v.toLowerCase()) {
  'danger' || 'block' || 'bad' => '$label asks for powers scam apps use',
  'warn' || 'warning' || 'suspicious' || 'caution' => '$label is worth a second look',
  'ok' || 'safe' || 'clean' || 'allow' => '$label looks ordinary',
  _ => 'About $label' };

class AppInstallCardScreen extends StatefulWidget {
  final Api api;
  /// The queued card: id, package, label, verdict, advice, findings[], permissions[], installer, signed_by_store.
  final Map<String, dynamic> card;
  const AppInstallCardScreen({super.key, required this.api, required this.card});
  @override
  State<AppInstallCardScreen> createState() => _AppInstallCardScreenState();
}

class _AppInstallCardScreenState extends State<AppInstallCardScreen> {
  String? decided, err; bool busy = false;

  Future<void> _decide(String d) async {
    setState(() { busy = true; err = null; });
    final id = widget.card['id'];
    if (id != null && _s(id).isNotEmpty && widget.api.linked) {
      try { await widget.api.downloadDecision(id, d); } catch (e) { err = e.toString(); }
    }
    if (d == 'delete') await PhoneGuard.uninstall(_s(widget.card['package']));
    if (mounted) setState(() { busy = false; decided = d; });
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final c = widget.card;
    final label = _s(c['label']).isNotEmpty ? _s(c['label']) : _s(c['package']);
    final verdict = _s(c['verdict']);
    final color = verdictColor(verdict);
    final findings = ((c['findings'] as List?) ?? const []).map(findingWords).where((s) => s.isNotEmpty).toList();
    final perms = ((c['permissions'] as List?) ?? const []).map((e) => _s(e)).where((s) => s.isNotEmpty).toList();
    final installer = _s(c['installer']);
    final fromStore = c['signed_by_store'] == true;
    return Scaffold(
      appBar: AppBar(title: const Text('A new app was installed')),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        Panel(color: color.withValues(alpha: .14), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Icon(color == Risk.ok ? Icons.check_circle_outline : Icons.warning_amber_rounded, color: color, size: 30), const SizedBox(width: 12),
            Expanded(child: Text(verdictWords(verdict, label), style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800, color: color))),
          ]),
          if (_s(c['advice']).isNotEmpty) Padding(padding: const EdgeInsets.only(top: 10), child: Text(_s(c['advice']), style: t.bodyLarge)),
          if (_s(c['advice']).isEmpty && color != Risk.ok) Padding(padding: const EdgeInsets.only(top: 10), child: Text(
              'If someone on the phone told you to install this, hang up and delete it. Nobody honest needs you to install an app to help you.', style: t.bodyLarge)),
        ])),
        const SizedBox(height: 12),
        Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Where it came from', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
          const SizedBox(height: 4),
          Text(fromStore ? 'Installed from the Play Store.' : installer.isNotEmpty ? 'Installed by $installer, not the Play Store. Apps that arrive by link or download skip the store\'s checks.'
              : 'Not installed from the Play Store. Apps that arrive by link or download skip the store\'s checks.', style: t.bodyMedium),
          if (findings.isNotEmpty) ...[
            const SizedBox(height: 12),
            Text('What stood out', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
            for (final f in findings) Padding(padding: const EdgeInsets.only(top: 4), child: Text('• $f', style: t.bodyMedium)),
          ],
          if (perms.isNotEmpty) ...[
            const SizedBox(height: 12),
            Text('Powers it asks for', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
            const SizedBox(height: 4),
            Text(perms.map(permissionWords).toSet().join(', '), style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
          ],
        ])),
        const SizedBox(height: 16),
        if (err != null) Padding(padding: const EdgeInsets.only(bottom: 10), child: Text(err!, style: t.bodyMedium?.copyWith(color: Risk.caution))),
        if (decided == null) Row(children: [
          Expanded(child: FilledButton(style: FilledButton.styleFrom(backgroundColor: Risk.danger, foregroundColor: Colors.white),
              onPressed: busy ? null : () => _decide('delete'), child: const Text('Delete it'))),
          const SizedBox(width: 10),
          Expanded(child: OutlinedButton(onPressed: busy ? null : () => _decide('keep'), child: const Text('Keep it'))),
        ]) else Panel(color: Risk.ok.withValues(alpha: .13), child: Text(decided == 'delete'
            ? 'Android is asking you to confirm the removal. If you changed your mind, just cancel there.'
            : 'Kept. Your node notes it and watches what it reaches out to for a day.', style: t.bodyLarge)),
        const SizedBox(height: 8),
        TextButton.icon(onPressed: () => PhoneGuard.openAppInfo(_s(c['package'])), icon: const Icon(Icons.info_outline), label: const Text('Open Android\'s app info')),
      ]));
  }
}

/// One finding from the node ({what, detail, weight}) or the phone (a plain string) as one line.
String findingWords(dynamic e) {
  if (e is! Map) return _s(e);
  final what = _s(e['what'] ?? e['text'] ?? e['why'] ?? e['label']);
  final detail = _s(e['detail']);
  return detail.isEmpty ? what : what.isEmpty ? detail : '$what. $detail';
}

/// Android permission names in a grandparent's words.
String permissionWords(String p) {
  final n = p.split('.').last.toUpperCase();
  return switch (n) {
    'BIND_ACCESSIBILITY_SERVICE' => 'see and tap everything on the screen',
    'SYSTEM_ALERT_WINDOW' => 'draw over other apps',
    'READ_SMS' || 'RECEIVE_SMS' => 'read your text messages',
    'SEND_SMS' => 'send texts',
    'READ_CONTACTS' => 'read your contacts',
    'READ_CALL_LOG' => 'read your call history',
    'RECORD_AUDIO' => 'use the microphone',
    'CAMERA' => 'use the camera',
    'ACCESS_FINE_LOCATION' || 'ACCESS_COARSE_LOCATION' => 'know where you are',
    'BIND_DEVICE_ADMIN' => 'act as a device administrator',
    'BIND_VPN_SERVICE' => 'route your internet through itself',
    'REQUEST_INSTALL_PACKAGES' => 'install other apps',
    'BIND_NOTIFICATION_LISTENER_SERVICE' => 'read your notifications',
    'READ_PHONE_STATE' || 'READ_PHONE_NUMBERS' => 'read your phone number and status',
    'CALL_PHONE' => 'make calls',
    'INTERNET' => 'use the internet',
    _ => n.toLowerCase().replaceAll('_', ' '),
  };
}
