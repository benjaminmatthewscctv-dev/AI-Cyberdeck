import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:mobile_scanner/mobile_scanner.dart';
import 'package:permission_handler/permission_handler.dart';
import 'api.dart';
import 'caller_id.dart';
import 'cues.dart';
import 'listen_along.dart';
import 'updater.dart';
import 'calls.dart';
import 'learned_cues.dart';
import 'testing_phase.dart';
import 'dart:async';

void main() => runApp(const SecurityCenterApp());

class SecurityCenterApp extends StatelessWidget {
  const SecurityCenterApp({super.key});
  @override
  Widget build(BuildContext context) => MaterialApp(
    title: 'Security Center',
    theme: ThemeData(colorSchemeSeed: const Color(0xFF16233A), useMaterial3: true,
        textTheme: Typography.blackMountainView.apply(fontSizeFactor: 1.12)),
    darkTheme: ThemeData(colorSchemeSeed: const Color(0xFF16233A), brightness: Brightness.dark, useMaterial3: true,
        textTheme: Typography.whiteMountainView.apply(fontSizeFactor: 1.12)),
    home: const Home());
}

class Home extends StatefulWidget {
  const Home({super.key});
  @override
  State<Home> createState() => _HomeState();
}

class _HomeState extends State<Home> with WidgetsBindingObserver {
  final api = Api();
  late final CallerId callerId = CallerId(api);
  late final Updater updater = Updater(api);
  final calls = CallStore();
  bool ready = false;
  int _tab = 0;
  UpdateInfo? update;
  Timer? _updateTimer;

  @override
  void initState() {
    super.initState();
    api.load().then((_) { setState(() => ready = true); _checkUpdate(); });
    CallerId.bind(_onIncoming);
    WidgetsBinding.instance.addObserver(this);
    LearnedCues.loadCached();
    calls.load().then((_) async {
      final id = await CallStore.bindOpen(_openCall);          // launched from a "Transcribe" notification
      if (id != null) _openCall(id);
      if (await Permission.notification.isDenied) await Permission.notification.request();
    });
    _updateTimer = Timer.periodic(const Duration(hours: 6), (_) => _checkUpdate());
  }

  @override
  void dispose() { _updateTimer?.cancel(); WidgetsBinding.instance.removeObserver(this); super.dispose(); }

  @override
  void didChangeAppLifecycleState(AppLifecycleState s) { if (s == AppLifecycleState.resumed) calls.sync(); }

  /// A suspect call's notification was tapped: show the Calls tab and start transcribing that call.
  Future<void> _openCall(String id) async {
    await calls.sync();
    final c = calls.byId(id);
    if (!mounted || c == null) return;
    setState(() => _tab = 3);
    await _transcribe(c);
  }

  /// Listen along for one call and keep the redacted transcript with it in the Calls list.
  Future<CallState?> _transcribe(SuspectCall c) async {
    final started = DateTime.now();
    final r = await Navigator.of(context).push<CallState>(MaterialPageRoute(builder: (_) => ListenAlongScreen(api: api, number: c.number)));
    if (r != null) {
      await calls.attach(c, transcript: List.of(r.transcript), score: r.score,
          cues: r.cues.map((x) => x.label).toSet().toList(), listenedSec: DateTime.now().difference(started).inSeconds);
    }
    return r;
  }

  Future<void> _checkUpdate() async {
    LearnedCues.refresh(api);                                   // approved scam phrases from the node
    final u = await updater.check();
    if (!mounted) return;
    setState(() => update = u);
    if (u != null && u.mandatory) _showUpdate(u, force: true);
  }

  void _showUpdate(UpdateInfo u, {bool force = false}) {
    showDialog(context: context, barrierDismissible: !force, builder: (_) => _UpdateDialog(updater: updater, info: u, force: force));
  }

  /// Android: decide on an incoming number in <1 s.
  Future<Map<String, dynamic>> _onIncoming(String number) async {
    try {
      final r = await api.lookup(number).timeout(const Duration(milliseconds: 900));
      final cat = r['category'] as String;
      final conf = (r['confidence'] as num).toInt();
      return {'action': cat == 'scam' && conf >= 70 ? 'reject' : (cat == 'spam' || cat == 'robocall') ? 'silence' : 'allow',
              'label': cat == 'unknown' ? '' : 'Security Center: reported $cat', 'category': cat};
    } catch (_) { return {'action': 'allow', 'label': '', 'category': 'unknown'}; }
  }

  @override
  Widget build(BuildContext context) {
    if (!ready) return const Scaffold(body: Center(child: CircularProgressIndicator()));
    final pages = [_HomeTab(api: api, callerId: callerId, update: update, onUpdate: () => _showUpdate(update!),
                       onListen: () => _transcribe(calls.manual(''))),
                   _CheckTab(api: api), _SettingsTab(api: api, updater: updater, onSaved: () { setState(() {}); _checkUpdate(); }, onCheck: _checkUpdate),
                   CallsTab(store: calls, api: api, onTranscribe: (c) => _transcribe(c))];
    return Scaffold(
      body: pages[_tab],
      bottomNavigationBar: NavigationBar(selectedIndex: _tab, onDestinationSelected: (i) => setState(() => _tab = i),
        destinations: const [
          NavigationDestination(icon: Icon(Icons.shield_outlined), selectedIcon: Icon(Icons.shield), label: 'Protect'),
          NavigationDestination(icon: Icon(Icons.search), label: 'Check a site'),
          NavigationDestination(icon: Icon(Icons.settings_outlined), selectedIcon: Icon(Icons.settings), label: 'Settings'),
          NavigationDestination(icon: Icon(Icons.phone_in_talk_outlined), selectedIcon: Icon(Icons.phone_in_talk), label: 'Calls'),
        ]),
    );
  }
}

// ------------------------------------------------------------------ Protect tab
class _HomeTab extends StatelessWidget {
  final Api api; final CallerId callerId; final UpdateInfo? update; final VoidCallback onUpdate;
  final Future<CallState?> Function() onListen;
  const _HomeTab({required this.api, required this.callerId, required this.update, required this.onUpdate, required this.onListen});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    return SafeArea(child: ListView(padding: const EdgeInsets.all(20), children: [
      Text('Security Center', style: t.headlineMedium?.copyWith(fontWeight: FontWeight.w700)),
      const SizedBox(height: 4),
      Text(api.linked ? 'Linked and protecting this phone' : 'Not linked yet. Open Settings to link.',
          style: t.bodyLarge?.copyWith(color: api.linked ? const Color(0xFF2F7D4F) : const Color(0xFF8A5F00))),
      if (update != null) ...[
        const SizedBox(height: 16),
        Card(color: Theme.of(context).colorScheme.primaryContainer, child: ListTile(
          leading: const Icon(Icons.system_update), title: Text('Update available: ${update!.label}'),
          subtitle: update!.notes.isNotEmpty ? Text(update!.notes, maxLines: 2, overflow: TextOverflow.ellipsis) : null,
          trailing: FilledButton(onPressed: onUpdate, child: const Text('Install')))),
      ],
      const SizedBox(height: 28),
      _BigAction(
        icon: Icons.hearing, title: 'Listen along to a call',
        body: 'On a call you are not sure about? Tap here, put the call on speaker, and I will warn you the moment it sounds like a scam.',
        label: 'Start listening',
        onTap: () async {
          final result = await onListen();                      // kept in the Calls list with its transcript
          if (result != null && context.mounted) _afterCall(context, result);
        }),
      const SizedBox(height: 16),
      _BigAction(
        icon: Icons.phone_disabled, title: 'Caller warnings',
        body: CallerId.isAndroid
          ? 'Scam numbers reported by other members are rejected before your phone rings.'
          : 'Numbers reported as scams show a warning label on the call screen.',
        label: CallerId.isAndroid ? 'Turn on call screening' : 'Turn on in Settings',
        onTap: () => callerId.requestRole()),
      const SizedBox(height: 16),
      _BigAction(
        icon: Icons.language, title: 'Safe browsing',
        body: 'Filters scam websites in every app on this phone. One-time setup, no extra app.',
        label: 'Set up filtering',
        onTap: () => showDialog(context: context, builder: (_) => _DnsDialog(server: api.server, token: api.token))),
      const SizedBox(height: 28),
      _Warnings(api: api),
      Text('The family safe word', style: t.titleLarge?.copyWith(fontWeight: FontWeight.w700)),
      const SizedBox(height: 6),
      Text('Agree on one word with your family. If anyone calls saying a relative is in trouble, ask for the word. '
           'Scammers who clone voices cannot know it.', style: t.bodyLarge),
    ]));
  }

  void _afterCall(BuildContext context, CallState s) {
    if (s.score < 25) return;
    showDialog(context: context, builder: (_) => AlertDialog(
      title: const Text('Report that call?'),
      content: Text('This call scored ${s.score}. Reporting the number warns other members. No recording is sent.'),
      actions: [
        TextButton(onPressed: () => Navigator.pop(context), child: const Text('Not now')),
        FilledButton(onPressed: () async {
          final n = await _askNumber(context);
          if (n != null && n.isNotEmpty) { try { await api.report(n, s.score >= 75 ? 'scam' : 'spam', s.score); } catch (_) {} }
          if (context.mounted) Navigator.pop(context);
        }, child: const Text('Report number')),
      ]));
  }

  Future<String?> _askNumber(BuildContext context) async {
    final c = TextEditingController();
    return showDialog<String>(context: context, builder: (_) => AlertDialog(
      title: const Text('Which number called?'),
      content: TextField(controller: c, keyboardType: TextInputType.phone, decoration: const InputDecoration(hintText: '(256) 555-0100')),
      actions: [FilledButton(onPressed: () => Navigator.pop(context, c.text), child: const Text('Done'))]));
  }
}

class _BigAction extends StatelessWidget {
  final IconData icon; final String title, body, label; final VoidCallback onTap;
  const _BigAction({required this.icon, required this.title, required this.body, required this.label, required this.onTap});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    return Card(child: Padding(padding: const EdgeInsets.all(18), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [Icon(icon, size: 28), const SizedBox(width: 10), Expanded(child: Text(title, style: t.titleLarge?.copyWith(fontWeight: FontWeight.w700)))]),
      const SizedBox(height: 8), Text(body, style: t.bodyLarge),
      const SizedBox(height: 14),
      FilledButton(onPressed: onTap, style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(52)), child: Text(label, style: const TextStyle(fontSize: 17))),
    ])));
  }
}

class _DnsDialog extends StatelessWidget {
  final String server, token;
  const _DnsDialog({required this.server, required this.token});
  @override
  Widget build(BuildContext context) {
    final host = Uri.tryParse(server)?.host ?? server;
    final doh = '$server/dns-query/$token';
    return AlertDialog(
      title: const Text('Safe browsing setup'),
      content: SingleChildScrollView(child: Text(CallerId.isAndroid
        ? 'Android: on your home Wi-Fi, Settings → Wi-Fi → your network → IP settings "Static" → DNS 1:\n\n$host\n\n'
          '(or set that address as the DNS server in your router, which covers every device at once). '
          'Away from home, install the WireGuard profile from the Security Center dashboard; Android "Private DNS" '
          'needs a DNS-over-TLS name, which a home node does not serve.'
        : 'iPhone: install the DNS profile from the Security Center dashboard (Devices → this phone → "Install profile"). '
          'It points Safari and every app at:\n\n$doh\n\nNothing else needs configuring.')),
      actions: [TextButton(onPressed: () => Navigator.pop(context), child: const Text('Got it'))]);
  }
}

// ------------------------------------------------------------------ Check tab
class _CheckTab extends StatefulWidget {
  final Api api;
  const _CheckTab({required this.api});
  @override
  State<_CheckTab> createState() => _CheckTabState();
}

class _CheckTabState extends State<_CheckTab> {
  final c = TextEditingController();
  Map<String, dynamic>? r; String? err; bool busy = false;
  Future<void> _go() async {
    setState(() { busy = true; err = null; r = null; });
    try { r = await widget.api.check(c.text.trim().startsWith('http') ? c.text.trim() : 'https://${c.text.trim()}'); }
    catch (e) { err = e.toString(); }
    setState(() => busy = false);
  }
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final action = r?['action'] as String?;
    final color = switch (action) { 'block' || 'hold' => const Color(0xFFA3231F), 'warn' => const Color(0xFF8A5F00), 'allow' => const Color(0xFF2F7D4F), _ => null };
    return SafeArea(child: ListView(padding: const EdgeInsets.all(20), children: [
      Text('Check a site or link', style: t.headlineMedium?.copyWith(fontWeight: FontWeight.w700)),
      const SizedBox(height: 8),
      Text('Someone sent you a link? Paste it here before you open it.', style: t.bodyLarge),
      const SizedBox(height: 16),
      TextField(controller: c, keyboardType: TextInputType.url, decoration: const InputDecoration(border: OutlineInputBorder(), hintText: 'paste the link'), onSubmitted: (_) => _go()),
      const SizedBox(height: 12),
      FilledButton(onPressed: busy || !widget.api.linked ? null : _go, style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(52)),
        child: Text(busy ? 'Checking…' : widget.api.linked ? 'Check it' : 'Link this phone first')),
      const SizedBox(height: 20),
      if (err != null) Text(err!, style: t.bodyLarge?.copyWith(color: const Color(0xFFA3231F))),
      if (r != null) Card(color: color?.withValues(alpha: .12), child: Padding(padding: const EdgeInsets.all(16), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(switch (action) { 'block' || 'hold' => 'Do not open this', 'warn' => 'Be careful with this', _ => 'Looks fine' },
             style: t.titleLarge?.copyWith(fontWeight: FontWeight.w700, color: color)),
        for (final reason in (r!['reasons'] as List? ?? [])) Padding(padding: const EdgeInsets.only(top: 6), child: Text('• $reason', style: t.bodyLarge)),
      ]))),
    ]));
  }
}

// ------------------------------------------------------------------ Settings tab
class _SettingsTab extends StatefulWidget {
  final Api api; final VoidCallback onSaved; final Updater updater; final Future<void> Function() onCheck;
  const _SettingsTab({required this.api, required this.onSaved, required this.updater, required this.onCheck});
  @override
  State<_SettingsTab> createState() => _SettingsTabState();
}

class _SettingsTabState extends State<_SettingsTab> {
  late final s = TextEditingController(text: widget.api.primary);
  late final b = TextEditingController(text: widget.api.backup);
  late final k = TextEditingController(text: widget.api.token);
  String status = '';
  Future<void> _save() async {
    try {
      await widget.api.save(s.text, k.text, backupAddr: b.text);
    } catch (e) { setState(() => status = e.toString()); return; }
    setState(() => status = 'Testing…');
    final each = await widget.api.testEach();
    final ok = each.values.where((v) => v == null).length;
    final lines = each.entries.map((e) => '${e.key}: ${e.value ?? 'linked'}').join('\n');
    setState(() => status = ok == 0 ? 'Not linked.\n$lines' : 'Linked (${ok == each.length ? 'all nodes' : '$ok of ${each.length} nodes'}).\n$lines');
    widget.onSaved();
  }
  Future<void> _scan() async {
    // The scanner needs the camera; Android only grants it when asked at runtime.
    final perm = await Permission.camera.request();
    if (!perm.isGranted) {
      if (!mounted) return;
      setState(() => status = perm.isPermanentlyDenied
          ? 'Camera permission is off for this app. Allow it in the phone settings, or type the address and link code below.'
          : 'Camera permission was not granted, so the code cannot be scanned. Type the address and link code below instead.');
      if (perm.isPermanentlyDenied) openAppSettings();
      return;
    }
    if (!mounted) return;
    final code = await Navigator.of(context).push<String>(MaterialPageRoute(builder: (_) => const _ScanScreen()));
    if (code == null) return;
    // QR payload from the dashboard: {"server": "...", "servers": ["primary", "backup"], "token": "gd_..."}
    try {
      final j = jsonDecode(code) as Map<String, dynamic>;
      final list = (j['servers'] as List?)?.map((e) => e.toString()).toList() ?? [j['server'].toString()];
      s.text = list.first; b.text = list.length > 1 ? list[1] : ''; k.text = j['token'].toString();
      await _save();
    } catch (_) { setState(() => status = 'That code is not a Security Center link code.'); }
  }
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    return SafeArea(child: ListView(padding: const EdgeInsets.all(20), children: [
      Text('Link this phone', style: t.headlineMedium?.copyWith(fontWeight: FontWeight.w700)),
      const SizedBox(height: 8),
      Text('In Security Center, open Devices and choose "Link a phone". Scan the code it shows, or type it in. '
           'With a backup address the phone keeps working when one node is away.', style: t.bodyLarge),
      if (widget.api.linked) Padding(padding: const EdgeInsets.only(top: 8), child: Text('Using: ${widget.api.server}', style: t.bodyMedium)),
      const SizedBox(height: 16),
      FilledButton.icon(onPressed: _scan, icon: const Icon(Icons.qr_code_scanner), label: const Text('Scan link code'), style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(52))),
      const SizedBox(height: 24),
      TextField(controller: s, decoration: const InputDecoration(labelText: 'Security Center address', border: OutlineInputBorder())),
      const SizedBox(height: 12),
      TextField(controller: b, decoration: const InputDecoration(labelText: 'Backup address (optional, the other node)', border: OutlineInputBorder())),
      const SizedBox(height: 12),
      TextField(controller: k, obscureText: true, decoration: const InputDecoration(labelText: 'Link code', border: OutlineInputBorder())),
      const SizedBox(height: 12),
      OutlinedButton(onPressed: _save, child: const Text('Save and test')),
      const SizedBox(height: 8), Text(status, style: t.bodyLarge),
      const SizedBox(height: 32),
      Text('App updates', style: t.titleLarge?.copyWith(fontWeight: FontWeight.w700)),
      const SizedBox(height: 6),
      FutureBuilder<String>(future: Updater.installedLabel(), builder: (_, s) => Text('Installed: ${s.data ?? '…'}${testingPhase ? ' (testing-phase build: plain http to home nodes allowed)' : ''}. New builds come from your Security Center node; the phone checks on start and every six hours.', style: t.bodyLarge)),
      const SizedBox(height: 8),
      OutlinedButton.icon(onPressed: () async { await widget.onCheck(); if (mounted) setState(() => status = 'Checked for updates.'); }, icon: const Icon(Icons.refresh), label: const Text('Check for updates now')),
      const SizedBox(height: 32),
      Text('Privacy', style: t.titleLarge?.copyWith(fontWeight: FontWeight.w700)),
      const SizedBox(height: 6),
      Text('Listen-along uses your phone\'s own speech recognition. Call audio is never recorded or uploaded. '
           'If a call looks like a scam, only a short description reaches your trusted contact, never the recording or the number.\n\n'
           'Some US states require both people on a call to consent to recording. Listen-along does not record, '
           'but if you are unsure, tell the caller you are using a scam-check tool.', style: t.bodyLarge),
    ]));
  }
}

class _ScanScreen extends StatelessWidget {
  const _ScanScreen();
  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('Scan the link code')),
    body: MobileScanner(
      onDetect: (cap) {
        final v = cap.barcodes.firstOrNull?.rawValue;
        if (v != null) Navigator.of(context).pop(v);
      },
      errorBuilder: (context, error, _) => Center(child: Padding(padding: const EdgeInsets.all(24), child: Column(mainAxisSize: MainAxisSize.min, children: [
        const Icon(Icons.no_photography_outlined, size: 48),
        const SizedBox(height: 12),
        Text(switch (error.errorCode) {
          MobileScannerErrorCode.permissionDenied => 'The app is not allowed to use the camera. Allow it in the phone settings, or type the address and link code in Settings.',
          MobileScannerErrorCode.unsupported => 'This phone has no usable camera for scanning. Type the address and link code in Settings.',
          _ => 'The camera could not be started (${error.errorDetails?.message ?? error.errorCode.name}). Type the address and link code in Settings.',
        }, textAlign: TextAlign.center, style: Theme.of(context).textTheme.bodyLarge),
        const SizedBox(height: 16),
        if (error.errorCode == MobileScannerErrorCode.permissionDenied) FilledButton(onPressed: openAppSettings, child: const Text('Open app settings')),
        TextButton(onPressed: () => Navigator.of(context).pop(), child: const Text('Back')),
      ])))));
}

// ------------------------------------------------------------------ self-update
class _UpdateDialog extends StatefulWidget {
  final Updater updater; final UpdateInfo info; final bool force;
  const _UpdateDialog({required this.updater, required this.info, required this.force});
  @override
  State<_UpdateDialog> createState() => _UpdateDialogState();
}

class _UpdateDialogState extends State<_UpdateDialog> {
  double? progress; String? error; String? path;

  Future<void> _go() async {
    setState(() { error = null; progress = 0; });
    try {
      if (!await widget.updater.canInstall()) {
        setState(() { error = 'Android needs a one-time permission to let Security Center install its own updates. Allow it, then tap Install again.'; progress = null; });
        await widget.updater.openInstallSettings();
        return;
      }
      final p = path ?? await widget.updater.download(widget.info, (v) { if (mounted) setState(() => progress = v); });
      path = p;
      await widget.updater.install(p);
      if (mounted) setState(() => progress = null);
    } catch (e) {
      if (mounted) setState(() { error = e.toString(); progress = null; });
    }
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: Text('Update to ${widget.info.label}'),
    content: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(widget.info.notes.isNotEmpty ? widget.info.notes : 'A newer build is on your Security Center node.'),
      const SizedBox(height: 8),
      Text('${(widget.info.size / 1048576).toStringAsFixed(1)} MB, ${widget.info.abi}. The file is checked against the node\'s checksum before Android installs it.',
           style: Theme.of(context).textTheme.bodySmall),
      if (progress != null) ...[const SizedBox(height: 12), LinearProgressIndicator(value: progress), const SizedBox(height: 4), Text('Downloading ${(progress! * 100).round()}%')],
      if (error != null) ...[const SizedBox(height: 12), Text(error!, style: TextStyle(color: Theme.of(context).colorScheme.error))],
    ]),
    actions: [
      if (!widget.force) TextButton(onPressed: () => Navigator.pop(context), child: const Text('Later')),
      FilledButton(onPressed: progress == null ? _go : null, child: Text(path == null ? 'Install' : 'Install again')),
    ]);
}

// ------------------------------------------------------------------ latest official scam warnings
/// The newest government scam warnings the node has collected (FTC, FBI). Headlines only until tapped.
class _Warnings extends StatefulWidget {
  final Api api;
  const _Warnings({required this.api});
  @override
  State<_Warnings> createState() => _WarningsState();
}

class _WarningsState extends State<_Warnings> {
  List<Map<String, dynamic>> items = [];
  @override
  void initState() { super.initState(); _load(); }
  Future<void> _load() async {
    if (!widget.api.linked) return;
    try {
      final r = await widget.api.watchLatest();
      final list = ((r['items'] as List?) ?? []).cast<Map<String, dynamic>>();
      if (mounted) setState(() => items = list.take(5).toList());
    } catch (_) { /* no node, no warnings: the tab stays as it was */ }
  }

  String _date(num? ts) {
    if (ts == null) return '';
    final d = DateTime.fromMillisecondsSinceEpoch((ts * 1000).round());
    return '${d.month}/${d.day}';
  }

  @override
  Widget build(BuildContext context) {
    if (items.isEmpty) return const SizedBox.shrink();
    final t = Theme.of(context).textTheme;
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text('Latest scam warnings', style: t.titleLarge?.copyWith(fontWeight: FontWeight.w700)),
      const SizedBox(height: 6),
      for (final i in items) ListTile(
        contentPadding: EdgeInsets.zero, dense: true,
        leading: const Icon(Icons.campaign_outlined),
        title: Text((i['title'] ?? '').toString(), maxLines: 2, overflow: TextOverflow.ellipsis),
        subtitle: Text('${i['label'] ?? ''} · ${_date(i['published'] as num?)}'),
        onTap: () => showDialog(context: context, builder: (c) => AlertDialog(
          title: Text((i['title'] ?? '').toString()),
          content: SingleChildScrollView(child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
            Text((i['excerpt'] ?? '').toString()),
            const SizedBox(height: 12),
            SelectableText((i['link'] ?? '').toString(), style: t.bodySmall),
          ])),
          actions: [TextButton(onPressed: () => Navigator.pop(c), child: const Text('Close'))]))),
      const SizedBox(height: 20),
    ]);
  }
}
