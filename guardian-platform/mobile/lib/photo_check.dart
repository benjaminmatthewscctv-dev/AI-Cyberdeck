// Photograph a text, email, letter or bill and have the node's reader look at it (area 2 and area 6).
// The photo is shrunk on the phone (≤1600 px, JPEG q80) before upload; the reply is shown as one calm card:
// what it says, the verdict, one reason, and the next action ("Report to carrier" for a text message).
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:image/image.dart' as img;
import 'package:image_picker/image_picker.dart';
import 'package:url_launcher/url_launcher.dart';
import 'api.dart';
import 'theme.dart';

/// Shrink a photo to at most [maxSide] px on its long side and re-encode it as a JPEG. Pure, so it can run in
/// an isolate (`compute`) and in tests. Anything the decoder cannot read is returned unchanged.
Uint8List shrinkImage(Uint8List bytes, {int maxSide = 1600, int quality = 80}) {
  final decoded = img.decodeImage(bytes);
  if (decoded == null) return bytes;
  var im = img.bakeOrientation(decoded);                     // a phone photo carries its rotation in EXIF
  if (im.width > maxSide || im.height > maxSide) {
    im = im.width >= im.height
        ? img.copyResize(im, width: maxSide, interpolation: img.Interpolation.average)
        : img.copyResize(im, height: maxSide, interpolation: img.Interpolation.average);
  }
  return Uint8List.fromList(img.encodeJpg(im, quality: quality));
}

Uint8List _shrinkEntry(Uint8List b) => shrinkImage(b);

/// Ask where the photo comes from (camera or the photo library), then return its bytes, or null.
Future<Uint8List?> pickPhoto(BuildContext context, {String title = 'Photograph it'}) async {
  final src = await showModalBottomSheet<ImageSource>(context: context, showDragHandle: true, builder: (c) {
    final t = Theme.of(c).textTheme;
    return SafeArea(child: Column(mainAxisSize: MainAxisSize.min, children: [
      Padding(padding: const EdgeInsets.fromLTRB(20, 0, 20, 8), child: Text(title, style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800))),
      ListTile(leading: const Icon(Icons.photo_camera_outlined, size: 30), title: Text('Take a photo', style: t.titleMedium),
          subtitle: const Text('Point the camera at the screen, letter or bill'), onTap: () => Navigator.pop(c, ImageSource.camera)),
      ListTile(leading: const Icon(Icons.photo_library_outlined, size: 30), title: Text('Choose from my photos', style: t.titleMedium),
          subtitle: const Text('A screenshot or a photo you already took'), onTap: () => Navigator.pop(c, ImageSource.gallery)),
      const SizedBox(height: 8),
    ]));
  });
  if (src == null) return null;
  try {
    // image_picker asks for the camera itself and already resizes on the way in; shrinkImage is the backstop.
    final x = await ImagePicker().pickImage(source: src, maxWidth: 1600, maxHeight: 1600, imageQuality: 80, requestFullMetadata: false);
    return x == null ? null : await x.readAsBytes();
  } catch (e) {
    if (context.mounted) ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('The photo could not be opened. Try another one.')));
    return null;
  }
}

/// Upload one photo and show what the node's reader made of it.
/// [kind] is "screenshot" (a text or email), "letter" (a letter, bill or notice) or "auto" (shared in from another app).
class ImageCheckScreen extends StatefulWidget {
  final Api api; final Uint8List bytes; final String kind; final void Function(String text)? onAsk;
  const ImageCheckScreen({super.key, required this.api, required this.bytes, required this.kind, this.onAsk});
  @override
  State<ImageCheckScreen> createState() => _ImageCheckScreenState();
}

class _ImageCheckScreenState extends State<ImageCheckScreen> {
  Map<String, dynamic>? r; String? err; bool busy = true;
  Uint8List? sent;

  @override
  void initState() { super.initState(); _go(); }

  Future<void> _go() async {
    setState(() { busy = true; err = null; r = null; });
    try {
      if (!widget.api.linked) throw ApiError('Link this phone in Settings first. The photo is read by Guardian at home, never by anyone else.');
      // a screenshot is small enough to shrink on the spot; a camera photo goes to an isolate so the screen stays smooth
      sent ??= widget.bytes.length < 200 * 1024 ? shrinkImage(widget.bytes) : await compute(_shrinkEntry, widget.bytes);
      r = await widget.api.checkImage(sent!, widget.kind);
    } catch (e) {
      err = plainError(e);
    }
    if (mounted) setState(() => busy = false);
  }

  Future<void> _report(Map<String, dynamic> carrier) async {
    final to = (carrier['to'] ?? '7726').toString();
    final body = (carrier['body'] ?? '').toString();
    final uri = Uri(scheme: 'sms', path: to, queryParameters: {'body': body});
    try {
      if (!await launchUrl(uri, mode: LaunchMode.externalApplication)) throw 'no messaging app';
    } catch (_) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Could not open your messaging app. Forward the text to $to yourself.')));
    }
  }

  String get _title => switch (widget.kind) { 'letter' => 'A letter or bill', 'screenshot' => 'A text or email', _ => 'A shared picture' };

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final ex = (r?['extracted'] as Map?)?.cast<String, dynamic>() ?? const {};
    final level = (r?['level'] ?? 'clear').toString();
    final bad = level == 'danger' || level == 'warning';
    final careful = level == 'caution';
    final color = bad ? Risk.danger : careful ? Risk.caution : Risk.ok;
    final reasons = ((r?['reasons'] as List?) ?? const []).map((e) => e.toString()).toList();
    final gist = (ex['text'] ?? '').toString().replaceAll(RegExp(r'\s+'), ' ').trim();
    final sender = (ex['sender'] ?? '').toString().trim();
    final agency = (r?['agency'] ?? ex['agency'] ?? '').toString().trim();
    final real = (r?['what_real_agency_does'] ?? '').toString().trim();
    final carrier = (r?['report_to_carrier'] as Map?)?.cast<String, dynamic>();
    final advice = (r?['advice'] ?? '').toString().trim();
    return Scaffold(
      appBar: AppBar(title: Text(_title)),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        ClipRRect(borderRadius: BorderRadius.circular(18), child: ConstrainedBox(constraints: const BoxConstraints(maxHeight: 220),
            child: Image.memory(widget.bytes, fit: BoxFit.cover, errorBuilder: (_, __, ___) => const SizedBox(height: 80, child: Icon(Icons.broken_image_outlined, size: 40))))),
        const SizedBox(height: 16),
        if (busy) Panel(child: Row(children: [
          const SizedBox(width: 26, height: 26, child: CircularProgressIndicator(strokeWidth: 3)), const SizedBox(width: 16),
          Expanded(child: Text('Reading it… this takes a moment on the home PC.', style: t.bodyLarge)),
        ])),
        if (err != null) Panel(color: Risk.caution.withValues(alpha: .13), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(err!, style: t.bodyLarge),
          const SizedBox(height: 12),
          OutlinedButton.icon(onPressed: _go, icon: const Icon(Icons.refresh), label: const Text('Try again')),
        ])),
        if (r != null) Panel(color: color.withValues(alpha: .13), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Icon(bad ? Icons.dangerous_outlined : careful ? Icons.warning_amber_rounded : Icons.check_circle_outline, color: color, size: 30),
            const SizedBox(width: 12),
            Expanded(child: Text(bad ? 'Do not act on this' : careful ? 'Be careful with this' : 'Nothing suspicious found',
                style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800, color: color))),
          ]),
          if (reasons.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 10), child: Text(reasons.first, style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w600))),
          if (advice.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 8), child: Text(advice, style: t.bodyLarge)),
          if (real.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 8), child: Text('${agency.isNotEmpty ? 'The real $agency: ' : ''}$real', style: t.bodyMedium)),
          if (!bad && !careful) Padding(padding: const EdgeInsets.only(top: 8), child: Text(
              'That is not proof it is safe. If it asks for money, codes or a login, ask someone you trust first.', style: t.bodyMedium)),
          if (carrier != null) Padding(padding: const EdgeInsets.only(top: 14), child: SizedBox(width: double.infinity, child: FilledButton.icon(
              icon: const Icon(Icons.outgoing_mail), label: Text('Report to carrier (${carrier['to'] ?? '7726'})'), onPressed: () => _report(carrier)))),
          if (widget.onAsk != null && (bad || careful)) Padding(padding: const EdgeInsets.only(top: 10), child: SizedBox(width: double.infinity, child: OutlinedButton.icon(
              icon: const Icon(Icons.front_hand_outlined), label: const Text('Ask my circle about it'),
              onPressed: () => widget.onAsk!(gist.isEmpty ? 'a photo of a message' : gist)))),
        ])),
        if (r != null && (gist.isNotEmpty || sender.isNotEmpty)) Padding(padding: const EdgeInsets.only(top: 12), child: Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('What it says', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
          if (sender.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 6), child: Text('From: $sender', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
          if (gist.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 6), child: Text(gist.length > 320 ? '${gist.substring(0, 320)}…' : gist, style: t.bodyMedium?.copyWith(fontStyle: FontStyle.italic))),
          if (reasons.length > 1) ...[
            const SizedBox(height: 10),
            Text('Also noticed', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
            for (final x in reasons.skip(1).take(4)) Padding(padding: const EdgeInsets.only(top: 4), child: Text('• $x', style: t.bodyMedium)),
          ],
        ]))),
        const SizedBox(height: 16),
        OutlinedButton(onPressed: () => Navigator.of(context).pop(), child: const Text('Done')),
      ]));
  }
}
