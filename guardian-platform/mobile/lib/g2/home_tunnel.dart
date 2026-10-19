// Part 6 (CONTRACT-PART6.md, phone): Protect → "Home protection when away". Guardian's own WireGuard tunnel carries the
// phone's traffic home when it is away, so Guardian filters it exactly as on the home Wi-Fi. The keys and the tunnel live
// on the Android side (HomeTunnel.kt, the official WireGuard library); this screen only shows the state and flips the
// switches over the "securitycenter/tunnel" channel. Turning protection OFF (or removing the phone) needs the fingerprint.
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../api.dart';
import 'levels.dart';
import 'models.dart';
import 'ui.dart';
import 'unlock.dart';

/// What the phone itself knows about the tunnel.
class TunnelState {
  final bool available, enrolled, enabled, auto, up, consent;
  final bool? home, alwaysOn, lockdown;
  final String? paused;
  final DateTime? handshake, upSince;
  final int rx, tx;
  final String address, endpoint;
  const TunnelState({this.available = false, this.enrolled = false, this.enabled = false, this.auto = true, this.up = false, this.consent = false,
      this.home, this.alwaysOn, this.lockdown, this.paused, this.handshake, this.upSince, this.rx = 0, this.tx = 0, this.address = '', this.endpoint = ''});

  static DateTime? _ms(dynamic v) { final n = numOf(v); return n == null || n <= 0 ? null : DateTime.fromMillisecondsSinceEpoch(n.toInt()); }

  factory TunnelState.fromMap(Map m) => TunnelState(
    available: m['available'] != false, enrolled: m['enrolled'] == true, enabled: m['enabled'] == true, auto: m['auto'] != false,
    up: m['up'] == true, consent: m['consent'] == true, home: m['home'] is bool ? m['home'] as bool : null,
    alwaysOn: m['always_on'] is bool ? m['always_on'] as bool : null, lockdown: m['lockdown'] is bool ? m['lockdown'] as bool : null,
    paused: str(m['paused']).isEmpty ? null : str(m['paused']), handshake: _ms(m['handshake_ms']), upSince: _ms(m['up_since_ms']),
    rx: (numOf(m['rx']) ?? 0).toInt(), tx: (numOf(m['tx']) ?? 0).toInt(), address: str(m['address']), endpoint: str(m['endpoint']));

  /// One short line: what the person needs to know right now.
  String get line => !enabled ? 'Off' : up ? 'Connected through home' : paused == 'consent' ? 'Paused' : paused == 'error' ? 'Trying to reach home'
      : home == true ? 'At home' : 'Watching for when you leave home';
}

/// The Android side of the tunnel. Every call is safe where there is no native side (iOS, tests without a fake).
class HomeTunnel {
  static const channel = MethodChannel('securitycenter/tunnel');

  static Future<TunnelState> status() async {
    try { return TunnelState.fromMap((await channel.invokeMethod<Map>('status')) ?? const {}); } catch (_) { return const TunnelState(); }
  }

  /// Make this phone's key and register it with the home PC. Null when it worked, else the words to show.
  static Future<String?> enroll() async {
    try {
      final r = (await channel.invokeMethod<Map>('enroll')) ?? const {};
      return r['ok'] == true ? null : (str(r['error']).isEmpty ? 'This phone could not be set up. Try again.' : str(r['error']));
    } catch (_) { return 'This phone could not be set up. Try again.'; }
  }

  /// Switch on. Android asks for its one-time VPN OK first. Null when on, 'consent' when the OK was not given, else words.
  static Future<String?> enable() async {
    try {
      final r = (await channel.invokeMethod<Map>('enable')) ?? const {};
      return r['ok'] == true ? null : (str(r['error']).isEmpty ? 'It did not switch on. Try again.' : str(r['error']));
    } catch (_) { return 'It did not switch on. Try again.'; }
  }

  static Future<void> disable() async { try { await channel.invokeMethod('disable'); } catch (_) {} }
  static Future<void> setAuto(bool on) async { try { await channel.invokeMethod('setAuto', {'on': on}); } catch (_) {} }
  static Future<void> forget() async { try { await channel.invokeMethod('forget'); } catch (_) {} }
  static Future<void> openVpnSettings() async { try { await channel.invokeMethod('openVpnSettings'); } catch (_) {} }
}

/// The home PC's "not ready" reason in plain words. `blocking` = the tunnel cannot work at all yet (don't offer the switch).
({String title, String body, bool blocking})? tunnelSetupStep(Map<String, dynamic>? s) {
  if (s == null || s['ready'] == true) return null;
  final r = str(s['reason']).toLowerCase();
  bool has(List<String> w) => w.any(r.contains);
  if (has(['not installed', 'not_installed', 'install wireguard', 'wireguard missing', 'wireguard_missing', 'no wireguard'])) {
    return (title: "WireGuard isn't on the home PC yet",
        body: 'Whoever looks after Guardian runs the tunnel setup on the home PC once (setup-tunnel.ps1, as administrator). It installs WireGuard and switches the tunnel on.', blocking: true);
  }
  if (has(['endpoint', 'home address', 'public ip', 'public address', 'no address', 'tunnel_endpoint'])) {
    return (title: "Guardian doesn't know the home's internet address",
        body: "Add the router's dynamic-DNS name in Explore → Manage → Quick actions → Settings (Home address for the tunnel).", blocking: true);
  }
  if (has(['script', 'service', 'not running', 'not listening', 'listening']) || s['service_installed'] == false || s['listening'] == false) {
    return (title: "The tunnel isn't switched on at home yet",
        body: 'Run the tunnel setup on the home PC once (setup-tunnel.ps1, as administrator). It only needs doing one time.', blocking: true);
  }
  if (has(['port', 'forward', 'handshake', 'router'])) {
    return (title: "The router isn't letting the tunnel in yet",
        body: 'On the router, forward UDP port 51820 to the home PC (UniFi: Settings → Routing → Port Forwarding). You can switch this on already: it starts working as soon as the router lets it through.',
        blocking: false);
  }
  return (title: 'Almost ready', body: str(s['reason']).isEmpty ? 'Guardian at home is still getting the tunnel ready.' : str(s['reason']), blocking: false);
}

String bytesWords(int n) {
  if (n < 1024) return '$n B';
  const u = ['KB', 'MB', 'GB', 'TB'];
  var v = n / 1024; var i = 0;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return '${v < 10 ? v.toStringAsFixed(1) : v.round()} ${u[i]}';
}

String handshakeWords(DateTime? d) {
  if (d == null) return 'not yet';
  final s = DateTime.now().difference(d).inSeconds;
  if (s < 5) return 'just now';
  if (s < 90) return '$s s ago';
  return agoOf(d);
}

class HomeTunnelScreen extends StatefulWidget {
  final Api api;
  const HomeTunnelScreen({super.key, required this.api});
  @override
  State<HomeTunnelScreen> createState() => _HomeTunnelScreenState();
}

class _HomeTunnelScreenState extends State<HomeTunnelScreen> {
  TunnelState? local; Map<String, dynamic>? server; String? serverError; bool busy = false;

  @override
  void initState() { super.initState(); _load(); }

  Future<void> _load() async {
    final l = await HomeTunnel.status();
    Map<String, dynamic>? s; String? err;
    if (widget.api.linked) {
      try { s = await widget.api.tunnelStatus(); } catch (e) { err = e.toString(); }
    } else { err = 'This phone is not linked to Security Center.'; }
    if (mounted) setState(() { local = l; server = s; serverError = err; });
  }

  Future<void> _run(Future<void> Function() f) async {
    if (busy) return;
    setState(() => busy = true);
    try { await f(); } finally { if (mounted) setState(() => busy = false); }
    await _load();
  }

  Future<void> _turnOn() => _run(() async {
    if (local?.enrolled != true) {
      final err = await HomeTunnel.enroll();
      if (err != null) { if (mounted) say(context, err); return; }
    }
    final err = await HomeTunnel.enable();
    if (!mounted) return;
    if (err == 'consent') { say(context, 'Android needs your OK to carry this phone\'s traffic home. Tap the switch again and choose OK.'); }
    else if (err != null) { say(context, err); }
  });

  Future<void> _turnOff() async {
    final ok = await Unlock.instance.confirm(context, 'Turn off home protection when away?');
    if (!ok || !mounted) return;
    await _run(HomeTunnel.disable);
  }

  Future<void> _remove() async {
    final sure = await showDialog<bool>(context: context, builder: (d) => AlertDialog(
      icon: const Icon(Icons.phonelink_erase_outlined),
      title: const Text('Remove this phone?'),
      content: const Text('The tunnel goes off and this phone forgets its tunnel key. The home PC forgets this phone too. You can set it up again any time.'),
      actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
                FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Remove'))]));
    if (sure != true || !mounted) return;
    final ok = await Unlock.instance.confirm(context, 'Remove home protection from this phone?');
    if (!ok || !mounted) return;
    var homeForgot = true;
    await _run(() async {
      await HomeTunnel.disable();                    // tunnel down first, so the request below goes the normal way
      try { await widget.api.tunnelRemove(); } catch (_) { homeForgot = false; }
      await HomeTunnel.forget();
    });
    if (mounted) say(context, homeForgot ? 'Removed from this phone and from the home PC.' : 'Removed from this phone. The home PC could not be reached, so remove it there later under Devices.');
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final l = local;
    final step = tunnelSetupStep(server);
    final children = <Widget>[];
    if (l == null) {
      children.add(Skeleton.card(lines: 3));
    } else if (!l.available) {
      children.add(const G2Card(child: EmptyState(icon: Icons.vpn_lock_outlined, title: 'Available on Android phones',
          body: 'Home protection when away uses Android\'s VPN feature. On this device, use the home Wi-Fi or the browser extension.')));
    } else {
      final canSwitchOn = l.enrolled || step == null || !step.blocking;
      children.addAll([
        G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            IconTile(Icons.vpn_lock_outlined, color: l.enabled ? Level.auto.ink(context) : cs.primary),
            const SizedBox(width: Gap.m),
            Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text('Home protection when away', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
              const SizedBox(height: 2),
              Text('Away from home, this phone\'s internet goes through your home first, so Guardian checks it just like on the home Wi-Fi.',
                  style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
            ])),
          ]),
          const SizedBox(height: Gap.s),
          SwitchListTile(contentPadding: EdgeInsets.zero, key: const ValueKey('tunnel-switch'),
            title: Text(l.enabled ? 'On' : 'Off', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
            subtitle: Text(l.enabled ? 'Turning it off asks for your fingerprint' : canSwitchOn ? 'Tap to turn on' : 'Finish the step below first'),
            value: l.enabled,
            onChanged: busy || (!l.enabled && !canSwitchOn) ? null : (v) => v ? _turnOn() : _turnOff()),
          SwitchListTile(contentPadding: EdgeInsets.zero, key: const ValueKey('tunnel-auto'),
            title: Text('Auto mode', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
            subtitle: const Text('Rests on the home Wi-Fi, where Guardian already protects this phone, and switches itself on everywhere else'),
            value: l.auto,
            onChanged: busy ? null : (v) => _run(() => HomeTunnel.setAuto(v))),
        ])),
        if (l.enabled) Padding(padding: const EdgeInsets.only(top: Gap.m), child: _StatusCard(l: l, onRetry: busy ? null : _turnOn)),
        if (step != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(color: Level.confirm.wash(context), border: Level.confirm.accent, child: Row(
            crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(Icons.construction_outlined, color: Level.confirm.ink(context), size: 28), const SizedBox(width: Gap.m),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(step.blocking ? 'Set up: ${step.title}' : step.title, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
            const SizedBox(height: 4),
            Text(step.body, style: t.bodyMedium),
          ])),
        ]))),
        if (server != null && server!['ready'] == true && server!['endpoint_is_dns'] == false) Padding(padding: const EdgeInsets.only(top: Gap.m),
            child: G2Card(child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(Icons.info_outline, color: cs.onSurfaceVariant), const SizedBox(width: Gap.m),
          Expanded(child: Text('The home address is the internet address Guardian found, and it can change. A dynamic-DNS name from the router is steadier '
              '(Quick actions → Settings → Home address for the tunnel).', style: t.bodyMedium)),
        ]))),
        if (serverError != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(
            l.up ? 'Guardian at home could not be asked for its side just now. The tunnel status above comes from this phone.'
                 : "Couldn't ask Guardian at home just now: $serverError", style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
        if (l.lockdown == true && l.auto) Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(color: Level.block.wash(context), border: Level.block.accent,
            child: Text('Android\'s "Block connections without VPN" is on. At home, where the tunnel rests, this phone would have no internet. '
                'Turn that off in VPN settings, or turn Auto mode off.', style: t.bodyMedium))),
        const G2Section('Keep it on'),
        G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Android can make sure nothing else takes over: Settings → Network & internet → VPN → Security Center (the gear) → Always-on VPN. '
              'Leave "Block connections without VPN" off, so the phone still works on the home Wi-Fi while the tunnel rests.', style: t.bodyMedium),
          const SizedBox(height: Gap.s),
          Text('Android runs one VPN at a time. While this is on, it takes the place of any other VPN app on this phone, such as Tailscale.',
              style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          Align(alignment: Alignment.centerLeft, child: TextButton.icon(onPressed: HomeTunnel.openVpnSettings, icon: const Icon(Icons.settings_outlined), label: const Text('Open VPN settings'))),
        ])),
        if (l.enrolled) ...[
          const SizedBox(height: Gap.l),
          OutlinedButton.icon(key: const ValueKey('tunnel-remove'), onPressed: busy ? null : _remove,
              icon: const Icon(Icons.phonelink_erase_outlined), label: const Text('Remove this phone')),
        ],
      ]);
    }
    return Scaffold(
      appBar: AppBar(title: const Text('Away from home')),
      body: PageBody(onRefresh: _load, maxWidth: 720, children: children),
    );
  }
}

class _StatusCard extends StatelessWidget {
  final TunnelState l; final VoidCallback? onRetry;
  const _StatusCard({required this.l, this.onRetry});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final (Level lv, IconData icon, String title, List<String> lines) = l.up
        ? (Level.auto, Icons.verified_user_outlined, 'Connected through home', [
            'Last handshake: ${handshakeWords(l.handshake)}',
            'Data: ${bytesWords(l.rx)} in · ${bytesWords(l.tx)} out',
            if (l.handshake == null && l.upSince != null && DateTime.now().difference(l.upSince!).inSeconds > 60)
              'Home has not answered yet. If this stays, the router may not be letting the tunnel in (UDP port 51820).',
          ])
        : l.paused == 'consent'
            ? (Level.confirm, Icons.pause_circle_outline, 'Paused', ['Another VPN app is on, or Android needs your OK again.'])
            : l.paused == 'error'
                ? (Level.confirm, Icons.sync_problem_outlined, 'Trying to reach home', ['Guardian keeps trying. Check that this phone has internet.'])
                : l.home == true
                    ? (Level.auto, Icons.home_outlined, 'At home', ['The home Wi-Fi already sends this phone through Guardian. The tunnel switches itself on when you leave.'])
                    : (Level.notify, Icons.travel_explore_outlined, 'Watching for when you leave home', ['The tunnel comes on by itself away from the home Wi-Fi.']);
    return G2Card(color: lv.wash(context), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Icon(icon, color: lv.ink(context), size: 30), const SizedBox(width: Gap.m),
      Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(title, key: const ValueKey('tunnel-status'), style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
        for (final s in lines) Padding(padding: const EdgeInsets.only(top: 3), child: Text(s, style: t.bodyMedium?.copyWith(color: cs.onSurface))),
        if (l.paused == 'consent' && onRetry != null) Align(alignment: Alignment.centerLeft, child: TextButton(onPressed: onRetry, child: const Text('Turn it back on'))),
      ])),
    ]));
  }
}

/// Today: a small chip while home protection when away is on.
class HomeTunnelChip extends StatefulWidget {
  final VoidCallback onOpen; final DateTime? stamp;
  const HomeTunnelChip({super.key, required this.onOpen, this.stamp});
  @override
  State<HomeTunnelChip> createState() => _HomeTunnelChipState();
}

class _HomeTunnelChipState extends State<HomeTunnelChip> {
  TunnelState? s;
  @override
  void initState() { super.initState(); _load(); }
  @override
  void didUpdateWidget(HomeTunnelChip old) { super.didUpdateWidget(old); if (old.stamp != widget.stamp) _load(); }
  Future<void> _load() async { final r = await HomeTunnel.status(); if (mounted) setState(() => s = r); }

  @override
  Widget build(BuildContext context) {
    final v = s;
    if (v == null || !v.available || !v.enabled) return const SizedBox.shrink();
    final t = Theme.of(context).textTheme;
    final color = v.paused != null ? Level.confirm.ink(context) : Level.auto.ink(context);
    return Padding(padding: const EdgeInsets.only(top: Gap.m), child: Material(color: Colors.transparent, child: InkWell(
      borderRadius: BorderRadius.circular(999), onTap: () async { widget.onOpen(); },
      child: Container(padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
        decoration: BoxDecoration(borderRadius: BorderRadius.circular(999), color: color.withValues(alpha: .10), border: Border.all(color: color.withValues(alpha: .4))),
        child: Row(children: [
          Icon(v.up ? Icons.vpn_lock : Icons.home_outlined, color: color, size: 20),
          const SizedBox(width: 10),
          Expanded(child: Text('Home protection when away · ${v.line}', key: const ValueKey('tunnel-chip'), maxLines: 2, overflow: TextOverflow.ellipsis,
              style: t.labelLarge?.copyWith(color: color, fontWeight: FontWeight.w700))),
          Icon(Icons.chevron_right, color: color, size: 20),
        ])))));
  }
}
