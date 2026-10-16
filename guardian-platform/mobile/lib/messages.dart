import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'api.dart';
import 'corrections.dart';
import 'theme.dart';

/// One message a connected app showed that read like a scam. Kept only on this phone, and deliberately
/// thin: which app, when, the score, what sounded wrong and the matched phrases. Never the sender, never
/// the message itself.
class FlaggedMessage {
  final String id, app, pkg, advice, link, host;
  final int at, score;
  final List<String> cues, evidence, keys;
  FlaggedMessage({required this.id, required this.app, required this.pkg, required this.at, required this.score,
      this.advice = '', this.link = '', this.host = '', List<String>? cues, List<String>? evidence, List<String>? keys})
      : cues = cues ?? [], evidence = evidence ?? [], keys = keys ?? [];

  String get level => Risk.levelFor(score);
  String get summary => 'A message in $app scored $score: ${cues.take(3).join(', ')}'
      '${link == 'block' || link == 'hold' ? ', and it links to a site on the scam list' : ''}.';

  Map<String, dynamic> toJson() => {'id': id, 'app': app, 'pkg': pkg, 'at': at, 'score': score, 'advice': advice, 'link': link,
      'host': host, 'cues': cues, 'evidence': evidence, 'keys': keys};
  factory FlaggedMessage.fromJson(Map<String, dynamic> j) => FlaggedMessage(
      id: j['id'] as String, app: (j['app'] ?? '') as String, pkg: (j['pkg'] ?? '') as String, at: (j['at'] as num).toInt(),
      score: ((j['score'] as num?) ?? 0).toInt(), advice: (j['advice'] ?? '') as String, link: (j['link'] ?? '') as String,
      host: (j['host'] ?? '') as String, cues: ((j['cues'] as List?) ?? []).map((e) => e.toString()).toList(),
      evidence: ((j['evidence'] as List?) ?? []).map((e) => e.toString()).toList(),
      keys: ((j['keys'] as List?) ?? []).map((e) => e.toString()).toList());
}

class ConnectedApp {
  final String pkg, label; final bool installed; bool on;
  ConnectedApp(this.pkg, this.label, this.installed, this.on);
}

/// Connected apps (Android): with notification access, messages shown by Google Voice, the text app,
/// WhatsApp, Messenger and the like are scored on the phone as they arrive (android/.../MessageWatch.kt).
class MessageStore extends ChangeNotifier {
  static const _ch = MethodChannel('securitycenter/watch');
  static const _key = 'flagged_messages';
  List<FlaggedMessage> messages = [];
  List<ConnectedApp> apps = [];
  List<String> risky = [];           // remote-control apps and unusual accessibility services on this phone
  bool enabled = false;

  int get recent { final cut = DateTime.now().millisecondsSinceEpoch - 7 * 86400000; return messages.where((m) => m.at > cut).length; }
  int get watching => enabled ? apps.where((a) => a.installed && a.on).length : 0;

  Future<void> load() async {
    final p = await SharedPreferences.getInstance();
    messages = ((jsonDecode(p.getString(_key) ?? '[]') as List).cast<Map<String, dynamic>>()).map(FlaggedMessage.fromJson).toList();
    await sync();
  }

  Future<void> _save() async {
    final p = await SharedPreferences.getInstance();
    await p.setString(_key, jsonEncode(messages.map((m) => m.toJson()).toList()));
    notifyListeners();
  }

  /// Pull what the listener flagged while the app was closed, and the current permission and app list.
  Future<void> sync() async {
    try {
      enabled = await _ch.invokeMethod<bool>('enabled') ?? false;
      apps = ((jsonDecode(await _ch.invokeMethod<String>('apps') ?? '[]') as List).cast<Map<String, dynamic>>())
          .map((j) => ConnectedApp(j['pkg'] as String, j['label'] as String, j['installed'] == true, j['on'] == true)).toList();
      risky = ((jsonDecode(await _ch.invokeMethod<String>('riskyApps') ?? '[]') as List)).map((e) => e.toString()).toList();
      for (final j in (jsonDecode(await _ch.invokeMethod<String>('drain') ?? '[]') as List).cast<Map<String, dynamic>>()) {
        final m = FlaggedMessage.fromJson(j);
        if (!messages.any((x) => x.id == m.id)) messages.insert(0, m);
      }
      messages.sort((a, b) => b.at.compareTo(a.at));
      if (messages.length > 200) messages = messages.sublist(0, 200);
    } on MissingPluginException { /* tests / non-Android */ } on PlatformException { /* keep what we have */ }
    await _save();
  }

  Future<void> openSettings() async { try { await _ch.invokeMethod('openSettings'); } catch (_) {} }
  Future<void> setApp(ConnectedApp a, bool on) async {
    a.on = on; notifyListeners();
    try { await _ch.invokeMethod('setApp', {'pkg': a.pkg, 'on': on}); } catch (_) {}
  }
  Future<void> remove(FlaggedMessage m) async { messages.remove(m); await _save(); }
  Future<void> clear() async { messages = []; await _save(); }

  /// Wire notification taps and "Share to Security Center" (text, a picture or a voicemail recording). Returns what the
  /// app was launched with: a flagged message id, shared text, the path of a shared image or audio file, the child's
  /// card (with its kind: "purchase" or "pattern"), or an app-install verdict card (Part 3 #11).
  static Future<({String? message, String? shared, String? sharedImage, String? sharedAudio, bool kidCard, String kidCardKind, Map<String, dynamic>? kidCardData, Map<String, dynamic>? installCard})> bind({
      required void Function(String id) onMessage, required void Function(String text) onShared, void Function(String path)? onSharedImage,
      void Function(String kind, Map<String, dynamic>? card)? onKidCard, void Function(String path)? onSharedAudio, void Function(Map<String, dynamic> card)? onInstallCard}) async {
    _ch.setMethodCallHandler((call) async {
      if (call.method == 'message') onMessage(call.arguments as String);
      if (call.method == 'shared') onShared(call.arguments as String);
      if (call.method == 'sharedImage') onSharedImage?.call(call.arguments as String);
      if (call.method == 'sharedAudio') onSharedAudio?.call(call.arguments as String);
      if (call.method == 'kidCard') {
        final a = call.arguments;
        if (a is Map) { onKidCard?.call((a['kind'] ?? 'purchase').toString(), _card(a['card'])); } else { onKidCard?.call((a ?? 'purchase').toString(), null); }
      }
      if (call.method == 'installCard') { final c = _card(call.arguments); if (c != null) onInstallCard?.call(c); }
      return null;
    });
    try {
      final r = (await _ch.invokeMethod<Map>('launch')) ?? {};
      return (message: r['message'] as String?, shared: r['shared'] as String?, sharedImage: r['sharedImage'] as String?, sharedAudio: r['sharedAudio'] as String?,
          kidCard: r['kidCard'] == true, kidCardKind: (r['kidCardKind'] ?? 'purchase').toString(), kidCardData: _card(r['kidCardJson']), installCard: _card(r['installCard']));
    } catch (_) { return (message: null, shared: null, sharedImage: null, sharedAudio: null, kidCard: false, kidCardKind: 'purchase', kidCardData: null, installCard: null); }
  }

  /// An install card arrives as a JSON string from Kotlin (or a map in tests).
  static Map<String, dynamic>? _card(dynamic v) {
    if (v == null) return null;
    if (v is Map) return v.cast<String, dynamic>();
    try { final j = jsonDecode(v.toString()); return j is Map ? j.cast<String, dynamic>() : null; } catch (_) { return null; }
  }
}

// ------------------------------------------------------------------ Connected apps screen
class ConnectedAppsScreen extends StatelessWidget {
  final MessageStore store; final void Function(String text)? onAsk; final Api? api;
  const ConnectedAppsScreen({super.key, required this.store, this.onAsk, this.api});

  @override
  Widget build(BuildContext context) => ListenableBuilder(listenable: store, builder: (context, _) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final installed = store.apps.where((a) => a.installed).toList();
    final missing = store.apps.where((a) => !a.installed).map((a) => a.label).toList();
    return Scaffold(
      appBar: AppBar(title: const Text('Connected apps')),
      body: RefreshIndicator(onRefresh: store.sync, child: ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 32), children: [
        Panel(color: store.enabled ? Risk.ok.withValues(alpha: .13) : cs.primaryContainer, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Icon(store.enabled ? Icons.mark_chat_read_outlined : Icons.mark_chat_unread_outlined, color: store.enabled ? Risk.ok : cs.onPrimaryContainer),
            const SizedBox(width: 12),
            Expanded(child: Text(store.enabled ? 'Checking messages in ${store.watching} app${store.watching == 1 ? '' : 's'}' : 'Message checking is off',
                style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700))),
          ]),
          const SizedBox(height: 8),
          Text('With notification access, Security Center reads the message notifications of the apps below as they arrive and '
              'warns you when one reads like a scam. It also adds internet calls from unknown numbers to your Calls list.\n\n'
              'Everything is checked on this phone. A link is sent to your own Security Center node only when the wording already '
              'looks wrong. Ordinary messages leave no trace; for a flagged one only the app, the time and the scam phrases are kept, '
              'never who sent it or what it said.', style: t.bodyMedium),
          const SizedBox(height: 12),
          SizedBox(width: double.infinity, child: store.enabled
              ? OutlinedButton(onPressed: store.openSettings, child: const Text('Turn off in Android settings'))
              : FilledButton(onPressed: store.openSettings, child: const Text('Allow notification access'))),
        ])),

        const SectionHeader('Not sure about one message?'),
        Panel(child: Row(children: [
          Icon(Icons.ios_share, color: cs.primary), const SizedBox(width: 14),
          Expanded(child: Text('In any app, select the message or link, tap Share and choose Security Center. It is checked on the spot.', style: t.bodyMedium)),
        ])),

        if (installed.isNotEmpty) const SectionHeader('Apps on this phone'),
        if (installed.isNotEmpty) Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: [
          for (final a in installed) SwitchListTile(value: a.on, onChanged: (v) => store.setApp(a, v),
              title: Text(a.label, style: const TextStyle(fontWeight: FontWeight.w600)),
              subtitle: Text(!store.enabled ? 'Waiting for notification access' : a.on ? 'Messages are checked' : 'Ignored')),
        ])),
        if (missing.isNotEmpty) Padding(padding: const EdgeInsets.fromLTRB(4, 10, 4, 0), child: Text(
            'Also supported when installed: ${missing.join(', ')}.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),

        SectionHeader('Flagged messages', action: store.messages.isEmpty ? null : 'Clear', onAction: store.clear),
        if (store.messages.isEmpty) Padding(padding: const EdgeInsets.symmetric(vertical: 20), child: Text(
            store.enabled ? 'Nothing suspicious so far.' : 'Nothing yet. Turn on message checking above.', style: t.bodyLarge, textAlign: TextAlign.center)),
        for (final m in store.messages) Padding(padding: const EdgeInsets.only(bottom: 10), child: Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Expanded(child: Text('${m.app} · ${timeAgo(m.at / 1000)}', style: t.labelLarge?.copyWith(color: cs.onSurfaceVariant))),
            Pill('Score ${m.score}', color: Risk.of(m.level)),
          ]),
          const SizedBox(height: 8),
          for (final c in m.cues.take(4)) Padding(padding: const EdgeInsets.only(bottom: 2), child: Text('• $c', style: t.bodyLarge)),
          if (m.link == 'block' || m.link == 'hold' || m.link == 'warn') Padding(padding: const EdgeInsets.only(top: 4), child: Text(
              m.link == 'warn' ? 'The link looks risky: ${m.host}' : 'The link is on the scam list: ${m.host}', style: t.bodyLarge?.copyWith(color: Risk.danger, fontWeight: FontWeight.w600))),
          if (m.evidence.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 6), child: Text(
              'Matched: ${m.evidence.take(4).map((e) => '"$e"').join(', ')}', style: t.bodyMedium?.copyWith(fontStyle: FontStyle.italic))),
          if (m.advice.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 8), child: Text(m.advice, style: t.bodyMedium)),
          const SizedBox(height: 10),
          Row(children: [
            if (onAsk != null) Expanded(child: FilledButton.tonal(onPressed: () => onAsk!(m.summary), child: const Text('Ask my circle'))),
            if (onAsk != null) const SizedBox(width: 10),
            Expanded(child: OutlinedButton(child: const Text('It was fine'), onPressed: () async {
              // report the false alarm with what was matched, so the phrase can be muted for everyone
              if (api != null) await sendCorrection(context, api!, kind: 'message', verdict: 'false_alarm', score: m.score, cues: m.keys, evidence: m.evidence);
              await store.remove(m);
            })),
          ]),
        ]))),
      ])));
  });
}
