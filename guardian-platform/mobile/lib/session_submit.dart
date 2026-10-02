// Sealed call sessions — the phone half of guardian_addons/sealed.py + ingest.py.
//
// Format (must stay byte-identical to the Python side):
//   blob = "GS1" || eph_pub(32) || nonce(12) || ChaCha20-Poly1305(key, nonce, plaintext, aad=header)
//   key  = HKDF-SHA256(X25519(eph_priv, rcpt_pub), salt=none, info="guardian-sealed-v1"||eph_pub||rcpt_pub)
//
// What goes in the envelope: the REDACTED transcript lines and the cue keys seen. Never audio, never
// the raw transcript. What goes beside it, in the clear: the closed-vocabulary tags, the score, and any
// attacker-side indicators (callback number, wallet) the redactor pulled out.
import 'dart:convert';
import 'dart:typed_data';

import 'package:cryptography/cryptography.dart';

import 'api.dart';
import 'cues.dart';
import 'redact.dart';

const _magic = [0x47, 0x53, 0x31]; // "GS1"
final _info = utf8.encode('guardian-sealed-v1');

Uint8List _b64d(String s) {
  var t = s.trim().replaceAll('-', '+').replaceAll('_', '/');
  while (t.length % 4 != 0) { t += '='; }
  return Uint8List.fromList(base64.decode(t));
}

Future<Uint8List> seal(String recipientPublicB64, List<int> plaintext) async {
  final rcptRaw = _b64d(recipientPublicB64);
  if (rcptRaw.length != 32) throw ArgumentError('bad recipient key');
  final x = X25519();
  final eph = await x.newKeyPair();
  final ephPub = (await eph.extractPublicKey()).bytes;
  final shared = await x.sharedSecretKey(keyPair: eph, remotePublicKey: SimplePublicKey(rcptRaw, type: KeyPairType.x25519));
  final key = await Hkdf(hmac: Hmac.sha256(), outputLength: 32)
      .deriveKey(secretKey: shared, nonce: const [], info: [..._info, ...ephPub, ...rcptRaw]);
  final nonce = Chacha20.poly1305Aead().newNonce();
  final header = [..._magic, ...ephPub, ...nonce];
  final box = await Chacha20.poly1305Aead().encrypt(plaintext, secretKey: key, nonce: nonce, aad: header);
  return Uint8List.fromList([...header, ...box.cipherText, ...box.mac.bytes]);
}

/// Map the phone's cue keys onto the server's closed tag vocabulary (attackshape.TAGS).
const Map<String, String> cueToTag = {
  'gov_impersonation': 'impersonated_government',
  'bank_impersonation': 'impersonated_bank',
  'tech_support': 'impersonated_tech_support',
  'remote_access': 'remote_tool_requested',
  'urgency': 'urgency',
  'threats': 'threats',
  'secrecy': 'secrecy',
  'family_emergency': 'family_emergency',
  'prize_lure': 'prize_lure',
  'callback_number': 'callback_number',
  'automated_caller': 'automated_caller',
};

/// Extra transcript-only tags the cue engine does not carry (mirrors attackshape._TXT, trimmed).
final List<(String, RegExp)> extraTags = [
  ('asked_routing_number', RegExp(r'\b(routing|aba|transit)\s?(number|no)?\b|\[ROUTING\]', caseSensitive: false)),
  ('asked_account_number', RegExp(r'\baccount\s?(number|no|#|details)\b|\[ACCOUNT\]', caseSensitive: false)),
  ('asked_card_number', RegExp(r'\b(card|debit|credit)\s?(number|no|#|details)\b|\[CARD\]|\bcvv\b', caseSensitive: false)),
  ('asked_ssn', RegExp(r'\bsocial\s?(security)?\s?(number|no|#)?\b|\bssn\b|\[SSN\]', caseSensitive: false)),
  ('asked_otp', RegExp(r'\bone[\s\-]?time\s?(code|password)\b|\[CODE\]|\botp\b|code (we|i) (sent|texted)', caseSensitive: false)),
  ('asked_gift_cards', RegExp(r'\b(gift|prepaid|itunes|google\s?play|steam|target|walmart|apple)\s?cards?\b|\[GIFTCARD\]', caseSensitive: false)),
  ('asked_wire_transfer', RegExp(r'\bwire\s?(transfer|it|the money)?\b|\bwestern\s?union\b|\bmoneygram\b', caseSensitive: false)),
  ('mentioned_bitcoin_atm', RegExp(r'\b(bitcoin|crypto|coin)\s?(atm|machine|kiosk)\b', caseSensitive: false)),
  ('asked_crypto', RegExp(r'\b(bitcoin|btc|ethereum|usdt|tether|crypto|wallet\s?address)\b|\[CRYPTO\]', caseSensitive: false)),
  ('instructed_cash_withdrawal', RegExp(r'\b(withdraw|take out|pull out)\b.{0,40}\b(cash|money|dollars)|\bcash out\b', caseSensitive: false)),
  ('courier_pickup', RegExp(r'\b(courier|agent|someone|driver|uber)\b.{0,40}\b(pick\s?up|collect|come by|come to)\b', caseSensitive: false)),
  ('instructed_stay_on_line', RegExp(r"\b(stay|remain|keep)\s?(on\s?the\s?(line|phone|call))\b|\bdon'?t\s?(hang\s?up|disconnect)\b|\bdo not hang up\b", caseSensitive: false)),
  ('refund_overpayment', RegExp(r'\b(refund|reimburse|credit)\b.{0,80}\b(too much|extra|overpaid|mistake|by accident)\b', caseSensitive: false)),
  ('asked_move_money', RegExp(r'\b(safe|secure|protected|government|temporary|new)\s?account\b|\bmove (the|your) (money|funds|savings)\b', caseSensitive: false)),
  ('asked_password', RegExp(r'\b(your|the)\s?(password|pin|passcode)\b', caseSensitive: false)),
];

class CallSession {
  final String household;
  final List<String> redactedLines = [];
  final List<Map<String, String>> indicators = [];
  final Set<String> tags = {};
  final DateTime started = DateTime.now();

  CallSession(this.household);

  /// Feed a raw transcript chunk. Returns the redacted text (use THIS for everything downstream).
  String ingest(String raw, List<Cue> newCues) {
    final r = redact(raw);
    redactedLines.add(r.text);
    for (final i in r.indicators) { if (!indicators.any((x) => x['value'] == i['value'])) indicators.add(i); }
    for (final c in newCues) { final t = cueToTag[c.key]; if (t != null) tags.add(t); }
    for (final (tag, re) in extraTags) { if (re.hasMatch(r.text)) tags.add(tag); }
    return r.text;
  }

  Map<String, dynamic> body(int score, {String? envelopeB64, String? envelopeFp}) => {
        'household': household,
        'kind': 'call',
        'started_at': started.millisecondsSinceEpoch / 1000,
        'ended_at': DateTime.now().millisecondsSinceEpoch / 1000,
        'tags': tags.toList()..sort(),
        'sequence': 'C',
        'score': score.clamp(0, 100),
        'indicators': indicators.take(50).toList(),
        'envelope': envelopeB64,
        'envelope_fp': envelopeFp,
      };

  /// Seal the redacted transcript to the analysis key (fetched from the server) and push. Tags-only if
  /// the server has no analysis key configured.
  Future<Map<String, dynamic>> submit(Api api, int score, List<String> cueKeys) async {
    String? env; String? fp;
    try {
      final k = await api.ingestPubkey();
      final pub = k['public_key'] as String?;
      if (pub != null && pub.isNotEmpty) {
        final payload = jsonEncode({'v': 1, 'kind': 'call', 'transcript': redactedLines, 'cues': cueKeys, 'tags': tags.toList()});
        env = base64.encode(await seal(pub, utf8.encode(payload)));
        fp = k['fingerprint'] as String?;
      }
    } catch (_) {
      // no key or offline: still send the shape
    }
    return api.ingestSession(body(score, envelopeB64: env, envelopeFp: fp));
  }
}
