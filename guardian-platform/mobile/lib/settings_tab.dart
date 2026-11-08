import 'dart:convert';
import 'package:flutter/material.dart';
import 'api.dart';
import 'caller_id.dart';
import 'drills.dart';
import 'kids.dart';
import 'messages.dart';
import 'pairing.dart';
import 'phone_guard.dart';
import 'protect_screen.dart';
import 'scan.dart';
import 'testing_phase.dart';
import 'theme.dart';
import 'transparency.dart';
import 'updater.dart';

/// Settings: link or join, protection setup, updates, privacy.
class SettingsTab extends StatefulWidget {
  final Api api; final CallerId callerId; final MessageStore messages; final VoidCallback onOpenMessages, onOpenCorrections; final VoidCallback onSaved; final Updater updater; final Future<void> Function() onCheck;
  /// A protection toggle changed (SIM alerts, child mode, call screening): the node is told what is on now.
  final VoidCallback? onFlagsChanged;
  /// This phone belongs to a caregiver (Part 3 #23): the safety tools hide what a caregiver may not do.
  final bool caregiver;
  const SettingsTab({super.key, required this.api, required this.callerId, required this.messages, required this.onOpenMessages, required this.onOpenCorrections, required this.onSaved, required this.updater, required this.onCheck,
      this.onFlagsChanged, this.caregiver = false});
  @override
  State<SettingsTab> createState() => SettingsTabState();
}

class SettingsTabState extends State<SettingsTab> {
  late final s = TextEditingController(text: widget.api.primary);
  late final b = TextEditingController(text: widget.api.backup);
  late final k = TextEditingController(text: widget.api.token);
  String status = '';
  bool manual = false;

  Future<void> _save() async {
    try {
      await widget.api.save(s.text, k.text, backupAddr: b.text);
    } catch (e) { setState(() => status = plainError(e)); return; }
    await _test();
  }

  Future<void> _test() async {
    setState(() => status = 'Checking the link…');
    final each = await widget.api.testEach();
    final ok = each.values.where((v) => v == null).length;
    final unknownCode = each.values.any((v) => v != null && v.contains('link code'));
    if (!mounted) return;
    // Plain words, no addresses or status codes: the address is under "Type the address in" for whoever needs it.
    setState(() => status = ok == each.length && ok > 0 ? 'Linked to Guardian at home.'
        : ok > 0 ? 'Linked to Guardian at home. The backup address is not answering right now, which is fine.'
        : unknownCode ? 'Guardian at home does not know this link code yet. Wait a few minutes and try again.'
        : 'This phone could not reach Guardian at home. Check that the computer at home is on, then try again.');
    widget.onSaved();
  }

  /// One scanner for both codes: a link code from the dashboard, or an invite from someone's Circle tab.
  Future<void> _scan() async {
    final code = await scanCode(context, (m) { if (mounted) setState(() => status = m); });
    if (code == null || !mounted) return;
    try {
      final j = jsonDecode(code) as Map<String, dynamic>;
      final list = (j['servers'] as List?)?.map((e) => e.toString()).toList() ?? [j['server'].toString()];
      if (j['join'] != null) {
        await join(code: j['join'].toString(), address: list.first, backup: list.length > 1 ? list[1] : '');
        return;
      }
      // dashboard payload: {"server": "...", "servers": ["primary", "backup"], "token": "gd_..."}
      s.text = list.first; b.text = list.length > 1 ? list[1] : ''; k.text = j['token'].toString();
      await _save();
    } catch (_) { setState(() => status = 'That is not a Security Center code.'); }
  }

  /// Join someone's circle as a verifier with their invite code.
  Future<void> join({String code = '', String address = '', String backup = ''}) async {
    final c = TextEditingController(text: code), a = TextEditingController(text: address.isNotEmpty ? address : widget.api.primary),
        n = TextEditingController();
    final go = await showDialog<bool>(context: context, builder: (d) => AlertDialog(
      title: const Text('Join a circle'),
      content: SingleChildScrollView(child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
        const Text('You will verify calls, links and held sites for the person who invited you.'),
        const SizedBox(height: 12),
        TextField(controller: n, maxLength: 60, autofocus: true, textCapitalization: TextCapitalization.words,
            decoration: const InputDecoration(labelText: 'Your name (they will see it)')),
        TextField(controller: c, textCapitalization: TextCapitalization.characters, decoration: const InputDecoration(labelText: 'Invite code')),
        const SizedBox(height: 12),
        TextField(controller: a, keyboardType: TextInputType.url, decoration: const InputDecoration(labelText: 'Security Center address')),
      ])),
      actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
                FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Join'))]));
    if (go != true || !mounted) return;
    if (n.text.trim().isEmpty || c.text.trim().isEmpty) { setState(() => status = 'Enter your name and the invite code.'); return; }
    if (widget.api.linked) {
      final ok = await showDialog<bool>(context: context, builder: (d) => AlertDialog(
        title: const Text('Replace this phone\'s link?'),
        content: const Text('This phone is already linked. Joining replaces that link with the new circle.'),
        actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
                  FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Replace'))]));
      if (ok != true || !mounted) return;
    }
    setState(() => status = 'Joining…');
    try {
      final parsed = parsePairingInput(c.text, defaultServer: a.text, allowBareCode: true);
      final codeVal = parsed?.code.isNotEmpty == true ? parsed!.code : c.text;
      final addrVal = parsed?.server.isNotEmpty == true ? parsed!.server : a.text;
      final backVal = parsed?.backup.isNotEmpty == true ? parsed!.backup : backup;
      await widget.api.joinCircle(addrVal, codeVal, n.text, backupAddr: backVal);
      s.text = widget.api.primary; b.text = widget.api.backup; k.text = widget.api.token;
      await _test();
      if (mounted) setState(() => status = 'You joined the circle. $status');
    } catch (e) {
      if (mounted) setState(() => status = plainError(e));
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final api = widget.api;
    return SafeArea(child: ListView(padding: const EdgeInsets.fromLTRB(20, 20, 20, 32), children: [
      const PageHeader('Settings', subtitle: 'Linking, protections, updates and privacy'),

      const SectionHeader('Connection'),
      Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Icon(api.linked ? Icons.cloud_done_outlined : Icons.cloud_off_outlined, color: api.linked ? Risk.ok : Risk.caution), const SizedBox(width: 12),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(api.linked ? 'Linked' : 'Not linked yet', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700)),
            if (api.linked) Text(api.backup.isNotEmpty ? 'Linked to Guardian at home, with a backup address' : 'Linked to Guardian at home',
                style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
            if (api.linked && manual) Text(api.server, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          ])),
        ]),
        const SizedBox(height: 14),
        Text(
          api.linked
              ? 'Send a pairing code by email or text to link another device, or share your family circle QR code.'
              : 'Enter the pairing code sent to you by email or text (or tap the link in your message to link automatically).',
          style: t.bodyMedium,
        ),
        const SizedBox(height: 14),
        SizedBox(
          width: double.infinity,
          child: FilledButton.icon(
            onPressed: () => showPairingDialog(
              context,
              api: api,
              onLinked: () {
                s.text = api.primary;
                b.text = api.backup;
                k.text = api.token;
                _test();
              },
            ),
            icon: const Icon(Icons.password_outlined),
            label: const Text('Enter pairing code'),
          ),
        ),
        const SizedBox(height: 8),
        Wrap(spacing: 8, runSpacing: 8, children: [
          OutlinedButton(onPressed: () => join(), child: const Text('Join with an invite')),
          if (api.linked)
            OutlinedButton.icon(
              onPressed: _scan,
              icon: const Icon(Icons.qr_code_scanner, size: 18),
              label: const Text('Scan a circle QR code'),
            ),
          OutlinedButton(onPressed: () => setState(() => manual = !manual), child: Text(manual ? 'Hide the details' : 'Type the address in')),
        ]),
        if (manual) ...[
          const SizedBox(height: 14),
          TextField(controller: s, keyboardType: TextInputType.url, decoration: const InputDecoration(labelText: 'Security Center address')),
          const SizedBox(height: 10),
          TextField(controller: b, keyboardType: TextInputType.url, decoration: const InputDecoration(labelText: 'Backup address (optional, the other node)')),
          const SizedBox(height: 10),
          TextField(controller: k, obscureText: true, decoration: const InputDecoration(labelText: 'Link code')),
          const SizedBox(height: 10),
          SizedBox(width: double.infinity, child: FilledButton.tonal(onPressed: _save, child: const Text('Save and test'))),
        ],
        if (status.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 12), child: Text(status, style: t.bodyMedium)),
      ])),

      const SectionHeader('Protection'),
      Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: [
        ListTile(leading: const Icon(Icons.phone_disabled_outlined), title: const Text('Call screening', style: TextStyle(fontWeight: FontWeight.w600)),
            subtitle: Text(CallerId.isAndroid ? 'Reject reported scam numbers before the phone rings' : 'Show a warning label on reported numbers'),
            trailing: const Icon(Icons.chevron_right), onTap: () async { await widget.callerId.requestRole(); widget.onFlagsChanged?.call(); }),
        ListTile(leading: const Icon(Icons.mark_chat_read_outlined), title: const Text('Connected apps', style: TextStyle(fontWeight: FontWeight.w600)),
            subtitle: Text(widget.messages.enabled ? 'Checking messages in ${widget.messages.watching} apps' : 'Google Voice, texts, WhatsApp, Messenger and more'),
            trailing: const Icon(Icons.chevron_right), onTap: widget.onOpenMessages),
        ListTile(leading: const Icon(Icons.language), title: const Text('Safe browsing', style: TextStyle(fontWeight: FontWeight.w600)),
            subtitle: const Text('Filter scam websites in every app on this phone'),
            trailing: const Icon(Icons.chevron_right),
            onTap: () => showDialog(context: context, builder: (_) => _DnsDialog(server: api.server, token: api.token))),
        ListTile(leading: const Icon(Icons.verified_user_outlined), title: const Text('Safety tools', style: TextStyle(fontWeight: FontWeight.w600)),
            subtitle: const Text('Before you pay, the family safe word, "I got scammed" steps, letters and payees, money, accounts, computers and home devices'),
            trailing: const Icon(Icons.chevron_right),
            onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => ProtectScreen(api: api, caregiver: widget.caregiver)))),
        _SimToggle(onChanged: widget.onFlagsChanged),
        _AtmToggle(onChanged: widget.onFlagsChanged),                       // Part 3 #3
        _InstallGuardToggle(onChanged: widget.onFlagsChanged),              // Part 3 #11
        DrillConsentTile(api: api),                                         // Part 3 #27
      ])),

      const SectionHeader("Child's phone"),
      ChildPhonePanel(api: api, onChanged: widget.onFlagsChanged),

      const SectionHeader('What Guardian keeps'),
      Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: ListTile(leading: const Icon(Icons.fact_check_outlined),
          title: const Text('What Guardian did and keeps', style: TextStyle(fontWeight: FontWeight.w600)),
          subtitle: const Text('The last 30 days in numbers, and exactly what is stored and for how long'),
          trailing: const Icon(Icons.chevron_right),
          onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => TransparencyScreen(api: api))))),

      const SectionHeader('Help it improve'),
      Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: ListTile(leading: const Icon(Icons.rate_review_outlined),
          title: const Text('Corrections', style: TextStyle(fontWeight: FontWeight.w600)),
          subtitle: const Text('Report a scam that got through or a problem with the app, and see what was done'),
          trailing: const Icon(Icons.chevron_right), onTap: widget.onOpenCorrections)),

      const SectionHeader('App updates'),
      Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        FutureBuilder<String>(future: Updater.installedLabel(), builder: (_, v) => Text('Installed: ${v.data ?? '…'}', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700))),
        const SizedBox(height: 4),
        Text('New builds come from Guardian at home; the phone checks on start and every six hours.'
            '${testingPhase ? ' Testing-phase build: plain http to home nodes is allowed.' : ''}', style: t.bodyMedium),
        const SizedBox(height: 12),
        OutlinedButton.icon(onPressed: () async { await widget.onCheck(); if (mounted) setState(() => status = 'Checked for updates.'); },
            icon: const Icon(Icons.refresh), label: const Text('Check for updates now')),
      ])),

      const SectionHeader('Privacy'),
      Panel(child: Text('Listen-along uses your phone\'s own speech recognition. Call audio is never recorded or uploaded. '
          'If a call looks like a scam, only a short description reaches your trusted circle, never the recording or the number.\n\n'
          'Connected apps reads other apps\' message notifications only after you allow it in Android settings, checks them on this phone, '
          'and keeps nothing about ordinary messages.\n\n'
          'Verifiers see the questions you send them, alerts about risky calls, and sites held for review. They never see your call list, '
          'your transcripts or your browsing.\n\n'
          'Some US states require both people on a call to consent to recording. Listen-along does not record, '
          'but if you are unsure, tell the caller you are using a scam-check tool.', style: t.bodyMedium)),
    ]));
  }
}

/// SIM swap alerts (area 3): Android tells the app when the SIM or carrier changes or service drops while on
/// Wi-Fi; the phone warns the person and the node tells the circle. Needs the phone-state permission.
class _SimToggle extends StatefulWidget {
  final VoidCallback? onChanged;
  const _SimToggle({this.onChanged});
  @override
  State<_SimToggle> createState() => _SimToggleState();
}

class _SimToggleState extends State<_SimToggle> {
  bool on = false, busy = false;
  @override
  void initState() {
    super.initState();
    PhoneGuard.simStatus().then((s) { if (mounted) setState(() => on = s.on && s.permitted); });
  }
  Future<void> _set(bool v) async {
    setState(() => busy = true);
    final r = await PhoneGuard.setSimWatch(v);
    final s = await PhoneGuard.simStatus();
    if (mounted) setState(() { on = r && s.on && s.permitted; busy = false; });
    widget.onChanged?.call();
  }
  @override
  Widget build(BuildContext context) => SwitchListTile(
    secondary: const Icon(Icons.sim_card_outlined), value: on, onChanged: busy ? null : _set,
    title: const Text('SIM swap alerts', style: TextStyle(fontWeight: FontWeight.w600)),
    subtitle: Text(on ? "Warns you and your circle if this phone's SIM changes or it loses service for no reason"
        : 'Watch for a thief moving your number to another phone (needs the phone-state permission)'));
}

/// Part 3 #3: "Warn me near crypto ATMs". Coarse location, looked at only while a call is active, compared on the
/// phone with the node's list of machines (and a bundled starter list for Huntsville/Madison, AL).
class _AtmToggle extends StatefulWidget {
  final VoidCallback? onChanged;
  const _AtmToggle({this.onChanged});
  @override
  State<_AtmToggle> createState() => _AtmToggleState();
}

class _AtmToggleState extends State<_AtmToggle> {
  bool on = false, busy = false;
  @override
  void initState() {
    super.initState();
    PhoneGuard.atmStatus().then((s) { if (mounted) setState(() => on = s.on && s.permitted); });
  }
  Future<void> _set(bool v) async {
    setState(() => busy = true);
    final r = await PhoneGuard.setAtmWatch(v);
    final s = await PhoneGuard.atmStatus();
    if (mounted) setState(() { on = r && s.on && s.permitted; busy = false; });
    widget.onChanged?.call();
  }
  @override
  Widget build(BuildContext context) => SwitchListTile(
    secondary: const Icon(Icons.currency_bitcoin), value: on, onChanged: busy ? null : _set,
    title: const Text('Warn me near crypto ATMs', style: TextStyle(fontWeight: FontWeight.w600)),
    subtitle: Text(on ? 'If you are standing at a Bitcoin machine during a phone call, this phone warns you and pauses payments for a day'
        : 'Scammers send people to Bitcoin machines mid-call. Checks your rough location only while a call is active (needs the location permission)'));
}

/// Part 3 #11: the app-install guard. On by default; the switch is here so it can be turned off.
class _InstallGuardToggle extends StatefulWidget {
  final VoidCallback? onChanged;
  const _InstallGuardToggle({this.onChanged});
  @override
  State<_InstallGuardToggle> createState() => _InstallGuardToggleState();
}

class _InstallGuardToggleState extends State<_InstallGuardToggle> {
  bool on = true;
  @override
  void initState() { super.initState(); PhoneGuard.installGuardOn().then((v) { if (mounted) setState(() => on = v); }); }
  @override
  Widget build(BuildContext context) => SwitchListTile(
    secondary: const Icon(Icons.install_mobile_outlined), value: on,
    onChanged: (v) async { await PhoneGuard.setInstallGuard(v); if (mounted) setState(() => on = v); widget.onChanged?.call(); },
    title: const Text('Check new apps', style: TextStyle(fontWeight: FontWeight.w600)),
    subtitle: Text(on ? 'When an app is installed, its powers and where it came from are checked, and you get a keep-or-delete card'
        : 'Off. Newly installed apps are not looked at'));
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
