import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:permission_handler/permission_handler.dart';
import 'account_health.dart';
import 'admin_tab.dart';
import 'api.dart';
import 'assurance.dart';
import 'caller_id.dart';
import 'calls.dart';
import 'check.dart';
import 'circle.dart';
import 'computers_screen.dart';
import 'corrections.dart';
import 'cues.dart';
import 'devices_screen.dart';
import 'drills.dart';
import 'g2/agents.dart';
import 'g2/ask.dart';
import 'g2/cards.dart';
import 'g2/covered.dart';
import 'g2/decision.dart';
import 'g2/explore.dart';
import 'g2/family.dart';
import 'g2/first_run.dart';
import 'g2/exposure.dart';
import 'g2/exposure_tools.dart';
import 'g2/optout.dart';
import 'g2/home_tunnel.dart';
import 'g2/how_approvals.dart';
import 'g2/identity.dart';
import 'g2/identity_tools.dart';
import 'g2/money_hub.dart';
import 'g2/money_model.dart';
import 'g2/onboarding.dart';
import 'g2/presence.dart';
import 'g2/protect_grid.dart';
import 'g2/shell.dart';
import 'g2/today.dart';
import 'g2/trail.dart';
import 'g2/models.dart' show listIn, str;
import 'g2/ui.dart' show say;
import 'g2/unlock.dart';
import 'home_tab.dart';
import 'install_card.dart';
import 'kids.dart';
import 'learned_cues.dart';
import 'listen_along.dart';
import 'messages.dart';
import 'money_screen.dart';
import 'pairing.dart';
import 'phone_guard.dart';
import 'photo_check.dart';
import 'protect_screen.dart';
import 'settings_tab.dart';
import 'theme.dart';
import 'transparency.dart';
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
  // Guardian 2: Today · Money · Protect · Family · Explore. Calls, Circle, Settings and Admin are screens now.
  static const _today = 0, _money = 1, _family = 3, _explore = 4;
  final api = Api();
  late final CallerId callerId = CallerId(api);
  late final Updater updater = Updater(api);
  late final CircleModel circle = CircleModel(api);
  late final MoneyModel money = MoneyModel(api);
  final calls = CallStore();
  final messages = MessageStore();
  final _settingsKey = GlobalKey<SettingsTabState>();
  bool ready = false, _foreground = true;
  int _tab = 0;
  UpdateInfo? update;
  Timer? _updateTimer, _poll, _idPoll;

  @override
  void initState() {
    super.initState();
    api.load().then((_) {
      setState(() => ready = true); _checkUpdate(); circle.refresh(); money.refresh();
      _maybeOnboard();
      PurchaseAlerts.bind(_approveFromNotification).then((id) { if (id != null) _approveFromNotification(id); });
      if (api.linked) { PurchaseAlerts.startWatch(); IdentityBridge.startWatch(); }
      IdentityBridge.bind(onSharedEmail: _openSharedEmail, onVerify: _openVerifyAnswer, onSharedContact: (n) => _open('identity.number:${n.first}')).then((l) {
        if (l.sharedEmail != null) { _openSharedEmail(l.sharedEmail!); } else if (l.verify != null) { _openVerifyAnswer(l.verify!); }
        else if (l.contactNumbers.isNotEmpty) { WidgetsBinding.instance.addPostFrameCallback((_) => _open('identity.number:${l.contactNumbers.first}')); }
      });
      _checkIdentityInbox();
      final s = _pendingShared; _pendingShared = null;
      if (s != null) WidgetsBinding.instance.addPostFrameCallback((_) => _openShared(s));
      final i = _pendingImage; _pendingImage = null;
      if (i != null) WidgetsBinding.instance.addPostFrameCallback((_) => _openSharedImage(i));
      final a = _pendingAudio; _pendingAudio = null;
      if (a != null) WidgetsBinding.instance.addPostFrameCallback((_) => _openSharedAudio(a));
      final em = _pendingEmail; _pendingEmail = null;
      if (em != null) WidgetsBinding.instance.addPostFrameCallback((_) => _openSharedEmail(em));
      final vq = _pendingVerify; _pendingVerify = null;
      if (vq != null) WidgetsBinding.instance.addPostFrameCallback((_) => _openVerifyAnswer(vq));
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
    _poll = Timer.periodic(const Duration(seconds: 30), (_) { if (_foreground) { circle.refresh(); money.refresh(); } });
    // Part 8: "is it really you contacting them?" must reach this phone within seconds while the app is open
    _idPoll = Timer.periodic(const Duration(seconds: 8), (_) => _checkIdentityInbox());
  }

  @override
  void dispose() { _updateTimer?.cancel(); _poll?.cancel(); _idPoll?.cancel(); WidgetsBinding.instance.removeObserver(this); super.dispose(); }

  @override
  void didChangeAppLifecycleState(AppLifecycleState s) {
    _foreground = s == AppLifecycleState.resumed;
    if (_foreground) { calls.sync(); messages.sync().then((_) => _postFlags()); circle.refresh(); money.refresh(); }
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
    _open('protect.calls');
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
    if (!api.linked) { _open('settings'); return; }
    final q = await showAskSheet(context, kind: kind, text: text.length > 280 ? '${text.substring(0, 280)}…' : text);
    if (q == null || !mounted) return;
    try {
      await api.circleAsk(q.$1, q.$2, 0);
      _say(circle.verifiers == 0 && !circle.isVerifier ? 'Sent. Nobody is in your circle yet: add a trusted person in Circle.' : 'Sent to your circle');
    } catch (e) { _say(plainError(e)); }
    await circle.refresh();
    if (mounted) _open('family.circle');
  }

  void _openCheck([String initial = '']) => Navigator.of(context).push(MaterialPageRoute(builder: (c) => CheckScreen(api: api, initial: initial,
      onAsk: (text) { Navigator.of(c).pop(); _ask(kind: text.contains(' ') ? 'message' : 'site', text: 'Is this safe? $text'); },
      onSafeLook: (url) => _open('identity.safelook:$url'))));

  /// Text shared in from another app ("Share" -> Security Center). Raw email headers ("Show original") go to the header check.
  void _openShared(String text) {
    if (!mounted || !ready) { _pendingShared = text; return; }
    final pair = parsePairingInput(text, defaultServer: api.primary);
    if (pair != null) {
      showPairingDialog(context, api: api, initial: pair, onLinked: () {
        setState(() {});
        circle.refresh();
        money.refresh();
        _postFlags();
        _say('Device linked to Guardian Security Center.');
      });
      return;
    }
    if (looksLikeHeaders(text)) { Navigator.of(context).push(MaterialPageRoute(builder: (_) => HeadersScreen(api: api, initial: text))); } else { _openCheck(text); }
  }

  /// Part 8: an .eml (or a saved "Show original") shared in. Android copied at most 256 KB of it to the app's cache.
  Future<void> _openSharedEmail(String path) async {
    if (!mounted || !ready) { _pendingEmail = path; return; }
    try {
      final f = File(path);
      final text = utf8.decode(await f.readAsBytes(), allowMalformed: true);
      try { await f.delete(); } catch (_) {}
      if (!mounted) return;
      Navigator.of(context).push(MaterialPageRoute(builder: (_) => HeadersScreen(api: api, initial: text)));
    } catch (_) { _say('The shared email could not be opened.'); }
  }
  String? _pendingEmail;

  /// Part 8: a family member is checking that it is really this phone's owner contacting them.
  final _verifySeen = <String>{};
  bool _verifyOpen = false;
  void _openVerifyAnswer(Map<String, dynamic> q) {
    final id = str(q['id'] ?? q['request_id']);
    if (id.isEmpty) return;
    if (!mounted || !ready) { _pendingVerify = q; return; }
    _verifySeen.add(id);
    if (_verifyOpen) return;
    _verifyOpen = true;
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => VerifyAnswerScreen(api: api, request: q))).then((_) => _verifyOpen = false);
  }
  Map<String, dynamic>? _pendingVerify;

  Future<void> _checkIdentityInbox() async {
    if (!api.linked || !_foreground || !ready) return;
    try {
      final r = await api.verifyContactInbox();
      for (final q in listIn(r, ['requests', 'pending', 'items'])) {
        final id = str(q['id'] ?? q['request_id']); final st = str(q['status']);
        if (id.isEmpty || _verifySeen.contains(id) || (st.isNotEmpty && st != 'pending' && st != 'waiting' && st != 'open')) continue;
        IdentityBridge.notifyVerify(id, str(q['from'] ?? q['asker_label'] ?? q['asker']), str(q['channel']));
        _openVerifyAnswer(q);
        break;
      }
    } catch (_) { /* an older node without Part 8, or offline: nothing to show */ }
    try {
      final r = await api.presenceApprovals();
      for (final q in listIn(r, ['approvals', 'requests', 'items'])) {
        final id = str(q['challenge_id']);
        if (id.isEmpty || _verifySeen.contains('w:$id') || !mounted) continue;
        _verifySeen.add('w:$id');
        await _approveWeb(q);
        break;
      }
    } catch (_) { /* no web approvals on this node */ }
  }

  /// "Approve on your phone": Security Center on the web wants an identity-sensitive change. Approving signs the node's
  /// challenge with this phone's key after the fingerprint; "No" turns it down.
  Future<void> _approveWeb(Map<String, dynamic> q) async {
    final what = str(q['label']).isNotEmpty ? str(q['label']) : 'Security Center on the web wants to: ${presenceWords(str(q['action']))}';
    final ok = await showDialog<bool>(context: context, builder: (d) => AlertDialog(icon: const Icon(Icons.fingerprint),
        title: const Text('Approve on this phone?'),
        content: Text('$what.\n\nOnly approve if you are the one doing this right now. If not, tell your family.'),
        actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('No, deny')), FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Approve'))]));
    if (!mounted) return;
    if (ok != true) { try { await api.presenceApprovalDeny(str(q['challenge_id'])); _say('Turned down. Nothing was changed.'); } catch (_) {} return; }
    if (await Presence.instance.approve(context, api, q)) _say('Approved. Go back to Security Center on the web.');
  }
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
    _open('settings');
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

  /// The protections first-run setup offers, each with what it does in plain words.
  List<SetupProtection> _setupProtections() => [
    SetupProtection(id: 'calls', icon: Icons.phone_disabled_outlined, title: 'Stop scam calls',
        what: 'Numbers reported as scams are stopped before your phone rings. Every other call rings as normal.',
        isOn: () => callerId.enabled, turnOn: () async { await callerId.requestRole(); return callerId.enabled; }),
    SetupProtection(id: 'messages', icon: Icons.mark_chat_read_outlined, title: 'Check my messages', opensSettings: true,
        what: 'Looks at links in texts, WhatsApp and other chat apps on this phone, and warns you about scam messages. Nothing about ordinary messages is kept.',
        isOn: () async { await messages.sync(); return messages.enabled; }, turnOn: () async { await messages.openSettings(); await messages.sync(); return messages.enabled; }),
    SetupProtection(id: 'alerts', icon: Icons.notifications_active_outlined, title: 'Warnings on this phone',
        what: 'Lets Guardian show a warning straight away when a call, message or payment looks wrong.',
        isOn: () => Permission.notification.isGranted, turnOn: () async => (await Permission.notification.request()).isGranted),
    SetupProtection(id: 'sim', icon: Icons.sim_card_outlined, title: 'SIM swap alerts',
        what: 'Warns you and your family if someone moves your phone number to another phone.',
        isOn: () async { final s = await PhoneGuard.simStatus(); return s.on && s.permitted; }, turnOn: () => PhoneGuard.setSimWatch(true)),
    SetupProtection(id: 'apps', icon: Icons.install_mobile_outlined, title: 'Check new apps',
        what: 'When an app is installed, Guardian checks what it is allowed to do and where it came from, and tells you if it looks risky.',
        isOn: PhoneGuard.installGuardOn, turnOn: () async { await PhoneGuard.setInstallGuard(true); return PhoneGuard.installGuardOn(); }),
  ];

  /// A fresh install: link → protections → done, once. Then, on a linked phone, the advisor's five questions.
  Future<void> _maybeOnboard() async {
    if (await FirstRunScreen.due(api) && mounted) {
      final completer = Completer<void>();
      WidgetsBinding.instance.addPostFrameCallback((_) async {
        if (mounted) {
          await Navigator.of(context).push<bool>(MaterialPageRoute(fullscreenDialog: true, builder: (_) => FirstRunScreen(api: api, protections: _setupProtections(),
              link: (c) => showPairingDialog(c, api: api, onLinked: () { circle.refresh(); money.refresh(); }))));
          if (mounted) setState(() {});
          _postFlags();
          if (api.linked) { PurchaseAlerts.startWatch(); IdentityBridge.startWatch(); }
        }
        completer.complete();
      });
      await completer.future;
      return;                                  // one setup per launch: the money questions wait for the next start
    }
    if (!await OnboardingScreen.due(api) || !mounted) return;
    WidgetsBinding.instance.addPostFrameCallback((_) async {
      if (!mounted) return;
      final done = await Navigator.of(context).push<bool>(MaterialPageRoute(builder: (_) => OnboardingScreen(api: api), fullscreenDialog: true));
      if (done == true) money.refresh();
    });
  }

  /// "Approve" on an L2/L3 notification opened the app: show that request; approving asks for the fingerprint first.
  Future<void> _approveFromNotification(String id) async {
    if (!mounted || !ready) return;
    await money.refresh();
    if (!mounted) return;
    final p = money.byId(id);
    if (p == null || !p.pending) { say(context, 'That purchase is no longer waiting.'); PurchaseAlerts.cancel(id); return; }
    showPurchaseSheet(context, p, model: money);
  }

  Widget _settingsScreen() => Scaffold(appBar: AppBar(), body: SettingsTab(key: _settingsKey, api: api, callerId: callerId, messages: messages, onOpenMessages: _openMessages,
      onOpenCorrections: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => CorrectionsScreen(api: api))), updater: updater, onCheck: _checkUpdate,
      onSaved: () {
        circle.clear(); circle.refresh(); money.clear(); money.refresh(); setState(() {}); _checkUpdate(); _postFlags(); _refreshMoneyTemplates();
        if (api.linked) PurchaseAlerts.startWatch();
      },
      onFlagsChanged: _postFlags, caregiver: circle.isCaregiver));

  Widget _overview() => Scaffold(appBar: AppBar(title: const Text('This week')), body: ListenableBuilder(listenable: Listenable.merge([circle, calls, messages]),
      builder: (context, _) => HomeTab(api: api, circle: circle, calls: calls, messages: messages, onOpenMessages: _openMessages, update: update,
          onUpdate: () => _showUpdate(update!), onOpenCircle: () => _open('family.circle'), onOpenCalls: () => _open('protect.calls'),
          onOpenSettings: () => _open('settings'), onCheck: _openCheck, onAsk: _ask, onListen: () => _transcribe(calls.manual('')))));

  /// The one router: tabs, screens and sheets by route id ("money.cards", "money.envelope:groceries", "ask"…). Ask
  /// Guardian's suggestions, the tours, the certificate's gaps and every tile go through here; an unknown id lands on Explore.
  Future<void> _open(String route) async {
    if (!mounted) return;
    final nav = Navigator.of(context);
    final i = route.indexOf(':');
    final id = (i < 0 ? route : route.substring(0, i)).trim().toLowerCase();
    final arg = i < 0 ? '' : route.substring(i + 1);
    void tab(int n) {
      nav.popUntil((r) => r.isFirst);
      setState(() => _tab = n);
      if (n == _today || n == _family) circle.refresh();
    }
    Future<T?> go<T>(Widget w) => nav.push<T>(MaterialPageRoute(builder: (_) => w));
    Widget titled(String title, Widget body) => Scaffold(appBar: AppBar(title: Text(title)), body: body);
    switch (id) {
      case 'today' || 'home': tab(_today);
      case 'money': tab(_money);
      case 'protect': tab(2);
      case 'family' || 'family.approvals': tab(_family);
      case 'explore': tab(_explore);
      case 'money.approvals' || 'approvals' || 'money.pending': go(ApprovalsScreen(money: money));
      case 'money.history' || 'purchases': go(ApprovalsScreen(money: money, initialTab: 1));
      case 'money.envelopes' || 'money.budget' || 'budget' || 'envelopes': go(EnvelopesScreen(money: money, open: _open));
      case 'money.envelope' || 'envelope': go(EnvelopeDetailScreen(money: money, category: arg.isEmpty ? 'other' : arg));
      case 'money.cards' || 'cards' || 'money.tap' || 'try_a_tap': go(CardsScreen(money: money));
      case 'money.agents' || 'agents' || 'assistants': go(AgentsScreen(money: money));
      case 'money.connect' || 'agents.connect': go(ConnectAssistantScreen(money: money));
      case 'money.buy' || 'buy' || 'about_to_buy': showAboutToBuy(context, money);
      case 'explore.levels' || 'levels' || 'money.policy' || 'policy' || 'approvals.how': go(HowApprovalsScreen(api: api, policy: money.policy));
      case 'ask' || 'explore.ask' || 'advisor': go(AskGuardianScreen(api: api, open: _open));
      case 'protect.calls' || 'calls':
        go(titled('Calls', CallsTab(store: calls, api: api, onTranscribe: (c) => _transcribe(c), onAsk: (text) => _ask(kind: 'call', text: text),
            onWhoIs: (n) => _open('identity.number:$n'))));
      // Part 8: Identity Shield
      case 'identity' || 'protect.identity' || 'identity.hub' || 'identity_shield': go(titled('', IdentityHub(api: api, open: _open)));
      case 'identity.verify' || 'verify_contact' || 'verify': go(VerifyContactScreen(api: api, open: _open));
      case 'identity.number' || 'whos_this_number' || 'check_number': go(NumberScreen(api: api, initial: arg));
      case 'identity.headers' || 'check_headers' || 'headers': go(HeadersScreen(api: api, initial: arg));
      case 'identity.aliases' || 'aliases' || 'create_alias': go(AliasesScreen(api: api));
      case 'identity.vault' || 'vault': go(VaultScreen(api: api));
      case 'identity.vault.add' || 'add_vault_item': go(VaultScreen(api: api, addKind: arg.isEmpty ? 'drivers_license' : arg));
      case 'identity.freezes' || 'freezes' || 'credit_freeze' || 'freeze_reminder': go(FreezesScreen(api: api));
      case 'identity.photo' || 'check_photo' || 'reverse_image': go(PhotoSentScreen(api: api));
      case 'identity.canary' || 'canary': go(CanaryScreen(api: api));
      // Part 8B: the safe look is the scam-watch report; lookalikes, family checks and Email Trail
      case 'identity.safelook' || 'identity.preview' || 'safe_look' || 'identity.scamwatch' || 'scamwatch' || 'scam_report':
        go(SafeLookScreen(api: api, initial: arg));
      case 'identity.lookalikes' || 'lookalikes' || 'protect.lookalikes': go(LookalikesScreen(api: api));
      case 'family.checks' || 'covered' || 'check_family' || 'family_check': go(FamilyChecksScreen(api: api, initialMember: arg));
      case 'family.consent' || 'who_may_check_me' || 'covered.consent': go(WhoMayCheckMeScreen(api: api));
      case 'family.history' || 'covered.history': go(CheckHistoryScreen(api: api));
      case 'family.photos' || 'covered.photos': go(PhotoLinksScreen(api: api));
      case 'trail' || 'email_trail' || 'who_has_my_email' || 'identity.trail': go(TrailHubScreen(api: api));
      case 'trail.alias': go(arg.isEmpty ? TrailHubScreen(api: api) : TrailAliasScreen(api: api, id: arg));
      case 'trail.optout': go(arg.isEmpty ? TrailHubScreen(api: api) : TrailOptoutScreen(api: api, id: arg));
      case 'trail.choice': go(TrailChoiceScreen(api: api));
      case 'identity.whatis' || 'identity.identify' || 'what_is_this': go(WhatIsThisScreen(api: api, initial: arg));
      case 'identity.ledger' || 'ledger' || 'what_guardian_did': go(LedgerScreen(api: api));
      case 'identity.wontdo': go(titled("What Guardian won't do", ListView(padding: const EdgeInsets.all(20), children: [WontDoNote(api: api)])));
      case 'protect.check' || 'check': _openCheck();
      case 'protect.photo' || 'photo':
        final bytes = await pickPhoto(context, title: 'Photograph a text, email or letter');
        if (bytes != null && mounted) {
          go(ImageCheckScreen(api: api, bytes: bytes, kind: 'auto', onAsk: (text) { Navigator.of(context).pop(); _ask(kind: 'message', text: 'Is this safe? $text'); }));
        }
      case 'protect.messages' || 'messages' || 'connected': _openMessages();
      case 'protect.letters' || 'letters' || 'documents': showLettersSheet(context, api);
      case 'protect.computers' || 'computers': go(ProtectedComputersScreen(api: api));
      case 'protect.devices' || 'devices' || 'network': go(HomeDevicesScreen(api: api));
      case 'protect.accounts' || 'accounts': go(AccountChecklistScreen(api: api));
      case 'protect.tunnel' || 'tunnel' || 'away': go(HomeTunnelScreen(api: api));
      case 'protect.exposure' || 'exposure' || 'my_exposure': go(ExposureScreen(api: api));
      case 'protect.exposure.brokers' || 'people_search': go(BrokersScreen(api: api));
      case 'protect.exposure.password' || 'password_check': go(const PasswordCheckScreen());
      case 'protect.exposure.forwarding' || 'call_forwarding': go(const ForwardingCheckScreen());
      case 'protect.exposure.photo' || 'photo_metadata': go(const PhotoMetaScreen());
      case 'protect.exposure.guides' || 'guides': go(GuidesScreen(api: api));
      case 'protect.optout' || 'protect.exposure.optout' || 'optout' || 'opt_me_out': go(OptoutScreen(api: api));
      case 'protect.tools' || 'protect.pay' || 'protect.safeword' || 'protect.recovery' || 'safety': go(ProtectScreen(api: api, caregiver: circle.isCaregiver));
      case 'protect.money' || 'bank_alerts': go(MoneyScreen(api: api, canAdd: !circle.isCaregiver));
      case 'protect.voicemail' || 'voicemail': go(VoicemailCheckScreen(api: api));
      case 'protect.listen' || 'listen': _transcribe(calls.manual(''));
      case 'family.circle' || 'circle' || 'people':
        go(Scaffold(appBar: AppBar(), body: ListenableBuilder(listenable: circle, builder: (_, __) => CircleTab(api: api, model: circle, onJoin: _joinFromCircle))));
      case 'family.join' || 'join': _joinFromCircle();
      case 'family.drills' || 'drills':
        if (circle.isVerifier && circle.drillable.isNotEmpty) {
          go(RunDrillScreen(api: api, members: circle.drillable));
        } else {
          go(titled('Family drills', ListView(padding: const EdgeInsets.all(20), children: [Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: DrillConsentTile(api: api))])));
        }
      case 'family.kids' || 'kids' || 'child':
        go(titled("Child's phone", ListView(padding: const EdgeInsets.all(20), children: [ChildPhonePanel(api: api, onChanged: _postFlags)])));
      case 'settings' || 'explore.settings' || 'sim' || 'phone' || 'link': go(_settingsScreen());
      case 'manage' || 'admin': go(titled('Manage', AdminTab(api: api)));
      case 'certificate' || 'assurance': go(CertificateScreen(api: api, onOpenTab: _open));
      case 'transparency' || 'privacy': go(TransparencyScreen(api: api));
      case 'corrections' || 'report': go(CorrectionsScreen(api: api));
      case 'overview' || 'week': go(_overview());
      case 'onboarding':
        final done = await go<bool>(OnboardingScreen(api: api));
        if (done == true) money.refresh();
      default:
        final gap = screenForGap(id, api);
        if (gap != null) { go(gap); return; }
        final t = tabForGap(id);
        if (t != null && t != id) { _open(t); return; }
        tab(id.contains('money') || id.contains('budget') ? _money : id.contains('family') ? _family : _explore);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (!ready) return const Scaffold(body: Center(child: CircularProgressIndicator()));
    return ListenableBuilder(listenable: Listenable.merge([circle, calls, messages, money]), builder: (context, _) {
      final pages = [
        TodayTab(api: api, circle: circle, money: money, calls: calls, messages: messages, update: update, onUpdate: update == null ? null : () => _showUpdate(update!),
            open: _open, onListen: () => _transcribe(calls.manual('')), onCheck: _openCheck, onAsk: _ask),
        MoneyHub(money: money, open: _open, caregiver: circle.isCaregiver),
        ProtectGrid(api: api, messages: messages, callerId: callerId, open: _open),
        FamilyTab(api: api, circle: circle, money: money, open: _open),
        ExploreTab(open: _open),
      ];
      return GuardianShell(index: _tab, pages: pages,
          tabs: guardianTabs(money: money.mine.length, family: circle.attention + money.forFamily.length),
          onSelect: (i) {
            setState(() => _tab = i);
            if (i == _today || i == _family) circle.refresh();
            if (i == _today || i == _money) money.refresh();
          });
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
      if (mounted) setState(() { error = plainError(e); progress = null; });
    }
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: Text('Update to ${widget.info.label}'),
    content: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(widget.info.notes.isNotEmpty ? widget.info.notes : 'A newer build is on Guardian at home.'),
      const SizedBox(height: 8),
      Text('${(widget.info.size / 1048576).toStringAsFixed(1)} MB, ${widget.info.abi}. '
           '${trust == ManifestTrust.signed ? 'Your node\'s signature on this release checked out, and the file is checked against its checksum before Android installs it.'
             : trust == ManifestTrust.checksumOnly ? 'Guardian at home does not sign releases yet; the file is checked against its checksum before Android installs it.'
             : 'Guardian at home\'s signature and checksum are checked before Android installs it.'}',
           style: Theme.of(context).textTheme.bodySmall),
      if (progress != null) ...[const SizedBox(height: 12), LinearProgressIndicator(value: progress), const SizedBox(height: 4), Text('Downloading ${(progress! * 100).round()}%')],
      if (error != null) ...[const SizedBox(height: 12), Text(error!, style: TextStyle(color: Theme.of(context).colorScheme.error))],
    ]),
    actions: [
      if (!widget.force) TextButton(onPressed: () => Navigator.pop(context), child: const Text('Later')),
      FilledButton(onPressed: progress == null ? _go : null, child: Text(path == null ? 'Install' : 'Install again')),
    ]);
}
