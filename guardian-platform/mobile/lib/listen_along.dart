import 'dart:async';
import 'package:flutter/material.dart';
import 'package:speech_to_text/speech_to_text.dart' as stt;
import 'package:uuid/uuid.dart';
import 'api.dart';
import 'cues.dart';
import 'redact.dart';
import 'session_submit.dart';

/// Listen-along: the person puts the call on speaker; the phone's own speech
/// recogniser turns it into text; the cue engine (on-device) scores it live.
/// Audio never leaves the phone. Text goes to the server only if the person
/// linked one, and only so the trusted contact can be told.
class ListenAlongScreen extends StatefulWidget {
  final Api api;
  final String? number;
  const ListenAlongScreen({super.key, required this.api, this.number});
  @override
  State<ListenAlongScreen> createState() => _ListenAlongState();
}

class _ListenAlongState extends State<ListenAlongScreen> {
  final _speech = stt.SpeechToText();
  final _state = CallState();
  final _callId = const Uuid().v4();
  bool _listening = false, _available = false, _escalated = false;
  String _partial = '';
  String? _error;
  Timer? _keepAlive;
  Timer? _silence;
  bool _heardAnything = false, _silentWarning = false;

  @override
  void initState() { super.initState(); _init(); }

  Future<void> _init() async {
    _available = await _speech.initialize(
      onStatus: (s) { if (s == 'notListening' && _listening) _restart(); },
      onError: (e) => setState(() => _error = 'Microphone problem: ${e.errorMsg}'));
    setState(() {});
    if (_available) _start();
  }

  Future<void> _start() async {
    setState(() => _listening = true);
    // Android 10+ usually gives other apps silence while a phone call holds the microphone. If nothing at
    // all is recognised for a while, say so instead of looking like a quiet, safe call.
    _silence ??= Timer(const Duration(seconds: 25), () { if (mounted && !_heardAnything) setState(() => _silentWarning = true); });
    await _speech.listen(
      onResult: (r) {
        final text = r.recognizedWords;
        if (text.isNotEmpty && !_heardAnything) setState(() { _heardAnything = true; _silentWarning = false; });
        if (r.finalResult) { _ingest(text); setState(() => _partial = ''); }
        else { setState(() => _partial = text); }
      },
      listenOptions: stt.SpeechListenOptions(partialResults: true, listenMode: stt.ListenMode.dictation, cancelOnError: false),
      pauseFor: const Duration(seconds: 4),
      listenFor: const Duration(minutes: 20),
    );
  }

  void _restart() { if (!mounted || !_listening) return; Future.delayed(const Duration(milliseconds: 300), _start); }

  CallSession? _session;

  void _ingest(String raw) {
    // Redact FIRST. From here on nothing sees the raw words: not the cue engine's transcript log,
    // not the server, not the envelope.
    final text = redact(raw).text;
    final fresh = _state.feed(text);
    _session ??= CallSession('');
    _session!.ingest(raw, fresh);
    setState(() {});
    if (fresh.isNotEmpty && widget.api.linked) {
      widget.api.analyze(_callId, text).catchError((_) => <String, dynamic>{});
    }
    if (_state.score >= 75 && !_escalated) _escalate();
  }

  /// Offer to record the call's shape for training. Only asked when the call scored at least "caution";
  /// the person can always decline and nothing is sent.
  Future<void> _offerSubmit() async {
    if (_session == null || _state.score < 25 || !widget.api.linked || !mounted) return;
    final ok = await showDialog<bool>(context: context, builder: (c) => AlertDialog(
      title: const Text('Help stop this scam?'),
      content: const Text('Security Center can keep a record of what the caller tried. Numbers, names, codes and '
          'account details were already removed on this phone. No audio was recorded. The record is sealed so the '
          'server itself cannot read it.'),
      actions: [TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('No thanks')),
                FilledButton(onPressed: () => Navigator.pop(c, true), child: const Text('Send the record'))]));
    if (ok != true) return;
    try {
      final h = await widget.api.household();
      final s = CallSession(h)..tags.addAll(_session!.tags)..redactedLines.addAll(_session!.redactedLines)..indicators.addAll(_session!.indicators);
      await s.submit(widget.api, _state.score, _state.cues.map((c) => c.key).toSet().toList());
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Record sent')));
    } catch (_) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Could not send the record')));
    }
  }

  Future<void> _escalate() async {
    _escalated = true;
    if (!widget.api.linked) return;
    final summary = _state.cues.map((c) => c.label).toSet().take(3).join(', ');
    try { await widget.api.escalate(_callId, widget.number, _state.score, summary); } catch (_) {}
  }

  Future<void> _stop() async {
    _listening = false;
    _keepAlive?.cancel();
    await _speech.stop();
    if (widget.api.linked) { widget.api.analyze(_callId, '', isFinal: true).catchError((_) => <String, dynamic>{}); }
    await _offerSubmit();
    if (mounted) Navigator.of(context).pop(_state);
  }

  @override
  void dispose() { _speech.cancel(); _keepAlive?.cancel(); _silence?.cancel(); super.dispose(); }

  Color _levelColor(BuildContext c) => switch (_state.level) {
    'danger' => const Color(0xFFA3231F), 'warning' => const Color(0xFFB4471C),
    'caution' => const Color(0xFF8A5F00), _ => const Color(0xFF2F7D4F) };

  @override
  Widget build(BuildContext context) {
    final color = _levelColor(context);
    final t = Theme.of(context).textTheme;
    return Scaffold(
      appBar: AppBar(title: const Text('Listening along')),
      body: Column(children: [
        AnimatedContainer(
          duration: const Duration(milliseconds: 250),
          width: double.infinity, color: color, padding: const EdgeInsets.fromLTRB(20, 24, 20, 24),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(_state.level == 'danger' ? 'Hang up' : _state.level == 'clear' ? 'Listening' : 'Be careful',
                style: t.headlineLarge?.copyWith(color: Colors.white, fontWeight: FontWeight.w700)),
            const SizedBox(height: 6),
            Text(_state.summary, style: t.titleMedium?.copyWith(color: Colors.white)),
            if (_escalated) Padding(padding: const EdgeInsets.only(top: 8),
              child: Text('Your trusted contact has been told.', style: t.bodyMedium?.copyWith(color: Colors.white70))),
          ]),
        ),
        if (_silentWarning) Padding(padding: const EdgeInsets.fromLTRB(20, 16, 20, 0), child: Text(
            'Nothing has been heard yet. On many Android phones the call keeps the microphone to itself, even on speaker. '
            'If this stays empty, run listen-along on a second device (a tablet) next to the phone on speaker.',
            style: t.bodyMedium?.copyWith(color: Theme.of(context).colorScheme.error))),
        if (!_available) Padding(padding: const EdgeInsets.all(20),
          child: Text(_error ?? 'Speech recognition is not available on this phone.', style: t.bodyLarge)),
        Expanded(
          child: ListView(padding: const EdgeInsets.all(16), children: [
            if (_state.cues.isEmpty)
              Padding(padding: const EdgeInsets.symmetric(vertical: 24),
                child: Text('Put the call on speaker. Warnings appear here as soon as something sounds wrong.',
                    style: t.bodyLarge, textAlign: TextAlign.center)),
            for (final c in _state.cues.reversed) _CueTile(c),
            if (_partial.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 12),
              child: Text(_partial, style: t.bodyMedium?.copyWith(color: Theme.of(context).hintColor))),
          ]),
        ),
        SafeArea(child: Padding(padding: const EdgeInsets.all(16), child: Row(children: [
          Expanded(child: FilledButton(
            style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(56)),
            onPressed: _stop, child: const Text('Stop listening', style: TextStyle(fontSize: 18)))),
        ]))),
      ]),
    );
  }
}

class _CueTile extends StatelessWidget {
  final Cue cue;
  const _CueTile(this.cue);
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    return Card(margin: const EdgeInsets.only(bottom: 10), child: Padding(padding: const EdgeInsets.all(14),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(cue.label, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700)),
        const SizedBox(height: 4),
        Text('Heard: "${cue.evidence}"', style: t.bodyMedium?.copyWith(fontStyle: FontStyle.italic)),
        const SizedBox(height: 6),
        Text(cue.advice, style: t.bodyLarge),
      ])));
  }
}
