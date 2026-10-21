// Part 7 (CONTRACT-PART7.md, phone): the "Check it yourself" tools under My exposure. Each one runs ON THIS PHONE:
//   • Is my password leaked?  Have I Been Pwned's Pwned Passwords range API (k-anonymity): the password is hashed with
//     SHA-1 here, only the first 5 hex characters are sent (with Add-Padding), and the match is made here. The password
//     never leaves the phone, never goes to Guardian, is never stored or logged, and the field is cleared after the check.
//   • Call forwarding: the read-only carrier query *#21# (PhoneChecks.kt, CALL_PHONE asked for only on tap). "Turn all
//     forwarding off" only opens the dialer with ##002# typed in; the person presses call. Nothing destructive is offered.
//   • A photo before posting: its metadata (device, times, author, GPS) is read here, and a clean copy without it is saved
//     to Pictures/Guardian. Nothing is uploaded.
//   • Lock-down guides: the node's catalog playbooks (Google account review, Apple ID, password lockdown order, freezes)
//     as checklists. The ticks are this phone's own notes (kept on the phone).
import 'dart:convert';
import 'dart:io' show Platform;
import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;
import 'package:image/image.dart' as img;
import 'package:image_picker/image_picker.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../api.dart';
import 'exposure.dart';
import 'levels.dart';
import 'models.dart';
import 'ui.dart';

// ------------------------------------------------------------------ Pwned Passwords (k-anonymity)
class PwnedPasswords {
  static const endpoint = 'https://api.pwnedpasswords.com/range/';
  /// Tests hand in a fake client.
  static http.Client Function() client = http.Client.new;

  static String sha1Hex(String password) => sha1.convert(utf8.encode(password)).toString().toUpperCase();

  /// The count for [suffix] in a range reply ("SUFFIX:COUNT" lines). Padding rows have count 0, which means "not seen".
  static int countIn(String body, String suffix) {
    final want = suffix.toUpperCase();
    for (final line in const LineSplitter().convert(body)) {
      final i = line.indexOf(':');
      if (i > 0 && line.substring(0, i).trim().toUpperCase() == want) return int.tryParse(line.substring(i + 1).trim()) ?? 0;
    }
    return 0;
  }

  /// How many times this password appears in known leaks. Only the first 5 characters of its SHA-1 leave the phone.
  static Future<int> timesSeen(String password) async {
    final h = sha1Hex(password);
    final c = client();
    try {
      final r = await c.get(Uri.parse('$endpoint${h.substring(0, 5)}'),
          headers: const {'Add-Padding': 'true', 'User-Agent': 'GuardianExposureCheck/1.0 (personal self-check)'}).timeout(const Duration(seconds: 12));
      if (r.statusCode != 200) throw ApiError("Have I Been Pwned didn't answer just now (${r.statusCode}). Try again in a minute.");
      return countIn(r.body, h.substring(5));
    } on ApiError {
      rethrow;
    } catch (_) {
      throw ApiError("Couldn't reach Have I Been Pwned. Check this phone's internet and try again.");
    } finally { c.close(); }
  }
}

class PasswordCheckScreen extends StatefulWidget {
  const PasswordCheckScreen({super.key});
  @override
  State<PasswordCheckScreen> createState() => _PasswordCheckScreenState();
}

class _PasswordCheckScreenState extends State<PasswordCheckScreen> {
  final field = TextEditingController();
  bool busy = false, hide = true; int? seen; String? err;

  @override
  void dispose() { field.clear(); field.dispose(); super.dispose(); }

  Future<void> _check() async {
    final pw = field.text;
    if (pw.isEmpty) { setState(() => err = 'Type the password first.'); return; }
    setState(() { busy = true; err = null; seen = null; });
    field.clear();                                         // cleared straight away; only this call holds it
    try {
      final n = await PwnedPasswords.timesSeen(pw);
      if (mounted) setState(() => seen = n);
    } catch (e) { if (mounted) setState(() => err = e.toString()); }
    if (mounted) setState(() => busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final n = seen;
    return Scaffold(appBar: AppBar(title: const Text('Is my password leaked?')), body: PageBody(maxWidth: 640, children: [
      Text('Type a password you use. Guardian checks it against the billions of passwords already leaked online.', style: t.bodyLarge),
      const SizedBox(height: Gap.l),
      TextField(key: const ValueKey('pw-field'), controller: field, obscureText: hide, autocorrect: false, enableSuggestions: false, enableIMEPersonalizedLearning: false,
          keyboardType: TextInputType.visiblePassword, autofillHints: const <String>[], onSubmitted: (_) => busy ? null : _check(),
          decoration: InputDecoration(labelText: 'Password', suffixIcon: IconButton(tooltip: hide ? 'Show' : 'Hide',
              icon: Icon(hide ? Icons.visibility_outlined : Icons.visibility_off_outlined), onPressed: () => setState(() => hide = !hide)))),
      const SizedBox(height: Gap.m),
      FilledButton.icon(key: const ValueKey('pw-check'), onPressed: busy ? null : _check, icon: busy
          ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2)) : const Icon(Icons.search), label: const Text('Check')),
      if (err != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(err!, style: t.bodyMedium?.copyWith(color: cs.error))),
      if (n != null) Padding(padding: const EdgeInsets.only(top: Gap.l), child: G2Card(key: const ValueKey('pw-result'),
          color: (n > 0 ? Level.block : Level.auto).wash(context), border: (n > 0 ? Level.block : Level.auto).accent,
          child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Icon(n > 0 ? Icons.gpp_bad_outlined : Icons.verified_user_outlined, color: (n > 0 ? Level.block : Level.auto).ink(context), size: 30),
        const SizedBox(width: Gap.m),
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(n > 0 ? 'Seen ${_count(n)} in leaks. Retire it everywhere.' : 'Not seen in any known leak',
              style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
          const SizedBox(height: 4),
          Text(n > 0 ? 'Criminals try leaked passwords on every site. Change it on every account that uses it, starting with your email and your bank, and never use it again.'
              : 'Good. Keep it for one site only, and turn on 2-step sign-in where you can.', style: t.bodyMedium),
        ])),
      ]))),
      const SizedBox(height: Gap.xl),
      Text('Your password never leaves this phone and never goes to Guardian. The phone turns it into a scrambled fingerprint and sends only its first '
          '5 characters to Have I Been Pwned, which sends back hundreds of possible matches for the phone to compare. The field is cleared after each check.',
          style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
    ]));
  }

  static String _count(int n) => n == 1 ? 'once' : '${n.toString().replaceAllMapped(RegExp(r'\B(?=(\d{3})+(?!\d))'), (_) => ',')} times';
}

// ------------------------------------------------------------------ phone checks (Android side: PhoneChecks.kt)
class PhoneChecks {
  static const channel = MethodChannel('securitycenter/phonechecks');
  /// Asks Android for CALL_PHONE (only from the button). False when refused or there is no native side.
  static Future<bool> requestCallPermission() async { try { return await channel.invokeMethod<bool>('requestCallPermission') ?? false; } catch (_) { return false; } }
  /// {ok: true, reply} or {ok: false, error: permission|unsupported|failed|timeout|missing}.
  static Future<Map> forwarding() async {
    try { return (await channel.invokeMethod<Map>('forwarding')) ?? const {'ok': false, 'error': 'unsupported'}; }
    on MissingPluginException { return const {'ok': false, 'error': 'missing'}; }
    catch (_) { return const {'ok': false, 'error': 'unsupported'}; }
  }
  /// Opens the dialer with an allowed code typed in (*#21#, ##002#, *73). The person presses call.
  static Future<bool> dial(String code) async { try { return await channel.invokeMethod<bool>('dial', {'code': code}) ?? false; } catch (_) { return false; } }
  static Future<bool> saveImage(Uint8List bytes, String name) async {
    try { return await channel.invokeMethod<bool>('saveImage', {'bytes': bytes, 'name': name}) ?? false; } catch (_) { return false; }
  }
}

enum Forwarding { off, on, unknown }

/// Reads the carrier's answer to *#21#.
({Forwarding state, List<String> numbers}) parseForwarding(String reply) {
  final r = reply.toLowerCase();
  final numbers = RegExp(r'\+?\d[\d\s\-().]{5,}\d').allMatches(reply).map((m) => m.group(0)!.trim()).where((n) => n.replaceAll(RegExp(r'\D'), '').length >= 7).toSet().toList();
  if (numbers.isNotEmpty) return (state: Forwarding.on, numbers: numbers);
  if (RegExp(r'not\s+forwarded|not\s+active|disabled|deactivated|inactive|not\s+registered|no\s+call\s+forwarding|forwarding\s+(is\s+)?off|not\s+set|erased|nicht').hasMatch(r)) {
    return (state: Forwarding.off, numbers: const []);
  }
  return (state: Forwarding.unknown, numbers: const []);
}

class ForwardingCheckScreen extends StatefulWidget {
  /// Tests say whether this is an Android phone.
  final bool? android;
  const ForwardingCheckScreen({super.key, this.android});
  @override
  State<ForwardingCheckScreen> createState() => _ForwardingCheckScreenState();
}

class _ForwardingCheckScreenState extends State<ForwardingCheckScreen> {
  bool busy = false; String? reply, problem; ({Forwarding state, List<String> numbers})? result;
  bool get android => widget.android ?? (!kIsWeb && Platform.isAndroid);

  Future<void> _check() async {
    setState(() { busy = true; problem = null; result = null; reply = null; });
    if (!await PhoneChecks.requestCallPermission()) {
      if (mounted) setState(() { busy = false; problem = 'permission'; });
      return;
    }
    final r = await PhoneChecks.forwarding();
    if (!mounted) return;
    setState(() {
      busy = false;
      if (r['ok'] == true) { reply = str(r['reply']); result = parseForwarding(reply!); }
      else { problem = str(r['error']).isEmpty ? 'unsupported' : str(r['error']); }
    });
  }

  Future<void> _dial(String code) async {
    final ok = await PhoneChecks.dial(code);
    if (!ok && mounted) say(context, 'The dialer did not open. Type $code in the phone app and press call.');
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final r = result;
    final children = <Widget>[
      Text('A scammer who gets into your phone account can forward your calls to themselves, then receive your bank\'s "is this you?" calls and codes.',
          style: t.bodyLarge),
      const SizedBox(height: Gap.l),
    ];
    if (!android) {
      children.add(G2Card(child: Text('On this phone, open the phone app, type *#21# and press call. The answer says whether calls are forwarded. '
          'To turn all forwarding off, type ##002# and press call (on Verizon: *73).', style: t.bodyLarge)));
    } else {
      children.add(FilledButton.icon(key: const ValueKey('fwd-check'), onPressed: busy ? null : _check,
          icon: busy ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2)) : const Icon(Icons.phone_forwarded_outlined),
          label: const Text('Check call forwarding')));
      children.add(Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text('This asks your carrier with the code *#21#. It only reads; it changes nothing. '
          'Android asks once whether Security Center may use the phone for this.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))));
      if (r != null) {
        final (Level lv, IconData icon, String title, String body) = switch (r.state) {
          Forwarding.off => (Level.auto, Icons.verified_user_outlined, 'Your calls are not being forwarded', 'Nothing to do. Check again if your phone ever goes quiet for no reason.'),
          Forwarding.on => (Level.block, Icons.phone_forwarded, 'Your calls are being forwarded', 'To ${r.numbers.join(', ')}. If you did not set this up, turn it off now and call your carrier.'),
          Forwarding.unknown => (Level.confirm, Icons.help_outline, "Your carrier's answer wasn't clear", 'Read it below. If it shows a phone number you do not know, turn forwarding off.'),
        };
        children.add(Padding(padding: const EdgeInsets.only(top: Gap.l), child: G2Card(key: const ValueKey('fwd-result'), color: lv.wash(context), border: lv.accent,
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [Icon(icon, color: lv.ink(context), size: 28), const SizedBox(width: Gap.m),
            Expanded(child: Text(title, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)))]),
          const SizedBox(height: Gap.s),
          Text(body, style: t.bodyMedium),
          if ((reply ?? '').isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text('Your carrier said: "$reply"', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
        ]))));
      }
      if (problem != null) {
        children.add(Padding(padding: const EdgeInsets.only(top: Gap.l), child: G2Card(key: const ValueKey('fwd-fallback'), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(problem == 'permission' ? 'Android did not allow the check.' : 'This phone or carrier does not answer the check inside apps.',
              style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
          const SizedBox(height: 4),
          Text('The phone app can still ask: it opens with *#21# typed in, and you press call to see the answer.', style: t.bodyMedium),
          const SizedBox(height: Gap.s),
          OutlinedButton.icon(key: const ValueKey('fwd-dial-check'), onPressed: () => _dial('*#21#'), icon: const Icon(Icons.dialpad), label: const Text('Open the phone app with *#21#')),
        ]))));
      }
      if (r == null || r.state != Forwarding.off) {
        children.add(const G2Section('Turn all forwarding off'));
        children.add(G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('The phone app opens with ##002# typed in. Press call to switch off every kind of call forwarding.', style: t.bodyMedium),
          const SizedBox(height: Gap.s),
          FilledButton.tonalIcon(key: const ValueKey('fwd-off'), onPressed: () => _dial('##002#'), icon: const Icon(Icons.phone_disabled_outlined), label: const Text('Turn all forwarding off')),
          const SizedBox(height: Gap.s),
          Text('On Verizon the code is *73 instead.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          Align(alignment: Alignment.centerLeft, child: TextButton(key: const ValueKey('fwd-verizon'), onPressed: () => _dial('*73'), child: const Text('Verizon: open the phone app with *73'))),
        ])));
      }
    }
    return Scaffold(appBar: AppBar(title: const Text('Call forwarding')), body: PageBody(maxWidth: 640, children: children));
  }
}

// ------------------------------------------------------------------ photo metadata
class PhotoMeta {
  final bool readable; final String make, model, software, artist, copyright, owner, serial, taken, modified; final double? lat, lon;
  const PhotoMeta({this.readable = true, this.make = '', this.model = '', this.software = '', this.artist = '', this.copyright = '', this.owner = '',
      this.serial = '', this.taken = '', this.modified = '', this.lat, this.lon});
  bool get hasGps => lat != null && lon != null;
  String get device => [make, model].where((s) => s.isNotEmpty).join(' ');
  bool get isEmpty => device.isEmpty && software.isEmpty && artist.isEmpty && copyright.isEmpty && owner.isEmpty && serial.isEmpty && taken.isEmpty && modified.isEmpty && !hasGps;
}

String _txt(img.IfdValue? v) => (v?.toString() ?? '').replaceAll('\u0000', '').trim();

double? _coord(img.IfdValue? v, String ref) {
  if (v == null || v.length == 0) return null;
  var x = v.toDouble(0);
  if (v.length >= 3) x = v.toDouble(0) + v.toDouble(1) / 60 + v.toDouble(2) / 3600;
  if (x.isNaN || x.isInfinite) return null;
  final r = ref.toUpperCase();
  return r.startsWith('S') || r.startsWith('W') ? -x : x;
}

/// Reads what a JPEG photo says about itself. Not a JPEG (HEIC, PNG…) gives readable: false.
PhotoMeta readPhotoMeta(Uint8List bytes) {
  if (bytes.length < 4 || bytes[0] != 0xFF || bytes[1] != 0xD8) return const PhotoMeta(readable: false);
  final e = img.decodeJpgExif(bytes);
  if (e == null || e.isEmpty) return const PhotoMeta();
  final i0 = e.directories['ifd0'];
  final ex = i0?.sub.directories['exif'];
  final gps = i0?.sub.directories['gps'];
  final lat = _coord(gps?[0x0002], _txt(gps?[0x0001])), lon = _coord(gps?[0x0004], _txt(gps?[0x0003]));
  return PhotoMeta(make: _txt(i0?[0x010F]), model: _txt(i0?[0x0110]), software: _txt(i0?[0x0131]), artist: _txt(i0?[0x013B]), copyright: _txt(i0?[0x8298]),
      owner: _txt(ex?[0xA430]), serial: _txt(ex?[0xA431]), taken: _txt(ex?[0x9003]).isNotEmpty ? _txt(ex?[0x9003]) : _txt(ex?[0x9004]), modified: _txt(i0?[0x0132]),
      lat: lat == 0 && lon == 0 ? null : lat, lon: lat == 0 && lon == 0 ? null : lon);
}

/// A copy with every bit of metadata removed: decoded, turned upright, re-encoded as JPEG without EXIF or text chunks.
Uint8List? cleanPhotoCopy(Uint8List bytes) {
  final decoded = img.decodeImage(bytes);
  if (decoded == null) return null;
  final upright = img.bakeOrientation(decoded);
  upright.exif = img.ExifData();
  upright.textData = null;
  return img.encodeJpg(upright, quality: 92);
}

/// "2024:05:01 14:03:22" → "May 1, 2024 at 14:03".
String exifDateWords(String s) {
  final m = RegExp(r'^(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2})').firstMatch(s);
  if (m == null) return s;
  const months = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
  final mo = int.parse(m.group(2)!);
  if (mo < 1 || mo > 12) return s;
  return '${months[mo - 1]} ${int.parse(m.group(3)!)}, ${m.group(1)} at ${m.group(4)}:${m.group(5)}';
}

class PhotoMetaScreen extends StatefulWidget {
  /// Tests hand in the photo instead of the picker.
  final Uint8List? initial; final String name;
  final Future<bool> Function(Uint8List bytes, String name)? save;
  final LinkOpener? opener;
  const PhotoMetaScreen({super.key, this.initial, this.name = 'photo.jpg', this.save, this.opener});
  @override
  State<PhotoMetaScreen> createState() => _PhotoMetaScreenState();
}

class _PhotoMetaScreenState extends State<PhotoMetaScreen> {
  Uint8List? bytes; String name = 'photo.jpg'; PhotoMeta? meta; bool busy = false; String? saved;

  @override
  void initState() {
    super.initState();
    if (widget.initial != null) { bytes = widget.initial; name = widget.name; meta = readPhotoMeta(widget.initial!); }
  }

  Future<void> _pick() async {
    try {
      // the original file, untouched: no resizing, so its metadata is still there to read
      final x = await ImagePicker().pickImage(source: ImageSource.gallery, requestFullMetadata: true);
      if (x == null) return;
      final b = await x.readAsBytes();
      if (mounted) setState(() { bytes = b; name = x.name; meta = readPhotoMeta(b); saved = null; });
    } catch (e) { if (mounted) say(context, 'The photo could not be opened: $e'); }
  }

  Future<void> _clean() async {
    final b = bytes;
    if (b == null || busy) return;
    setState(() => busy = true);
    try {
      final out = await compute(cleanPhotoCopy, b);
      if (out == null) { if (mounted) say(context, 'This photo could not be copied. Guardian can clean JPEG and PNG photos.'); }
      else {
        final base = name.replaceAll(RegExp(r'\.[A-Za-z0-9]+$'), '');
        final file = '${base.isEmpty ? 'photo' : base}_clean.jpg';
        final ok = await (widget.save ?? PhoneChecks.saveImage)(out, file);
        if (mounted) {
          setState(() => saved = ok ? file : null);
          say(context, ok ? 'Saved to Pictures/Guardian as $file. Post that one.' : 'The clean copy could not be saved.');
        }
      }
    } catch (e) { if (mounted) say(context, 'The clean copy could not be made: $e'); }
    if (mounted) setState(() => busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final m = meta;
    final rows = <(IconData, String, String)>[
      if (m != null && m.hasGps) (Icons.location_on_outlined, 'Where it was taken', '${m.lat!.toStringAsFixed(5)}, ${m.lon!.toStringAsFixed(5)}'),
      if (m != null && m.taken.isNotEmpty) (Icons.schedule, 'When it was taken', exifDateWords(m.taken)),
      if (m != null && m.modified.isNotEmpty && m.modified != m.taken) (Icons.edit_calendar_outlined, 'Last changed', exifDateWords(m.modified)),
      if (m != null && m.device.isNotEmpty) (Icons.photo_camera_outlined, 'Taken with', m.device),
      if (m != null && m.software.isNotEmpty) (Icons.memory, 'Software', m.software),
      if (m != null && (m.artist.isNotEmpty || m.owner.isNotEmpty)) (Icons.person_outline, 'Author', [m.artist, m.owner].where((s) => s.isNotEmpty).toSet().join(', ')),
      if (m != null && m.copyright.isNotEmpty) (Icons.copyright, 'Copyright', m.copyright),
      if (m != null && m.serial.isNotEmpty) (Icons.qr_code_2, 'Camera serial number', m.serial),
    ];
    return Scaffold(appBar: AppBar(title: const Text('A photo before posting')), body: PageBody(maxWidth: 640, children: [
      Text('Photos can carry where and when they were taken, and on what phone. See what this one says, and save a clean copy to post instead.',
          style: t.bodyLarge),
      const SizedBox(height: Gap.l),
      FilledButton.icon(key: const ValueKey('meta-pick'), onPressed: _pick, icon: const Icon(Icons.photo_library_outlined),
          label: Text(bytes == null ? 'Choose a photo' : 'Choose another photo')),
      if (bytes != null) Padding(padding: const EdgeInsets.only(top: Gap.l), child: ClipRRect(borderRadius: BorderRadius.circular(16),
          child: Image.memory(bytes!, height: 180, fit: BoxFit.cover, width: double.infinity, errorBuilder: (_, __, ___) => const SizedBox.shrink()))),
      if (m != null) Padding(padding: const EdgeInsets.only(top: Gap.l), child: G2Card(key: const ValueKey('meta-result'),
          color: (m.hasGps ? Level.block : rows.isEmpty ? Level.auto : Level.confirm).wash(context),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(!m.readable ? 'Guardian can read the details of JPEG photos only' : m.hasGps ? 'This photo shows where it was taken'
            : rows.isEmpty ? 'No hidden details found' : 'This photo carries some details',
            style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
        for (final r in rows) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(r.$1, size: 22, color: cs.onSurfaceVariant), const SizedBox(width: Gap.s),
          Expanded(child: Text.rich(TextSpan(children: [TextSpan(text: '${r.$2}: ', style: const TextStyle(fontWeight: FontWeight.w700)), TextSpan(text: r.$3)]), style: t.bodyMedium)),
        ])),
        if (m.hasGps) Align(alignment: Alignment.centerLeft, child: TextButton.icon(key: const ValueKey('meta-map'), icon: const Icon(Icons.map_outlined),
            onPressed: () => (widget.opener ?? openOutside)(Uri.parse('https://www.openstreetmap.org/?mlat=${m.lat}&mlon=${m.lon}#map=16/${m.lat}/${m.lon}')),
            label: const Text('See it on a map'))),
        if (m.readable) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text('Android may hide a photo\'s location from apps, so "no location" here is not a promise. The clean copy never has one.',
            style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
      ]))),
      if (bytes != null) Padding(padding: const EdgeInsets.only(top: Gap.l), child: FilledButton.tonalIcon(key: const ValueKey('meta-clean'), onPressed: busy ? null : _clean,
          icon: busy ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2)) : const Icon(Icons.cleaning_services_outlined),
          label: const Text('Save a clean copy'))),
      if (saved != null) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text('Saved in Pictures/Guardian as $saved, with no location, times or device.', key: const ValueKey('meta-saved'), style: t.bodyMedium)),
      const SizedBox(height: Gap.xl),
      Text('Everything happens on this phone. The photo is not uploaded anywhere.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
    ]));
  }
}

// ------------------------------------------------------------------ lock-down guides (the node's catalog playbooks)
const kGuideKinds = {
  'account': ('Accounts and passwords', Icons.manage_accounts_outlined, 0),
  'google': ('Google account review', Icons.g_mobiledata, 1),
  'phone': ('Phone number', Icons.phonelink_lock_outlined, 2),
  'credit': ('Credit freezes', Icons.credit_score_outlined, 3),
  'gov': ('Government', Icons.account_balance_outlined, 4),
  'search': ('Search engines', Icons.travel_explore_outlined, 5),
};

class GuideStep { final String text; final Uri? link; const GuideStep(this.text, this.link); }

class Guide {
  final String id, name, kind, source; final Uri? url, optout; final List<GuideStep> steps; final List<ExposureLink> links;
  const Guide({required this.id, required this.name, required this.kind, required this.source, this.url, this.optout, this.steps = const [], this.links = const []});
  static final _urlIn = RegExp(r'https?://[^\s)>\]"]+');
  static Guide? fromMap(Map<String, dynamic> m) {
    final kind = str(m['kind']).toLowerCase();
    if (!kGuideKinds.containsKey(kind) || m['hidden'] == true) return null;
    final steps = <GuideStep>[];
    for (final s in (m['steps'] is List ? m['steps'] as List : const [])) {
      final text = s is Map ? str(s['text'] ?? s['step'] ?? s['title']) : str(s);
      if (text.isEmpty) continue;
      steps.add(GuideStep(text, webLink(s is Map ? (s['url'] ?? s['link']) : null) ?? webLink(_urlIn.firstMatch(text)?.group(0)?.replaceAll(RegExp(r'[.,;]+$'), ''))));
    }
    return Guide(id: str(m['id']), name: str(m['name']).isEmpty ? str(m['id']) : str(m['name']), kind: kind, source: str(m['source']),
        url: webLink(m['url']), optout: webLink(m['optout_url']), steps: steps,
        links: [for (final l in maps(m['links'])) if (webLink(l['url']) != null) ExposureLink(str(l['label']).isEmpty ? 'Open the page' : str(l['label']), webLink(l['url'])!)]);
  }
}

class GuideTicks {
  static String _k(String id) => 'exposure.guide.$id';
  static Future<Set<int>> of(String id) async {
    try { final p = await SharedPreferences.getInstance(); return (p.getStringList(_k(id)) ?? const []).map(int.tryParse).whereType<int>().toSet(); } catch (_) { return {}; }
  }
  static Future<void> set(String id, Set<int> done) async {
    try { final p = await SharedPreferences.getInstance(); await p.setStringList(_k(id), [for (final i in done) '$i']); } catch (_) {}
  }
}

class GuidesScreen extends StatefulWidget {
  final Api api; final LinkOpener? opener;
  const GuidesScreen({super.key, required this.api, this.opener});
  @override
  State<GuidesScreen> createState() => _GuidesScreenState();
}

class _GuidesScreenState extends State<GuidesScreen> {
  List<Guide>? guides; Map<String, Set<int>> ticks = {}; String? err;

  @override
  void initState() { super.initState(); _load(); }

  Future<void> _load() async {
    try {
      final r = await widget.api.exposureCatalog();
      final list = listIn(r, const ['entries', 'catalog', 'items', 'tools']).map(Guide.fromMap).whereType<Guide>().where((g) => g.steps.isNotEmpty || g.url != null).toList()
        ..sort((a, b) => kGuideKinds[a.kind]!.$3 - kGuideKinds[b.kind]!.$3);
      final tk = <String, Set<int>>{for (final g in list) g.id: await GuideTicks.of(g.id)};
      if (mounted) setState(() { guides = list; ticks = tk; err = null; });
    } catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final list = guides;
    final children = <Widget>[
      Text('Step-by-step checks for the accounts that matter most. Tick each step as you go; the ticks stay on this phone.', style: t.bodyLarge?.copyWith(color: cs.onSurfaceVariant)),
    ];
    if (list == null && err == null) {
      children.addAll([const SizedBox(height: Gap.l), Skeleton.card(lines: 3)]);
    } else if (list == null) {
      children.addAll([const SizedBox(height: Gap.l), G2Card(child: EmptyState(icon: Icons.cloud_off_outlined, title: "Couldn't load the guides", body: err, action: 'Try again', onAction: _load))]);
    } else if (list.isEmpty) {
      children.addAll([const SizedBox(height: Gap.l), const G2Card(child: EmptyState(icon: Icons.checklist_rtl, title: 'No guides yet', body: 'Guardian at home has not sent any guides.'))]);
    } else {
      String? last;
      for (final g in list) {
        if (g.kind != last) { children.add(G2Section(kGuideKinds[g.kind]!.$1)); last = g.kind; }
        final done = (ticks[g.id] ?? const {}).where((i) => i < g.steps.length).length;
        children.add(Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(key: ValueKey('guide-${g.id}'), onTap: () async {
          await push(context, GuideScreen(guide: g, opener: widget.opener));
          final n = await GuideTicks.of(g.id);
          if (mounted) setState(() => ticks[g.id] = n);
        }, child: Row(children: [
          IconTile(kGuideKinds[g.kind]!.$2, color: cs.primary, size: 40), const SizedBox(width: Gap.m),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(g.name, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
            if (g.steps.isNotEmpty) ...[
              Padding(padding: const EdgeInsets.symmetric(vertical: 6), child: Bar(value: done / g.steps.length, color: Level.auto.accent, height: 8)),
              Text(done == g.steps.length ? 'All done' : '$done of ${g.steps.length} steps done', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
            ],
          ])),
          const Icon(Icons.chevron_right),
        ]))));
      }
    }
    return Scaffold(appBar: AppBar(title: const Text('Lock-down guides')), body: PageBody(onRefresh: _load, maxWidth: 760, children: children));
  }
}

class GuideScreen extends StatefulWidget {
  final Guide guide; final LinkOpener? opener;
  const GuideScreen({super.key, required this.guide, this.opener});
  @override
  State<GuideScreen> createState() => _GuideScreenState();
}

class _GuideScreenState extends State<GuideScreen> {
  Set<int> done = {};
  @override
  void initState() { super.initState(); GuideTicks.of(widget.guide.id).then((v) { if (mounted) setState(() => done = v); }); }

  Future<void> _go(Uri u) async { if (!await (widget.opener ?? openOutside)(u) && mounted) say(context, 'No browser could open the page.'); }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final g = widget.guide;
    return Scaffold(appBar: AppBar(title: Text(g.name)), body: PageBody(maxWidth: 680, children: [
      if (g.url != null) FilledButton.tonalIcon(key: const ValueKey('guide-open'), onPressed: () => _go(g.url!), icon: const Icon(Icons.open_in_new), label: Text('Open ${g.name}')),
      if (g.optout != null) Padding(padding: const EdgeInsets.only(top: Gap.s),
          child: OutlinedButton.icon(onPressed: () => _go(g.optout!), icon: const Icon(Icons.open_in_new), label: const Text('Open the page to change it'))),
      for (final l in g.links) Padding(padding: const EdgeInsets.only(top: Gap.s),
          child: OutlinedButton.icon(onPressed: () => _go(l.uri), icon: const Icon(Icons.open_in_new), label: Text(l.label, maxLines: 2, overflow: TextOverflow.ellipsis))),
      const SizedBox(height: Gap.l),
      G2Card(padding: const EdgeInsets.symmetric(vertical: Gap.s), child: Column(children: [
        for (var i = 0; i < g.steps.length; i++) CheckboxListTile(key: ValueKey('guide-step-$i'), controlAffinity: ListTileControlAffinity.leading, value: done.contains(i),
          onChanged: (v) { setState(() => v == true ? done.add(i) : done.remove(i)); GuideTicks.set(g.id, done); },
          title: Text(g.steps[i].text, style: t.bodyLarge?.copyWith(decoration: done.contains(i) ? TextDecoration.lineThrough : null)),
          secondary: g.steps[i].link == null ? null : IconButton(key: ValueKey('guide-link-$i'), tooltip: 'Open the page for this step', icon: const Icon(Icons.open_in_new), onPressed: () => _go(g.steps[i].link!))),
      ])),
      if (g.source.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text('From: ${g.source}', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
    ]));
  }
}
