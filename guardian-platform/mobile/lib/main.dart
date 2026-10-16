import 'dart:async';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:permission_handler/permission_handler.dart';
import 'admin_tab.dart';
import 'api.dart';
import 'assurance.dart';
import 'caller_id.dart';
import 'calls.dart';
import 'check.dart';
import 'circle.dart';
import 'corrections.dart';
import 'cues.dart';
import 'home_tab.dart';
import 'install_card.dart';
import 'kids.dart';
import 'learned_cues.dart';
import 'listen_along.dart';
import 'messages.dart';
import 'phone_guard.dart';
import 'photo_check.dart';
import 'settings_tab.dart';
import 'theme.dart';
import 'updater.dart';
import 'voicemail.dart';

void main() => runApp(const SecurityCenterApp());

class SecurityCenterApp extends StatelessWidget {
  const SecurityCenterApp({super.key});
  @override
  Widget build(BuildContext context) => MaterialApp(
    title: 'Security Center',
    debugShowCheckedModeBanner: false,
    theme: appTheme(Brightness.light),
    darkTheme: appTheme(Brightness.dark),
    builder: largerText,
    home: const Home());
}

class Home extends StatefulWidget {
  const Home({super.key});
  @override
  State<Home> createState() => _HomeState();
}

class _HomeState extends State<Home> with WidgetsBindingObserver {
  static const _calls = 1, _circle = 2, _settings = 3;
  final api = Api();
  late final CallerId callerId = CallerId(api);
  late final Updater updater = Updater(api);
  late final CircleModel circle = CircleModel(api);
  final calls = CallStore();
  final messages = MessageStore();
  final _settingsKey = GlobalKey<SettingsTabState>();
  bool ready = false, _foreground = true;
  int _tab = 0;
  UpdateInfo? update;
  Timer? _updateTimer, _poll;

  @override
  void initState() {
    super.initState();
    api.load().then((_) {
      setState(() => ready = true); _checkUpdate(); circle.refresh();
      final s = _pendingShared; _pendingShared = null;
      if (s != null) WidgetsBinding.instance.addPostFrameCallback((_) => _openCheck(s));
      final i = _pendingImage; _pendingImage = null;
      if (i != null) WidgetsBinding.instance.addPostFrameCallback((_) => _openSharedImage(i));
      final a = _pendingAudio; _pendingAudio = null;
      if (a != null) WidgetsBinding.instance.addPostFrameCallback((_) => _openSharedAudio(a));
      final ic = _pendingInstall; _pendingInstall = null;
      if (ic != null) WidgetsBinding.instance.addPostFrameCallback((_) => _openInstallCard(ic));
      if (_pendingKidCard) { _pendingKidCard = false; WidgetsBinding.instance.addPostFrameCallback((_) => _openKidCard(_pendingKidKind, _pendingKidData)); }
      _refreshMoneyTemplates();
    });
    CallerId.bind(_onIncoming);
    WidgetsBinding.instance.addObserver(this);
    LearnedCues.loadCached();
    calls.load().then((_) async {
      final id = await CallStore.bindOpen(_openCall);          // launched from a "Transcribe" notification
      if (id != null) _openCall(id);
      if (await Permission.notification.isDenied) await Permission.notification.request();
    });
    messages.load().then((_) async {
      final l = await MessageStore.bind(onMessage: (_) => _openMessages(), onShared: _openShared, onSharedImage: _openSharedImage, onKidCard: _openKidCard,
          onSharedAudio: _openSharedAudio, onInstallCard: _openInstallCard);
      if (l.shared != null) { _openShared(l.shared!); } else if (l.sharedImage != null) { _openSharedImage(l.sharedImage!); }
      else if (l.sharedAudio != null) { _openSharedAudio(l.sharedAudio!); } else if (l.installCard != null) { _openInstallCard(l.installCard!); }
      else if (l.kidCard) { _openKidCard(l.kidCardKind, l.kidCardData); } else if (l.message != null) { _openMessages(); }
      else { for (final c in await PhoneGuard.drainInstalls()) { _openInstallCard(c); break; } }   // a verdict queued while the app was closed
      _postFlags();                                               // every launch: what this phone has switched on
    });
    _updateTimer = Timer.periodic(const Duration(hours: 6), (_) => _checkUpdate());
    // the circle is how a verifier hears about a risky call: keep it fresh while the app is in front
    _poll = Timer.periodic(const Duration(seconds: 30), (_) { if (_foreground) circle.refresh(); });
  }

  @override
  void dispose() { _updateTimer?.cancel(); _poll?.cancel(); WidgetsBinding.instance.removeObserver(this); super.dispose(); }

  @override
  void didChangeAppLifecycleState(AppLifecycleState s) {
    _foreground = s == AppLifecycleState.resumed;
    if (_foreground) { calls.sync(); messages.sync().then((_) => _postFlags()); circle.refresh(); }
  }

  /// Tell the node what is switched on here (call screening, message checking, SIM alerts, the accessibility
  /// watch, child mode). The node measures the "calls" and "messages" layers from this; nothing is assumed.
  Future<void> _postFlags() async {
    if (!api.linked) await api.load();                               // launch order: prefs may still be loading
    await postLaunchFlags(api, messages: messages, callerId: callerId);
  }

  /// A suspect call's notification was tapped: show the Calls tab and start transcribing that call.
  Future<void> _openCall(String id) async {
    await calls.sync();
    final c = calls.byId(id);
    if (!mounted || c == null) return;
    setState(() => _tab = _calls);
    await _transcribe(c);
  }

  /// Listen along for one call and keep the redacted transcript with it in the Calls list.
  Future<CallState?> _transcribe(SuspectCall c) async {
    final started = DateTime.now();
    final r = await Navigator.of(context).push<CallState>(MaterialPageRoute(builder: (_) => ListenAlongScreen(api: api, number: c.number)));
    if (r != null) {
      await calls.attach(c, transcript: List.of(r.transcript), score: r.score,
          cues: r.cues.map((x) => x.label).toSet().toList(),
          keys: r.cues.map((x) => x.key).toSet().toList(), evidence: r.cues.where((x) => x.key != 'combo').map((x) => x.evidence).toSet().toList(), listenedSec: DateTime.now().difference(started).inSeconds);
    }
    circle.refresh();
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

  void _say(String m) => ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(m)));

  /// "Is this safe?" from anywhere in the app.
  Future<void> _ask({String kind = 'call', String text = ''}) async {
    if (!api.linked) { setState(() => _tab = _settings); return; }
    final q = await showAskSheet(context, kind: kind, text: text.length > 280 ? '${text.substring(0, 280)}…' : text);
    if (q == null || !mounted) return;
    try {
      await api.circleAsk(q.$1, q.$2, 0);
      _say(circle.verifiers == 0 && !circle.isVerifier ? 'Sent. Nobody is in your circle yet: add a trusted person in Circle.' : 'Sent to your circle');
    } catch (e) { _say(e.toString()); }
    await circle.refresh();
    if (mounted) setState(() => _tab = _circle);
  }

  void _openCheck([String initial = '']) => Navigator.of(context).push(MaterialPageRoute(builder: (c) => CheckScreen(api: api, initial: initial,
      onAsk: (text) { Navigator.of(c).pop(); _ask(kind: text.contains(' ') ? 'message' : 'site', text: 'Is this safe? $text'); })));

  /// Text shared in from another app ("Share" -> Security Center).
  void _openShared(String text) { if (mounted && ready) { _openCheck(text); } else { _pendingShared = text; } }
  String? _pendingShared;

  /// A picture shared in (a screenshot of a text, a photo of a letter): Android copied it to the app's cache.
  Future<void> _openSharedImage(String path) async {
    if (!mounted || !ready) { _pendingImage = path; return; }
    try {
      final bytes = await File(path).readAsBytes();
      if (!mounted) return;
      Navigator.of(context).push(MaterialPageRoute(builder: (c) => ImageCheckScreen(api: api, bytes: bytes, kind: 'auto',
          onAsk: (text) { Navigator.of(c).pop(); _ask(kind: 'message', text: 'Is this safe? $text'); })));
    } catch (_) { _say('The shared picture could not be opened.'); }
  }
  String? _pendingImage;

  /// A purchase alert (or, Part 3 #25, a grooming pattern) fired on a child's phone: show the calm card.
  void _openKidCard([String kind = 'purchase', Map<String, dynamic>? card]) {
    if (!mounted || !ready) { _pendingKidCard = true; _pendingKidKind = kind; _pendingKidData = card; return; }
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => KidCardScreen(api: api, kind: kind, initial: card)));
  }
  bool _pendingKidCard = false; String _pendingKidKind = 'purchase'; Map<String, dynamic>? _pendingKidData;

  /// Part 3 #9: a voicemail recording shared in. Android copied it to the app's cache.
  void _openSharedAudio(String path) {
    if (!mounted || !ready) { _pendingAudio = path; return; }
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => VoicemailCheckScreen(api: api, path: path)));
  }
  String? _pendingAudio;

  /// Part 3 #11: the keep / delete card for an app that was just installed.
  void _openInstallCard(Map<String, dynamic> card) {
    if (!mounted || !ready) { _pendingInstall = card; return; }
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => AppInstallCardScreen(api: api, card: card)));
  }
  Map<String, dynamic>? _pendingInstall;

  /// Part 3 #1: the node's notification templates for bank / payment apps, cached for MessageWatch (bundled defaults otherwise).
  Future<void> _refreshMoneyTemplates() async {
    if (!api.linked) return;
    try { await PhoneGuard.setMoneyTemplates(await api.moneyTemplates()); } catch (_) { /* the bundled defaults stay in force */ }
  }

  Future<void> _openMessages() async {
    await messages.sync();
    if (!mounted) return;
    Navigator.of(context).push(MaterialPageRoute(builder: (c) => ConnectedAppsScreen(store: messages, api: api,
        onAsk: (text) { Navigator.of(c).pop(); _ask(kind: 'message', text: text); })));
  }

  void _joinFromCircle() {
    setState(() => _tab = _settings);
    WidgetsBinding.instance.addPostFrameCallback((_) => _settingsKey.currentState?.join());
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
    return ListenableBuilder(listenable: Listenable.merge([circle, calls, messages]), builder: (context, _) {
      final pages = [
        HomeTab(api: api, circle: circle, calls: calls, messages: messages, onOpenMessages: _openMessages, update: update, onUpdate: () => _showUpdate(update!),
            onOpenCircle: () => setState(() => _tab = _circle), onOpenCalls: () => setState(() => _tab = _calls),
            onOpenSettings: () => setState(() => _tab = _settings), onCheck: _openCheck, onAsk: _ask,
            onListen: () => _transcribe(calls.manual(''))),
        CallsTab(store: calls, api: api, onTranscribe: (c) => _transcribe(c), onAsk: (text) => _ask(kind: 'call', text: text)),
        CircleTab(api: api, model: circle, onJoin: _joinFromCircle),
        SettingsTab(key: _settingsKey, api: api, callerId: callerId, messages: messages, onOpenMessages: _openMessages,
            onOpenCorrections: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => CorrectionsScreen(api: api))), updater: updater, onCheck: _checkUpdate,
            onSaved: () { circle.clear(); circle.refresh(); setState(() {}); _checkUpdate(); _postFlags(); _refreshMoneyTemplates(); },
            onFlagsChanged: _postFlags, caregiver: circle.isCaregiver),
        AdminTab(api: api),
      ];
      return Scaffold(
        body: pages[_tab],
        bottomNavigationBar: NavigationBar(selectedIndex: _tab,
          onDestinationSelected: (i) { setState(() => _tab = i); if (i == 0 || i == _circle) circle.refresh(); },
          destinations: [
            const NavigationDestination(icon: Icon(Icons.space_dashboard_outlined), selectedIcon: Icon(Icons.space_dashboard), label: 'Home'),
            const NavigationDestination(icon: Icon(Icons.phone_in_talk_outlined), selectedIcon: Icon(Icons.phone_in_talk), label: 'Calls'),
            NavigationDestination(
                icon: Badge(isLabelVisible: circle.attention > 0, label: Text('${circle.attention}'), child: const Icon(Icons.diversity_3_outlined)),
                selectedIcon: Badge(isLabelVisible: circle.attention > 0, label: Text('${circle.attention}'), child: const Icon(Icons.diversity_3)),
                label: 'Circle'),
            const NavigationDestination(icon: Icon(Icons.tune_outlined), selectedIcon: Icon(Icons.tune), label: 'Settings'),
            const NavigationDestination(icon: Icon(Icons.admin_panel_settings_outlined), selectedIcon: Icon(Icons.admin_panel_settings), label: 'Admin'),
          ]),
      );
    });
  }
}

// ------------------------------------------------------------------ self-update
class _UpdateDialog extends StatefulWidget {
  final Updater updater; final UpdateInfo info; final bool force;
  const _UpdateDialog({required this.updater, required this.info, required this.force});
  @override
  State<_UpdateDialog> createState() => _UpdateDialogState();
}

class _UpdateDialogState extends State<_UpdateDialog> {
  double? progress; String? error; String? path; ManifestTrust? trust;

  Future<void> _go() async {
    setState(() { error = null; progress = 0; });
    try {
      if (!await widget.updater.canInstall()) {
        setState(() { error = 'Android needs a one-time permission to let Security Center install its own updates. Allow it, then tap Install again.'; progress = null; });
        await widget.updater.openInstallSettings();
        return;
      }
      final p = path ?? await widget.updater.download(widget.info, (v) { if (mounted) setState(() => progress = v); },
          onTrust: (v) { if (mounted) setState(() => trust = v); });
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
      Text('${(widget.info.size / 1048576).toStringAsFixed(1)} MB, ${widget.info.abi}. '
           '${trust == ManifestTrust.signed ? 'Your node\'s signature on this release checked out, and the file is checked against its checksum before Android installs it.'
             : trust == ManifestTrust.checksumOnly ? 'Your node does not sign releases yet; the file is checked against its checksum before Android installs it.'
             : 'The node\'s signature and checksum are checked before Android installs it.'}',
           style: Theme.of(context).textTheme.bodySmall),
      if (progress != null) ...[const SizedBox(height: 12), LinearProgressIndicator(value: progress), const SizedBox(height: 4), Text('Downloading ${(progress! * 100).round()}%')],
      if (error != null) ...[const SizedBox(height: 12), Text(error!, style: TextStyle(color: Theme.of(context).colorScheme.error))],
    ]),
    actions: [
      if (!widget.force) TextButton(onPressed: () => Navigator.pop(context), child: const Text('Later')),
      FilledButton(onPressed: progress == null ? _go : null, child: Text(path == null ? 'Install' : 'Install again')),
    ]);
}
