import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:permission_handler/permission_handler.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'api.dart';
import 'theme.dart';
import 'corrections.dart';

/// One suspect call, kept only on this phone. The transcript is the *redacted* text listen-along heard
/// (numbers, names, codes and account details already removed); there is never any audio.
class SuspectCall {
  final String id, number, action, category, reason;
  final int at;                 // ms since epoch, when the call rang
  int? durationSec;             // from the call log (if allowed), else the transcription length
  bool durationFromLog;
  List<String> transcript;
  int score;
  List<String> cues;
  List<String> keys, evidence;      // cue keys and matched phrases, for corrections
  /// Part 3 #8: what the phone network said about the caller's number (STIR/SHAKEN, Android 11+):
  /// "verified", "not_verified", "failed" or "" when the network said nothing.
  final String verification;
  SuspectCall({required this.id, required this.number, required this.at, required this.action, required this.category,
      this.reason = '', this.durationSec, this.durationFromLog = false, List<String>? transcript, this.score = 0, List<String>? cues,
      List<String>? keys, List<String>? evidence, this.verification = ''})
      : transcript = transcript ?? [], cues = cues ?? [], keys = keys ?? [], evidence = evidence ?? [];

  bool get hasTranscript => transcript.isNotEmpty;
  String get level => score >= 75 ? 'danger' : score >= 50 ? 'warning' : score >= 25 ? 'caution' : 'clear';
  /// The Calls-tab line for the network's verdict, or '' when there is nothing to say.
  String get verificationWords => switch (verification) {
    'failed' => 'The phone network says this number was faked',
    'not_verified' => 'The phone network could not verify this number',
    'verified' => 'The phone network verified this number is real',
    _ => '' };

  Map<String, dynamic> toJson() => {'id': id, 'number': number, 'at': at, 'action': action, 'category': category, 'reason': reason,
      'duration': durationSec, 'fromLog': durationFromLog, 'transcript': transcript, 'score': score, 'cues': cues, 'keys': keys, 'evidence': evidence,
      if (verification.isNotEmpty) 'verification': verification};
  factory SuspectCall.fromJson(Map<String, dynamic> j) => SuspectCall(
      id: j['id'] as String, number: (j['number'] ?? '') as String, at: (j['at'] as num).toInt(), action: (j['action'] ?? 'allow') as String,
      category: (j['category'] ?? 'unknown') as String, reason: (j['reason'] ?? '') as String, durationSec: (j['duration'] as num?)?.toInt(),
      verification: (j['verification'] ?? '').toString(),
      durationFromLog: j['fromLog'] == true, transcript: ((j['transcript'] as List?) ?? []).map((e) => e.toString()).toList(),
      score: ((j['score'] as num?) ?? 0).toInt(), cues: ((j['cues'] as List?) ?? []).map((e) => e.toString()).toList(),
      keys: ((j['keys'] as List?) ?? []).map((e) => e.toString()).toList(), evidence: ((j['evidence'] as List?) ?? []).map((e) => e.toString()).toList());
}

class CallStore extends ChangeNotifier {
  static const _ch = MethodChannel('securitycenter/calls');
  static const _key = 'suspect_calls';
  List<SuspectCall> calls = [];

  Future<void> load() async {
    final p = await SharedPreferences.getInstance();
    calls = ((jsonDecode(p.getString(_key) ?? '[]') as List).cast<Map<String, dynamic>>()).map(SuspectCall.fromJson).toList();
    await sync();
  }

  Future<void> _save() async {
    final p = await SharedPreferences.getInstance();
    await p.setString(_key, jsonEncode(calls.map((c) => c.toJson()).toList()));
    notifyListeners();
  }

  /// Pull calls the screening service recorded while the app was closed, and fill in durations.
  Future<void> sync() async {
    try {
      final raw = await _ch.invokeMethod<String>('drain') ?? '[]';
      for (final j in (jsonDecode(raw) as List).cast<Map<String, dynamic>>()) {
        final c = SuspectCall.fromJson(j);
        if (!calls.any((x) => x.id == c.id)) calls.insert(0, c);
      }
      for (final c in calls.where((c) => !c.durationFromLog && DateTime.now().millisecondsSinceEpoch - c.at > 30000)) {
        final d = await _ch.invokeMethod<int>('duration', {'number': c.number, 'at': c.at});
        if (d != null) { c.durationSec = d; c.durationFromLog = true; }
      }
      calls.sort((a, b) => b.at.compareTo(a.at));
      if (calls.length > 300) calls = calls.sublist(0, 300);
    } on MissingPluginException { /* tests / non-Android */ } on PlatformException { /* keep what we have */ }
    await _save();
  }

  SuspectCall? byId(String id) { for (final c in calls) { if (c.id == id) return c; } return null; }

  /// A call the person started transcribing by hand, with no screening record (e.g. a contact, or iOS).
  SuspectCall manual(String number) {
    final c = SuspectCall(id: 'm${DateTime.now().millisecondsSinceEpoch}', number: number.isEmpty ? 'Unknown number' : number,
        at: DateTime.now().millisecondsSinceEpoch, action: 'allow', category: 'manual');
    calls.insert(0, c);
    return c;
  }

  Future<void> attach(SuspectCall c, {required List<String> transcript, required int score, required List<String> cues, required int listenedSec,
      List<String> keys = const [], List<String> evidence = const []}) async {
    c.transcript = transcript; c.score = score; c.cues = cues; c.keys = List.of(keys); c.evidence = List.of(evidence);
    if (!c.durationFromLog) c.durationSec = listenedSec;
    await _save();
  }

  Future<void> deleteTranscript(SuspectCall c) async { c.transcript = []; c.cues = []; c.keys = []; c.evidence = []; c.score = 0; await _save(); }

  /// "This was fine": forget the call, never flag this number again on this phone, and tell the node.
  Future<void> falseDetection(SuspectCall c, Api api) async {
    calls.remove(c);
    try { await _ch.invokeMethod('trust', {'number': c.number}); } catch (_) {}
    if (api.linked && c.number.isNotEmpty && c.category != 'manual') { try { await api.report(c.number, 'safe', 0); } catch (_) {} }
    // what the engine matched goes to the corrections queue (never the number or the transcript)
    if (api.linked && c.score >= 25) { try { await api.correction({'kind': 'call', 'verdict': 'false_alarm', 'score': c.score, 'cues': c.keys, 'evidence': c.evidence}); } catch (_) {} }
    await _save();
  }

  Future<void> remove(SuspectCall c) async { calls.remove(c); await _save(); }

  static Future<bool> unknownIsSuspect() async { try { return await _ch.invokeMethod<bool>('unknownIsSuspect') ?? true; } catch (_) { return true; } }
  static Future<void> setUnknownIsSuspect(bool on) async { try { await _ch.invokeMethod('setUnknownIsSuspect', {'on': on}); } catch (_) {} }

  /// Wire notification taps ("Transcribe") to the app. Returns the call id the app was launched for, if any.
  static Future<String?> bindOpen(void Function(String id) onOpen) async {
    _ch.setMethodCallHandler((call) async { if (call.method == 'open') onOpen(call.arguments as String); return null; });
    try { return await _ch.invokeMethod<String>('launchedFor'); } catch (_) { return null; }
  }
}

String formatDuration(int? s) {
  if (s == null) return 'duration unknown';
  if (s < 60) return '${s}s';
  return '${s ~/ 60}m ${(s % 60).toString().padLeft(2, '0')}s';
}

String formatWhen(int ms) {
  final d = DateTime.fromMillisecondsSinceEpoch(ms);
  final now = DateTime.now();
  final hm = '${d.hour.toString().padLeft(2, '0')}:${d.minute.toString().padLeft(2, '0')}';
  if (d.year == now.year && d.month == now.month && d.day == now.day) return 'Today $hm';
  return '${d.day}/${d.month} $hm';
}

// ------------------------------------------------------------------ Calls tab
class CallsTab extends StatefulWidget {
  final CallStore store; final Api api; final void Function(SuspectCall) onTranscribe; final void Function(String text)? onAsk;
  /// Part 8: "Who's this number?" for a number on the list (or typed in): the Identity Shield number check.
  final void Function(String number)? onWhoIs;
  const CallsTab({super.key, required this.store, required this.api, required this.onTranscribe, this.onAsk, this.onWhoIs});
  @override
  State<CallsTab> createState() => _CallsTabState();
}

class _CallsTabState extends State<CallsTab> {
  bool? unknownOn;
  bool logAllowed = false, notifyAllowed = true;

  @override
  void initState() {
    super.initState();
    widget.store.addListener(_changed);
    _perm();
    CallStore.unknownIsSuspect().then((v) => setState(() => unknownOn = v));
    widget.store.sync();
  }
  @override
  void dispose() { widget.store.removeListener(_changed); super.dispose(); }
  void _changed() { if (mounted) setState(() {}); }

  Future<void> _perm() async {
    // permission_handler's "phone" group requests what the manifest declares: here only READ_CALL_LOG
    try {
      final l = await Permission.phone.status;
      final n = await Permission.notification.status;
      if (mounted) setState(() { logAllowed = l.isGranted; notifyAllowed = n.isGranted; });
    } catch (_) { /* no permission plugin (tests, desktop): leave the hints as they are */ }
  }

  Color _color(BuildContext c, SuspectCall s) => switch (s.hasTranscript ? s.level : (s.action == 'reject' ? 'danger' : 'none')) {
    'danger' => Risk.danger, 'warning' => Risk.warning, 'caution' => Risk.caution,
    'clear' => Risk.ok, _ => Theme.of(c).colorScheme.outline };

  String _status(SuspectCall s) {
    final v = s.verification == 'failed' || s.verification == 'not_verified' ? '\n${s.verificationWords}' : '';
    if (s.action == 'reject') return 'Rejected before it rang$v';
    if (s.hasTranscript) {
      return '${switch (s.level) { 'clear' => 'Listened to: nothing suspicious', 'danger' => 'Listened to: looks like a scam', 'warning' => 'Listened to: risky',
          _ => 'Listened to: a little unusual' }}$v';
    }
    return '${s.category == 'unknown' ? 'Unknown number, not transcribed' : 'Reported ${s.category}, not transcribed'}$v';
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final calls = widget.store.calls;
    final rejected = calls.where((c) => c.action == 'reject').length;
    final risky = calls.where((c) => c.hasTranscript && c.score >= 50).length;
    return SafeArea(child: RefreshIndicator(onRefresh: widget.store.sync, child: ListView(padding: const EdgeInsets.fromLTRB(20, 20, 20, 32), children: [
      const PageHeader('Suspect calls', subtitle: 'Calls Guardian stopped or flagged'),
      const SizedBox(height: 12),
      if (largeText(context))
        Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          StatTile(icon: Icons.phone_callback_outlined, value: '${calls.length}', label: 'On the list'),
          const SizedBox(height: 10),
          StatTile(icon: Icons.phone_disabled_outlined, value: '$rejected', label: 'Stopped before ringing', color: Risk.danger),
          const SizedBox(height: 10),
          StatTile(icon: Icons.description_outlined, value: '$risky', label: 'Risky calls listened to', color: Risk.warning),
        ])
      else IntrinsicHeight(child: Row(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Expanded(child: StatTile(icon: Icons.phone_callback_outlined, value: '${calls.length}', label: 'On the list')),
        const SizedBox(width: 10),
        Expanded(child: StatTile(icon: Icons.phone_disabled_outlined, value: '$rejected', label: 'Stopped before ringing', color: Risk.danger)),
        const SizedBox(width: 10),
        Expanded(child: StatTile(icon: Icons.description_outlined, value: '$risky', label: 'Risky calls listened to', color: Risk.warning)),
      ])),
      const SizedBox(height: 12),
      Text('Calls from reported numbers${unknownOn == true ? ' and from numbers not in your contacts' : ''} land here automatically. '
          'Transcripts stay on this phone, with numbers, names and codes already removed.', style: t.bodyMedium),
      const SizedBox(height: 8),
      SwitchListTile(contentPadding: EdgeInsets.zero, value: unknownOn ?? true, title: const Text('Treat unknown numbers as suspect'),
          subtitle: const Text('Off: only numbers reported as scam, spam or robocall'),
          onChanged: (v) async { await CallStore.setUnknownIsSuspect(v); setState(() => unknownOn = v); }),
      if (!notifyAllowed) _Hint(icon: Icons.notifications_off_outlined, text: 'Allow notifications so a suspect call can offer "Transcribe" while it rings.',
          action: 'Allow', onTap: () async { await Permission.notification.request(); _perm(); }),
      if (!logAllowed) _Hint(icon: Icons.timer_outlined, text: 'Allow access to the call log to show how long each suspect call lasted. Only these calls are looked up.',
          action: 'Allow', onTap: () async { await [Permission.phone].request(); await _perm(); await widget.store.sync(); }),
      const SizedBox(height: 8),
      if (widget.onWhoIs != null) Padding(padding: const EdgeInsets.only(bottom: 10), child: OutlinedButton.icon(icon: const Icon(Icons.phone_forwarded_outlined),
          label: const Text("Who's this number?"), onPressed: () => widget.onWhoIs!(''))),
      if (calls.isEmpty) Padding(padding: const EdgeInsets.symmetric(vertical: 32), child: Text(
          'No suspect calls yet. Make sure call screening is on (Settings, Protection).', style: t.bodyLarge, textAlign: TextAlign.center)),
      for (final s in calls) Padding(padding: const EdgeInsets.only(bottom: 10), child: Panel(padding: const EdgeInsets.symmetric(vertical: 4), child: ListTile(
        leading: CircleAvatar(backgroundColor: _color(context, s), child: Icon(s.hasTranscript ? Icons.description_outlined : Icons.phone_callback, color: Colors.white)),
        title: Text(s.number, style: const TextStyle(fontWeight: FontWeight.w600)),
        subtitle: Text('${formatWhen(s.at)} · ${formatDuration(s.durationSec)}${s.durationSec != null && !s.durationFromLog ? ' listened' : ''}\n${_status(s)}'),
        isThreeLine: true,
        onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => CallDetail(store: widget.store, api: widget.api, call: s,
            onTranscribe: widget.onTranscribe, onAsk: widget.onAsk, onWhoIs: widget.onWhoIs))),
      ))),
    ])));
  }
}

class _Hint extends StatelessWidget {
  final IconData icon; final String text, action; final VoidCallback onTap;
  const _Hint({required this.icon, required this.text, required this.action, required this.onTap});
  @override
  Widget build(BuildContext context) => Padding(padding: const EdgeInsets.only(bottom: 10), child: Panel(padding: const EdgeInsets.fromLTRB(16, 14, 12, 6),
      child: SpreadRow(leading: Icon(icon), main: Text(text, style: Theme.of(context).textTheme.bodyMedium), trailing: TextButton(onPressed: onTap, child: Text(action)))));
}

class CallDetail extends StatefulWidget {
  final CallStore store; final Api api; final SuspectCall call; final void Function(SuspectCall) onTranscribe; final void Function(String text)? onAsk;
  final void Function(String number)? onWhoIs;
  const CallDetail({super.key, required this.store, required this.api, required this.call, required this.onTranscribe, this.onAsk, this.onWhoIs});
  @override
  State<CallDetail> createState() => _CallDetailState();
}

class _CallDetailState extends State<CallDetail> {
  @override
  Widget build(BuildContext context) {
    final s = widget.call; final t = Theme.of(context).textTheme;
    return Scaffold(
      appBar: AppBar(title: Text(s.number)),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        Text('${formatWhen(s.at)} · ${formatDuration(s.durationSec)}${s.durationFromLog ? '' : (s.durationSec != null ? ' listened' : '')}', style: t.titleMedium),
        if (s.reason.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 4), child: Text(s.reason, style: t.bodyMedium)),
        if (s.verificationWords.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 8), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(s.verification == 'verified' ? Icons.verified_outlined : Icons.phonelink_erase_outlined, size: 20, color: s.verification == 'verified' ? Risk.ok : Risk.caution),
          const SizedBox(width: 8),
          Expanded(child: Text('${s.verificationWords}.${s.verification == 'verified' ? '' : ' Scammers fake the number they call from, so a familiar-looking number means nothing here.'}',
              style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w600))),
        ])),
        const SizedBox(height: 16),
        if (s.cues.isNotEmpty) ...[
          Text('What sounded wrong', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700)),
          const SizedBox(height: 6),
          for (final c in s.cues) Padding(padding: const EdgeInsets.only(bottom: 4), child: Text('• $c', style: t.bodyLarge)),
          const SizedBox(height: 16),
        ],
        Text('Transcript', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700)),
        const SizedBox(height: 6),
        if (!s.hasTranscript) Text(s.action == 'reject' ? 'This call was rejected before it rang, so there is nothing to transcribe.'
            : 'Not transcribed.', style: t.bodyLarge)
        else Panel(child: SelectableText(s.transcript.join('\n'), style: t.bodyLarge)),
        const SizedBox(height: 24),
        if (!s.hasTranscript && s.action != 'reject') FilledButton.icon(icon: const Icon(Icons.hearing), label: const Text('Transcribe this call now'),
            onPressed: () { Navigator.pop(context); widget.onTranscribe(s); }),
        // the question carries what sounded wrong, never the number or the transcript
        if (widget.onAsk != null && s.action != 'reject') Padding(padding: const EdgeInsets.only(bottom: 8), child: FilledButton.tonalIcon(
            icon: const Icon(Icons.front_hand_outlined), label: const Text('Ask my circle about this call'),
            onPressed: () { Navigator.pop(context); widget.onAsk!(s.cues.isEmpty ? 'I had a call I am not sure about.'
                : 'I had a call that scored ${s.score}: ${s.cues.take(3).join(', ')}.'); })),
        if (widget.onWhoIs != null && s.number.isNotEmpty) Padding(padding: const EdgeInsets.only(bottom: 8), child: OutlinedButton.icon(
            icon: const Icon(Icons.phone_forwarded_outlined), label: const Text("Who's this number?"), onPressed: () => widget.onWhoIs!(s.number))),
        if (s.hasTranscript) OutlinedButton.icon(icon: const Icon(Icons.delete_outline), label: const Text('Delete transcript'),
            onPressed: () async { await widget.store.deleteTranscript(s); if (mounted) setState(() {}); }),
        const SizedBox(height: 8),
        OutlinedButton.icon(icon: const Icon(Icons.verified_outlined), label: const Text('False detection: this caller is fine'),
            onPressed: () async {
              final ok = await showDialog<bool>(context: context, builder: (c) => AlertDialog(
                title: const Text('Mark as a false detection?'),
                content: const Text('The call and its transcript are deleted, this number is never flagged on this phone again, '
                    'and Security Center is told it is safe.'),
                actions: [TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('Cancel')),
                          FilledButton(onPressed: () => Navigator.pop(c, true), child: const Text('Mark as fine'))]));
              if (ok == true) { await widget.store.falseDetection(s, widget.api); if (context.mounted) Navigator.pop(context); }
            }),
        if (s.action != 'reject' && s.score < 25) TextButton.icon(icon: const Icon(Icons.report_gmailerrorred), label: const Text('This was a scam and it was not flagged'),
            onPressed: () => reportSheet(context, widget.api, verdict: 'missed', kind: 'call')),
        TextButton.icon(icon: const Icon(Icons.delete_forever_outlined), label: const Text('Remove from list'),
            onPressed: () async { await widget.store.remove(s); if (context.mounted) Navigator.pop(context); }),
      ]));
  }
}
