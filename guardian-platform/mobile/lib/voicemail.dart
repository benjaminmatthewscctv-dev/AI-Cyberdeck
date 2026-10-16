// Part 3 #9: a voicemail shared into the app ("Share" → Security Center from the voicemail or files app).
// The phone's speech recogniser is microphone-only, so the voicemail is played out loud and the listen-along
// recogniser hears it: a simple "hold the phone near the speaker" flow. The audio never leaves the phone.
import 'package:flutter/material.dart';
import 'api.dart';
import 'cues.dart';
import 'listen_along.dart';
import 'phone_guard.dart';
import 'theme.dart';

class VoicemailCheckScreen extends StatefulWidget {
  final Api api;
  /// Path of the shared audio file in the app cache (Android copied it), or null when only the explanation is wanted.
  final String? path;
  const VoicemailCheckScreen({super.key, required this.api, this.path});
  @override
  State<VoicemailCheckScreen> createState() => _VoicemailCheckScreenState();
}

class _VoicemailCheckScreenState extends State<VoicemailCheckScreen> {
  bool playing = false; CallState? result; String? err;

  Future<void> _play() async {
    if (widget.path == null) return;
    final ok = await PhoneGuard.playAudio(widget.path!);
    if (!mounted) return;
    setState(() { playing = ok; err = ok ? null : 'This phone could not play that recording. Play it from your voicemail app instead and hold the phone near it.'; });
  }

  Future<void> _listen() async {
    final r = await Navigator.of(context).push<CallState>(MaterialPageRoute(builder: (_) => ListenAlongScreen(api: widget.api, number: 'Voicemail')));
    await PhoneGuard.stopAudio();
    if (mounted) setState(() { playing = false; result = r; });
  }

  @override
  void dispose() { PhoneGuard.stopAudio(); super.dispose(); }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final r = result;
    return Scaffold(
      appBar: AppBar(title: const Text('Check a voicemail')),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [Icon(Icons.voicemail, color: cs.primary, size: 28), const SizedBox(width: 12),
            Expanded(child: Text('Play it near the phone\'s microphone', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700)))]),
          const SizedBox(height: 8),
          Text('The phone listens the same way it does on a call, with its own speech recogniser. Nothing is recorded or uploaded; '
              'the words are checked on this phone for the signs of a scam.', style: t.bodyMedium),
          const SizedBox(height: 12),
          _Step(n: 1, text: widget.path != null ? 'Tap "Play the voicemail". It plays through the loudspeaker.'
              : 'Open the voicemail in your phone or voicemail app and get ready to play it on speaker.'),
          const _Step(n: 2, text: 'Tap "Start listening" and hold the phone so the speaker and the microphone are close. On another phone or a tablet works even better.'),
          const _Step(n: 3, text: 'Warnings appear as the words are heard. Tap "Stop listening" when the message ends.'),
        ])),
        if (err != null) Padding(padding: const EdgeInsets.only(top: 12), child: Text(err!, style: t.bodyMedium?.copyWith(color: Risk.caution))),
        const SizedBox(height: 16),
        if (widget.path != null) FilledButton.tonalIcon(onPressed: playing ? () async { await PhoneGuard.stopAudio(); setState(() => playing = false); } : _play,
            icon: Icon(playing ? Icons.stop : Icons.play_arrow), label: Text(playing ? 'Stop playing' : 'Play the voicemail')),
        const SizedBox(height: 8),
        FilledButton.icon(onPressed: _listen, icon: const Icon(Icons.hearing), label: const Text('Start listening')),
        if (r != null) ...[
          const SizedBox(height: 16),
          Panel(color: Risk.of(r.level).withValues(alpha: .14), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(r.level == 'clear' ? 'Nothing suspicious was heard' : r.summary, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800, color: Risk.of(r.level))),
            const SizedBox(height: 6),
            if (r.cues.isEmpty) Text(r.transcript.isEmpty ? 'Nothing was heard. Try again with the volume up and the phone closer.' : 'Score ${r.score}. If the message still worries you, ask your circle.', style: t.bodyMedium),
            for (final c in r.cues.map((c) => c.label).toSet().take(5)) Padding(padding: const EdgeInsets.only(top: 4), child: Text('• $c', style: t.bodyLarge)),
            if (r.cues.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 8), child: Text('Do not call the number in the message back. Use the number on your card or bill.', style: t.bodyMedium)),
          ])),
        ],
      ]));
  }
}

class _Step extends StatelessWidget {
  final int n; final String text;
  const _Step({required this.n, required this.text});
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Padding(padding: const EdgeInsets.only(bottom: 8), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
      CircleAvatar(radius: 13, backgroundColor: cs.primaryContainer, child: Text('$n', style: TextStyle(color: cs.onPrimaryContainer, fontWeight: FontWeight.w700, fontSize: 13))),
      const SizedBox(width: 10),
      Expanded(child: Text(text, style: Theme.of(context).textTheme.bodyLarge)),
    ]));
  }
}
