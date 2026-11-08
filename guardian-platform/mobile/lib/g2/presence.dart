// Part 8 (CONTRACT-PART8.md, Module D): "is it really you?" before anything that changes the member's identity
// protection (an email alias, the vault, the opt-out details, circle roles, payees, a sensitive Ask Guardian action).
//
//   Presence      - the one step-up every sensitive action goes through: a hardware-backed key in the Android Keystore
//                   (PresenceKey.kt) signs the node's nonce after BiometricPrompt, and the node hands back a single-use,
//                   two-minute presence token bound to that action and this phone (header X-Guardian-Presence).
//   IdentityBridge - the "securitycenter/identity" channel: an .eml shared in, the verify-contact question on the claimed
//                   person's phone (IdentityAlerts.kt notification with Yes / No / Not me) and its background check.
// Tests swap Presence.instance for a fake; nothing here needs a device to compile or to be tested.
import 'dart:convert';
import 'package:crypto/crypto.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../api.dart';
import 'models.dart';
import 'ui.dart';
import 'unlock.dart';

/// Plain words for the actions a presence token can be asked for (the node's action ids).
/// (identity.py ACTIONS; "ai_action:<intent>" is an Ask Guardian card.)
const kPresenceActions = {
  'vault_edit': 'Change your identity vault',
  'optout_profile': 'Change your opt-out details',
  'payee_change': 'Add or remove a known payee',
  'circle_role': "Change someone's role in the family circle",
  'purchase_approve': 'Approve a purchase',
  'alias_create': 'Make a new email alias',
  'alias_delete': 'Turn off or delete an email alias',
  'ai_action': 'Let Guardian do this for you',
  'identity_key': 'Change your fingerprint key',
  'identity_settings': 'Change your Identity Shield settings',
  'web_stepup': 'Change how Security Center confirms admin changes',
  // Part 8B (covered.py, trail.py)
  'covered_consent': 'Change who may check your exposure',
  'covered_lookup': "Check a family member's exposure",
  'trail_choice': 'Choose where your alias email goes',
};

String presenceWords(String action) => kPresenceActions[action] ?? kPresenceActions[action.split(':').first] ?? 'Confirm it is you';

/// Why a step-up could not happen, in plain words (null = it was simply cancelled).
String? presenceProblem(String code) => switch (code) {
  'cancelled' => null,
  'none_enrolled' => 'Set up a fingerprint, face or screen lock on this phone first (Android Settings, Security). Guardian uses it to make sure it is really you.',
  'no_hardware' || 'unsupported' => 'This phone cannot check a fingerprint or screen lock for Guardian. Ask a family member to do this from their phone, or use the web app with the admin sign-in.',
  'unavailable' => 'The fingerprint reader is busy. Try again in a moment.',
  'update' => 'This phone needs a security update before it can confirm it is you.',
  'lockout' => 'Too many tries. Unlock the phone with your PIN, then try again.',
  'keystore' => 'This phone could not make its security key. Restart the phone and try again.',
  'not_linked' => 'Link this phone to your Guardian at home first.',
  'lost_key' => "This phone's old fingerprint key was removed. Open Identity Shield to set up a new one.",
  _ => 'Guardian could not confirm it is you just now. Try again.',
};

abstract class Presence {
  /// The step-up every sensitive action goes through. Tests swap it for a fake.
  static Presence instance = KeystorePresence();

  /// A single-use presence token for [action], after the fingerprint / face / screen lock. Null when the person cancelled
  /// or it could not be done (the reason has already been shown to them).
  Future<String?> token(BuildContext context, Api api, String action, {String? why});

  /// Is this phone's key set up (and known to the node)? Null when the phone cannot tell (no native side).
  Future<bool?> enrolled();

  /// Make (or remake) the key and register it with the node. Returns the problem code, or null when it worked.
  Future<String?> enrol(Api api);

  /// "Approve on your phone": sign a web approval challenge ({challenge_id, message, action}) after the fingerprint.
  /// True when the node says the web change may go ahead.
  Future<bool> approve(BuildContext context, Api api, Map<String, dynamic> challenge);
}

class KeystorePresence implements Presence {
  static const _ch = MethodChannel('securitycenter/presence');
  static const _sentKey = 'presence_key_sent';
  static const _deviceKey = 'presence_device';

  Future<Map<String, dynamic>?> _status() async {
    try { return mapOf(await _ch.invokeMethod('status')); } on MissingPluginException { return null; } on PlatformException { return null; }
  }

  static String _fp(String spki) => sha256.convert(utf8.encode(spki)).toString().substring(0, 24);

  @override
  Future<bool?> enrolled() async {
    final s = await _status();
    if (s == null) return null;
    if (s['enrolled'] != true) return false;
    final p = await SharedPreferences.getInstance();
    return p.getString(_sentKey) == _fp(str(s['public_key_spki_b64']));
  }

  @override
  Future<String?> enrol(Api api) async {
    if (!api.linked) return 'not_linked';
    Map<String, dynamic> r;
    try { r = mapOf(await _ch.invokeMethod('enroll')); } on MissingPluginException { return 'unsupported'; } on PlatformException { return 'keystore'; }
    if (r['ok'] != true) return str(r['error']).isEmpty ? 'keystore' : str(r['error']);
    final spki = str(r['public_key_spki_b64']);
    final chain = strs(r['attestation_chain']);
    try {
      final reply = await api.identityEnrolKey(spki, chain: chain);
      final p = await SharedPreferences.getInstance();
      await p.setString(_sentKey, _fp(spki));
      final dev = str(reply['device'] ?? reply['device_id']);
      if (dev.isNotEmpty) await p.setString(_deviceKey, dev);
      return null;
    } catch (e) {
      // the node still holds this phone's old key, which Android threw away: offer a new key after the wait
      if (e.toString().contains('already has a fingerprint key')) { _lost = (spki, chain); return 'lost_key'; }
      return 'server:${plainError(e)}';
    }
  }

  (String, List<String>)? _lost;

  /// The old key is gone and the node still has it. Ask, then request a new key that switches on after the node's wait
  /// (the household is told, and it can be cancelled), or the admin can remove the old key for an immediate switch.
  Future<void> offerRecovery(BuildContext context, Api api) async {
    final lost = _lost;
    if (lost == null || !context.mounted) return;
    final go = await showDialog<bool>(context: context, builder: (c) => AlertDialog(
      title: const Text('Set up a new fingerprint key?'),
      content: const Text("This phone's old key was removed, usually because a fingerprint was added. Guardian can switch to a "
          'new key after a 24-hour wait, and your family is told. For a faster switch, ask the Security Center admin to '
          'remove the old key.'),
      actions: [
        TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('Not now')),
        FilledButton(onPressed: () => Navigator.pop(c, true), child: const Text('Request a new key')),
      ]));
    if (go != true || !context.mounted) return;
    try {
      final r = await api.identityEnrolKey(lost.$1, chain: lost.$2, recover: true);
      final p = await SharedPreferences.getInstance();
      await p.setString(_sentKey, _fp(lost.$1));
      if (context.mounted) say(context, str(r['message']).isEmpty ? 'Requested. The new key switches on in 24 hours.' : str(r['message']));
    } catch (e) {
      if (context.mounted) say(context, plainError(e));
    }
  }

  Future<bool> _ensure(BuildContext context, Api api) async {
    final e = await enrolled();
    if (e == true) return true;
    final err = await enrol(api);
    if (err == null) return true;
    if (err == 'lost_key') { if (context.mounted) await offerRecovery(context, api); return false; }
    if (context.mounted) say(context, err.startsWith('server:') ? 'Guardian at home did not take this phone\'s key: ${err.substring(7)}' : (presenceProblem(err) ?? 'Cancelled.'));
    return false;
  }

  /// The exact string to sign: the node's `message` ("<nonce>|<action>|<device>"), built locally only for an older node.
  static Future<String> _message(Map<String, dynamic> ch, String action) async {
    if (str(ch['message']).isNotEmpty) return str(ch['message']);
    final p = await SharedPreferences.getInstance();
    final device = str(ch['device'] ?? ch['device_id'] ?? p.getString(_deviceKey));
    return '${str(ch['nonce'])}|${str(ch['action']).isEmpty ? action : str(ch['action'])}|$device';
  }

  Future<Map<String, dynamic>> _sign(String message, String subtitle) async {
    try {
      return mapOf(await _ch.invokeMethod('sign', {'payload': message, 'title': 'Is it really you?', 'subtitle': subtitle}));
    } on PlatformException { return {'ok': false, 'error': 'failed'}; } on MissingPluginException { return {'ok': false, 'error': 'unsupported'}; }
  }

  /// A phone with no fingerprint or screen lock cannot hold a key. The node accepts such a phone without a token (it has no
  /// key enrolled), so Guardian asks for the plain unlock / a confirm and goes ahead with an empty token ("").
  Future<String?> _noKeyFallback(BuildContext context, Api api, String why) async {
    try { if ((await api.identityKeys())['enrolled'] == true) return null; } catch (_) { return null; }
    if (!context.mounted) return null;
    return await Unlock.instance.confirm(context, why) ? '' : null;
  }

  @override
  Future<String?> token(BuildContext context, Api api, String action, {String? why}) async {
    if (!api.linked) { say(context, presenceProblem('not_linked')!); return null; }
    final words = why ?? presenceWords(action);
    final s = await _status();
    final can = s == null ? 'unsupported' : str(s['can']);
    if (can != 'ok') {
      if (const {'none_enrolled', 'no_hardware', 'unsupported'}.contains(can) && context.mounted) {
        final t = await _noKeyFallback(context, api, words);
        if (t != null) return t;
      }
      if (context.mounted) say(context, presenceProblem(can) ?? 'Cancelled.');
      return null;
    }
    if (!context.mounted || !await _ensure(context, api)) return null;
    for (var attempt = 0; attempt < 2; attempt++) {
      Map<String, dynamic> ch;
      try { ch = await api.identityChallenge(action); } catch (e) {
        // the node does not know this key (it was removed at home): register it again once
        final m = e.toString().toLowerCase();
        if (attempt == 0 && (m.contains('set up fingerprint') || m.contains('no fingerprint key'))) {
          final p = await SharedPreferences.getInstance(); await p.remove(_sentKey);
          if (!context.mounted || !await _ensure(context, api)) return null;
          continue;
        }
        if (context.mounted) say(context, plainError(e));
        return null;
      }
      final r = await _sign(await _message(ch, action), words);
      if (r['ok'] == true) {
        try {
          final v = await api.identityVerify(str(ch['challenge_id'] ?? ch['id']), str(r['signature_b64']));
          final t = str(v['presence_token'] ?? v['token']);
          if (t.isNotEmpty) return t;
          if (context.mounted) say(context, 'Guardian at home did not confirm it. Try again.');
        } catch (e) { if (context.mounted) say(context, plainError(e)); }
        return null;
      }
      final err = str(r['error']);
      if ((err == 'invalidated' || err == 'no_key') && attempt == 0) {
        // a new fingerprint was added to the phone: Android threw the old key away, so make a new one and ask again
        final p = await SharedPreferences.getInstance(); await p.remove(_sentKey);
        if (!context.mounted || !await _ensure(context, api)) return null;
        continue;
      }
      final problem = presenceProblem(err);
      if (problem != null && context.mounted) say(context, problem);
      return null;
    }
    return null;
  }

  @override
  Future<bool> approve(BuildContext context, Api api, Map<String, dynamic> challenge) async {
    final action = str(challenge['action']);
    final r = await _sign(await _message(challenge, action), str(challenge['label']).isNotEmpty ? str(challenge['label']) : presenceWords(action));
    if (r['ok'] != true) {
      final problem = presenceProblem(str(r['error']));
      if (problem != null && context.mounted) say(context, problem);
      return false;
    }
    try {
      final v = await api.identityVerify(str(challenge['challenge_id']), str(r['signature_b64']));
      if (context.mounted && str(v['message']).isNotEmpty) say(context, str(v['message']));
      return v['approved'] == true;
    } catch (e) { if (context.mounted) say(context, plainError(e)); return false; }
  }
}

/// The identity channel: shared emails, the verify-contact question on this phone, and its background check.
class IdentityBridge {
  static const _ch = MethodChannel('securitycenter/identity');

  /// Callbacks for an .eml shared in (a cache path), a verify-contact notification tapped ({id, from, channel}) and a contact
  /// card shared in (only its phone numbers). Returns what the app was launched with.
  static Future<({String? sharedEmail, Map<String, dynamic>? verify, List<String> contactNumbers})> bind({void Function(String path)? onSharedEmail,
      void Function(Map<String, dynamic> request)? onVerify, void Function(List<String> numbers)? onSharedContact}) async {
    _ch.setMethodCallHandler((call) async {
      if (call.method == 'sharedEmail' && call.arguments != null) onSharedEmail?.call(call.arguments.toString());
      if (call.method == 'verify' && call.arguments != null) { final m = _json(call.arguments); if (m != null) onVerify?.call(m); }
      if (call.method == 'sharedContact') { final n = strs(call.arguments); if (n.isNotEmpty) onSharedContact?.call(n); }
      return null;
    });
    try {
      final r = mapOf(await _ch.invokeMethod('launch'));
      return (sharedEmail: r['sharedEmail'] as String?, verify: _json(r['verify']), contactNumbers: strs(r['sharedContact']));
    } catch (_) { return (sharedEmail: null, verify: null, contactNumbers: const <String>[]); }
  }

  static Map<String, dynamic>? _json(dynamic v) {
    if (v is Map) return v.cast<String, dynamic>();
    if (v is String && v.trim().startsWith('{')) { try { return mapOf(jsonDecode(v)); } catch (_) {} }
    return null;
  }

  /// Post the Yes / No / Not me notification once per request.
  static Future<void> notifyVerify(String id, String from, String channel) async {
    try { await _ch.invokeMethod('notifyVerify', {'id': id, 'from': from, 'channel': channel}); } catch (_) {}
  }
  static Future<void> cancelVerify(String id) async { try { await _ch.invokeMethod('cancelVerify', {'id': id}); } catch (_) {} }
  /// Start the background check for questions waiting for this phone (WorkManager, every 15 minutes).
  static Future<void> startWatch() async { try { await _ch.invokeMethod('startWatch'); } catch (_) {} }
}
