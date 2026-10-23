import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';
import 'testing_phase.dart';

/// Client for the Security Center API. Bearer token minted from the dashboard.
///
/// Redundant nodes: the phone knows a primary and optional backup node (the home PC and the deck hub).
/// Both hold the same token and the same data (they replicate), so any request that cannot reach the
/// active node is retried on the next one, and the phone sticks with whichever answered.
class Api {
  List<String> servers = [];
  int _active = 0;
  String token = '';
  String get server => servers.isEmpty ? '' : servers[_active.clamp(0, servers.length - 1)];
  String get primary => servers.isEmpty ? '' : servers.first;
  String get backup => servers.length > 1 ? servers[1] : '';
  bool get linked => servers.isNotEmpty && token.isNotEmpty;

  Future<void> load() async {
    final p = await SharedPreferences.getInstance();
    servers = p.getStringList('servers') ?? [if ((p.getString('server') ?? '').isNotEmpty) p.getString('server')!];
    token = p.getString('token') ?? '';
    _active = 0;
  }

  static String _clean(String s) {
    final v = s.trim().replaceAll(RegExp(r'/+$'), '');
    final u = Uri.tryParse(v);
    if (u == null || !(u.scheme == 'http' || u.scheme == 'https') || u.host.isEmpty) throw ApiError('Enter the full address, like https://guard.example.com');
    if (!serverAllowed(u)) throw ApiError('This build only links to https:// nodes.');   // [TESTING-PHASE] see testing_phase.dart
    return v;
  }

  Future<void> save(String primaryAddr, String t, {String backupAddr = ''}) async {
    final list = [_clean(primaryAddr), if (backupAddr.trim().isNotEmpty) _clean(backupAddr)];
    servers = list.toSet().toList();
    _active = 0;
    token = t.trim();
    final p = await SharedPreferences.getInstance();
    await p.setStringList('servers', servers);
    await p.setString('server', servers.first);
    await p.setString('token', token);
  }

  Map<String, String> get _h => {'content-type': 'application/json', 'authorization': 'Bearer $token'};

  /// The node's proxy answered but the app behind it is down: treated like no answer, so the next node is tried.
  static const _gatewayDown = {502, 503, 504};
  DateTime _primaryRetryAt = DateTime.fromMillisecondsSinceEpoch(0);

  /// Try the active node, then the others. Network failures and gateway errors fail over; any other HTTP
  /// error is an answer. After a failover the primary is retried first every 30 s, so the phone drifts back to
  /// it once it recovers instead of staying on the backup for good.
  Future<http.Response> _send(Future<http.Response> Function(String base) f, {Duration timeout = const Duration(seconds: 5)}) async {
    if (servers.isEmpty) throw ApiError('This phone is not linked to Security Center.');
    var start = _active;
    if (_active != 0 && DateTime.now().isAfter(_primaryRetryAt)) {
      start = 0;
      _primaryRetryAt = DateTime.now().add(const Duration(seconds: 30));
    }
    for (var i = 0; i < servers.length; i++) {
      final idx = (start + i) % servers.length;
      try {
        final r = await f(servers[idx]).timeout(timeout);
        if (_gatewayDown.contains(r.statusCode)) continue;
        _active = idx;
        return r;
      } on SocketException { continue; } on TimeoutException { continue; } on http.ClientException { continue; } on HandshakeException { continue; }
    }
    // Last resort: the home PC's address inside Guardian's own tunnel. While "Home protection when away" is on,
    // Tailscale is off (Android runs one VPN at a time) and the home Wi-Fi address may be unreachable, but the PC
    // always answers on its tunnel address (WireGuard-encrypted end to end). Not reachable elsewhere: fails fast.
    if (!servers.contains(tunnelServer)) {
      try {
        final r = await f(tunnelServer).timeout(timeout);
        if (!_gatewayDown.contains(r.statusCode)) return r;
      } on SocketException { /* not on the tunnel */ } on TimeoutException { /* not on the tunnel */ } on http.ClientException { /* not on the tunnel */ }
    }
    throw ApiError(servers.length > 1 ? 'Neither Security Center node answered.' : 'Security Center did not answer.');
  }

  /// Guardian's address inside its own WireGuard tunnel (10.66.66.1 is the PC; see tunnel.py).
  static const tunnelServer = 'http://10.66.66.1:8080';

  Map<String, dynamic> _decode(http.Response r) {
    if (r.statusCode == 401) throw ApiError('This phone is not linked to Security Center.');
    if (r.statusCode >= 400) {
      String? detail;
      try { detail = (jsonDecode(r.body) as Map)['detail']?.toString(); } catch (_) {}
      throw ApiError(detail ?? 'Server error ${r.statusCode}');
    }
    if (r.body.trim().isEmpty) return <String, dynamic>{};
    final v = jsonDecode(r.body);
    return v is List ? <String, dynamic>{'items': v} : v as Map<String, dynamic>;   // a bare list is wrapped, never a cast error
  }

  Future<Map<String, dynamic>> _post(String path, Map<String, dynamic> body) async =>
      _decode(await _send((b) => http.post(Uri.parse('$b$path'), headers: _h, body: jsonEncode(body))));

  Future<Map<String, dynamic>> _get(String path) async =>
      _decode(await _send((b) => http.get(Uri.parse('$b$path'), headers: _h)));

  Future<Map<String, dynamic>> _delete(String path) async =>
      _decode(await _send((b) => http.delete(Uri.parse('$b$path'), headers: _h)));

  Future<bool> test() async { await _get('/api/ext/policy'); return true; }

  /// Test every configured node on its own: {address: null when fine, else the reason}.
  Future<Map<String, String?>> testEach() async {
    final out = <String, String?>{};
    for (final b in servers) {
      try {
        final r = await http.get(Uri.parse('$b/api/ext/policy'), headers: _h).timeout(const Duration(seconds: 5));
        out[b] = r.statusCode == 200 ? null : (r.statusCode == 401 ? 'link code not known here yet (nodes sync every few minutes)' : 'HTTP ${r.statusCode}');
      } catch (e) {
        out[b] = 'not reachable';
      }
    }
    return out;
  }
  Future<Map<String, dynamic>> lookup(String number) => _get('/api/calls/lookup?number=${Uri.encodeQueryComponent(number)}');
  Future<void> report(String number, String category, int score) =>
      _post('/api/calls/report', {'number': number, 'category': category, 'score': score});
  Future<Map<String, dynamic>> analyze(String callId, String text, {bool isFinal = false}) =>
      _post('/api/calls/analyze', {'call_id': callId, 'text': text, 'final': isFinal});
  Future<void> escalate(String callId, String? number, int score, String summary) =>
      _post('/api/calls/escalate', {'call_id': callId, 'number': number, 'score': score, 'summary': summary});
  Future<Map<String, dynamic>> check(String url) => _post('/api/ext/check', {'url': url, 'context': 'navigation'});

  // Capture ingest (push only). The household pseudonym is generated once and kept on the phone;
  // the server stores only its hash.
  Future<String> household() async {
    final p = await SharedPreferences.getInstance();
    var h = p.getString('household');
    if (h == null || h.isEmpty) {
      // The server derives the real household from the device token; this value is only a client-side
      // label, but it is still drawn from the CSPRNG rather than the clock.
      final rnd = Random.secure();
      final r = List.generate(18, (_) => rnd.nextInt(36).toRadixString(36)).join();
      h = 'p_$r'; await p.setString('household', h);
    }
    return h;
  }
  Future<Map<String, dynamic>> ingestPubkey() => _get('/api/ingest/pubkey');
  Future<Map<String, dynamic>> learnedCues() => _get('/api/calls/cues');
  Future<Map<String, dynamic>> watchLatest() => _get('/api/watch/latest');

  // Trusted circle: the people who verify for the protected person, and the dashboard numbers.
  Future<Map<String, dynamic>> circle() => _get('/api/circle');
  Future<Map<String, dynamic>> dashboard() => _get('/api/circle/dashboard');
  /// An invite carries a role: a verifier decides, a caregiver (Part 3 #23) may only read and is logged.
  Future<Map<String, dynamic>> circleInvite(String name, {String role = 'verifier'}) =>
      _post('/api/circle/invite', {'name': name, if (role != 'verifier') 'role': role});
  /// What the caregiver's phone did, for the verifiers.
  Future<Map<String, dynamic>> caregiverLog() => _get('/api/circle/caregiver_log');
  Future<void> circleRemove(int deviceId) => _delete('/api/circle/members/$deviceId');
  Future<Map<String, dynamic>> circleAsk(String kind, String summary, int score) =>
      _post('/api/circle/ask', {'kind': kind, 'summary': summary, 'score': score});
  Future<void> circleAnswer(String id, String verdict, String note) =>
      _post('/api/circle/requests/$id/answer', {'verdict': verdict, 'note': note});
  Future<void> circleHold(int eventId, String decision) => _post('/api/circle/holds/$eventId', {'decision': decision});

  /// Join someone's circle as a verifier. The invite code is the credential: the node answers with this
  /// phone's own link code. An invite lives on the node that made it, so every address is tried.
  Future<void> joinCircle(String primaryAddr, String code, String name, {String backupAddr = ''}) async {
    final list = {_clean(primaryAddr), if (backupAddr.trim().isNotEmpty) _clean(backupAddr)}.toList();
    String? last;
    for (final b in list) {
      try {
        final r = await http.post(Uri.parse('$b/api/circle/join'), headers: {'content-type': 'application/json'},
            body: jsonEncode({'code': code.trim(), 'name': name.trim()})).timeout(const Duration(seconds: 6));
        if (r.statusCode == 200) {
          final tok = (jsonDecode(r.body) as Map<String, dynamic>)['token'] as String;
          await save(list.first, tok, backupAddr: list.length > 1 ? list[1] : '');
          return;
        }
        try { last = (jsonDecode(r.body) as Map)['detail']?.toString(); } catch (_) { last = 'Server error ${r.statusCode}'; }
      } on SocketException { last ??= 'Security Center did not answer.'; } on TimeoutException { last ??= 'Security Center did not answer.'; }
        on http.ClientException { last ??= 'Security Center did not answer.'; } on HandshakeException { last ??= 'Security Center did not answer.'; }
    }
    throw ApiError(last ?? 'Security Center did not answer.');
  }

  // Corrections: report a false alarm, a missed scam or an app problem; see what became of it.
  Future<Map<String, dynamic>> correction(Map<String, dynamic> body) => _post('/api/corrections', body);
  Future<Map<String, dynamic>> correctionsMine() => _get('/api/corrections/mine');

  // Everyday safety tools (guardian_features): payment pause, family safe word, "I got scammed" recovery,
  // the "is this legit?" checker, and email breach watch. All use this phone's saved link token.
  Future<Map<String, dynamic>> checkLegit(String content) => _post('/api/f/check', {'content': content});
  Future<Map<String, dynamic>> payQuestions() => _get('/api/f/pay/questions');
  Future<Map<String, dynamic>> payAssess(Map<String, bool> answers, String method, String amount) =>
      _post('/api/f/pay/assess', {'answers': answers, 'method': method, 'amount': amount});
  Future<Map<String, dynamic>> safewordStatus() => _get('/api/f/safeword');
  Future<Map<String, dynamic>> safewordVerify(String word) => _post('/api/f/safeword/verify', {'word': word});
  Future<Map<String, dynamic>> recoveryOptions() => _get('/api/f/recovery/options');
  Future<Map<String, dynamic>> recoveryBuild(List<String> picks) => _post('/api/f/recovery', {'picks': picks});
  Future<Map<String, dynamic>> recoveryStep(String plan, String step, bool done) =>
      _post('/api/f/recovery/step', {'plan': plan, 'step': step, 'done': done});
  Future<Map<String, dynamic>> watchEmail(String email) => _post('/api/f/breach/watch', {'email': email});

  // ---- Six protection areas (guardian_features: vision, docs, computers, accounts, kids, devices).
  // Area 2: a QR code the phone decoded is checked like a pasted link (shorteners are followed on the node).
  Future<Map<String, dynamic>> checkQr(String content) => _post('/api/f/check', {'content': content, 'kind': 'qr'});
  /// A photo of a text, email, letter or bill. [kind] is "screenshot", "letter" or "auto". The node's vision
  /// model reads it; a 503 means the reader is asleep and the message says so. Image uploads get a longer wait.
  Future<Map<String, dynamic>> checkImage(List<int> jpegBytes, String kind, {String? hint}) async =>
      _decode(await _send((b) => http.post(Uri.parse('$b/api/f/check/image'), headers: _h,
          body: jsonEncode({'image': base64Encode(jpegBytes), 'kind': kind, if (hint != null) 'hint': hint})), timeout: const Duration(seconds: 90)));
  // Area 6: letters, invoices, servicer changes, checks.
  Future<Map<String, dynamic>> docsCheck(String text, {String? kind}) => _post('/api/f/docs/check', {'text': text, if (kind != null) 'kind': kind});
  Future<Map<String, dynamic>> payees() => _get('/api/f/payees');
  Future<Map<String, dynamic>> addPayee(String name, {String phone = '', String last4 = '', String note = ''}) =>
      _post('/api/f/payees', {'name': name, if (phone.isNotEmpty) 'phone': phone, if (last4.isNotEmpty) 'account_last4': last4, if (note.isNotEmpty) 'note': note});
  Future<void> deletePayee(dynamic id) => _delete('/api/f/payees/$id');
  Future<Map<String, dynamic>> verifyPayee(String name, {String phone = '', String last4 = ''}) =>
      _post('/api/f/docs/verify_payee', {'name': name, if (phone.isNotEmpty) 'phone': phone, if (last4.isNotEmpty) 'account_last4': last4});
  Future<Map<String, dynamic>> checks() => _get('/api/f/checks');
  Future<Map<String, dynamic>> addCheck(String payee, String amount, {String date = ''}) =>
      _post('/api/f/checks', {'payee': payee, 'amount': amount, if (date.isNotEmpty) 'date': date});
  Future<Map<String, dynamic>> checkCleared(dynamic id, String amount) => _post('/api/f/checks/$id/cleared', {'amount': amount});
  Future<Map<String, dynamic>> docsSeason() => _get('/api/f/docs/season');
  // Area 4: protected computers and the payment pause they arm.
  Future<Map<String, dynamic>> computers() => _get('/api/f/computers');
  Future<Map<String, dynamic>> computerClear(String machine) => _post('/api/f/computers/${Uri.encodeComponent(machine)}/clear', {});
  Future<Map<String, dynamic>> payStatus() => _get('/api/f/pay/status');
  /// Something took control of a machine. The phone reports accessibility grants with kind "accessibility_grant".
  Future<Map<String, dynamic>> computersEvent(String machine, String kind, {String? tool, bool? signed, Map<String, dynamic>? context}) =>
      _post('/api/f/computers/event', {'machine': machine, 'kind': kind, if (tool != null) 'tool': tool, if (signed != null) 'signed': signed, if (context != null) 'context': context});
  // Area 3: SIM swap and account takeover.
  Future<Map<String, dynamic>> simEvent(String state, {String? carrier, bool? hadWifi}) =>
      _post('/api/f/account/sim', {'state': state, if (carrier != null) 'carrier': carrier, if (hadWifi != null) 'had_wifi': hadWifi});
  Future<Map<String, dynamic>> accountHealth() => _get('/api/f/account/health');
  Future<Map<String, dynamic>> accountChecklist(String id, bool done) => _post('/api/f/account/checklist', {'id': id, 'done': done});
  // Area 5: a child's phone.
  Future<Map<String, dynamic>> kidsProfile() => _get('/api/f/kids/profile');
  /// [patterns] is the parent's consent for message-pattern checks on this child's phone (Part 3 #25).
  Future<Map<String, dynamic>> setKidsProfile(bool child, {String? label, num? purchaseLimit, bool? patterns}) =>
      _post('/api/f/kids/profile', {'child': child, if (label != null) 'label': label, if (purchaseLimit != null) 'purchase_limit': purchaseLimit,
          if (patterns != null) 'patterns': patterns});
  Future<Map<String, dynamic>> kidsPurchase(String app, num amount, {String currency = 'USD'}) =>
      _post('/api/f/kids/purchase', {'app': app, 'amount': amount, 'currency': currency});
  Future<Map<String, dynamic>> kidsCard() => _get('/api/f/kids/card');
  // Area 1: devices on the home network (quarantine is admin-only: AdminApi.quarantine).
  Future<Map<String, dynamic>> devices() => _get('/api/f/devices');
  Future<Map<String, dynamic>> labelDevice(String ip, String label) => _post('/api/f/devices/${Uri.encodeComponent(ip)}/label', {'label': label});

  // ---- Assurance (Part 2): "Protected" is a measurement the node makes, never a claim the phone assumes.
  /// The protection certificate: verdict CERTIFIED or PROCESS-COMPLETE, the six checks, coverage per member, the
  /// last drill and the court counts. Only this reply may turn the Home card green.
  Future<Map<String, dynamic>> assuranceCard() => _get('/api/f/assurance/card');
  /// Everyone in the household with their type (elder, adult, teen, child, caregiver, guest).
  Future<Map<String, dynamic>> members() => _get('/api/f/members');
  Future<Map<String, dynamic>> setMemberProfile(String device, String type, {String? label}) =>
      _post('/api/f/members/${Uri.encodeComponent(device)}/profile', {'type': type, if (label != null && label.isNotEmpty) 'label': label});
  /// What this phone has switched on, sent on every launch so the node can measure the "calls" and "messages" layers.
  Future<Map<String, dynamic>> postFlags(Map<String, bool> flags) => _post('/api/f/members/flags', {'flags': flags});

  // ---- Part 3 (CONTRACT-PART3.md). One method per endpoint; every reply is read defensively by the screens.
  // #1/#3/#4 money: notification templates for the phone, money events (amount bucket only, never a payee name),
  // the people allowed near the money.
  Future<Map<String, dynamic>> moneyTemplates() => _get('/api/f/money/templates');
  Future<Map<String, dynamic>> moneyEvent(Map<String, dynamic> event) => _post('/api/f/money/event', event);
  Future<Map<String, dynamic>> moneyAuthorised() => _get('/api/f/money/authorised');
  Future<Map<String, dynamic>> addAuthorised(String name, String role, {String addedBy = 'phone'}) =>
      _post('/api/f/money/authorised', {'name': name, 'role': role, 'added_by': addedBy});
  Future<void> deleteAuthorised(dynamic id) => _delete('/api/f/money/authorised/$id');
  // #5 mailbox connector (read-only; the node only ever keeps counts and kinds).
  Future<Map<String, dynamic>> mailStatus() => _get('/api/f/mail/status');
  Future<Map<String, dynamic>> mailConnect(String provider) => _get('/api/f/mail/connect?provider=${Uri.encodeQueryComponent(provider)}');
  Future<Map<String, dynamic>> mailRecent() => _get('/api/f/mail/recent');
  Future<Map<String, dynamic>> mailDisconnect() => _post('/api/f/mail/disconnect', {});
  // #7 "watch for someone pretending to be me": own name only, with consent.
  Future<Map<String, dynamic>> peopleWatch(String displayName, String town, {bool consent = true}) =>
      _post('/api/f/people/watch', {'display_name': displayName, 'town': town, 'consent': consent});
  Future<Map<String, dynamic>> peopleWatchStatus() => _get('/api/f/people/watch');
  // #27 family drills: consent from the member's own phone; scripts, start and outcome from the verifier's.
  Future<Map<String, dynamic>> drillScripts() => _get('/api/f/drill/scripts');
  Future<Map<String, dynamic>> drillConsent(bool on) => _post('/api/f/drill/consent', {'on': on});
  Future<Map<String, dynamic>> drillStart(String script, String member) => _post('/api/f/drill/start', {'script': script, 'member': member});
  Future<Map<String, dynamic>> drillResult(String script, String member, String outcome) =>
      _post('/api/f/drill/result', {'script': script, 'member': member, 'outcome': outcome});
  // #32 what Guardian did and what it keeps, the last 30 days.
  Future<Map<String, dynamic>> transparency() => _get('/api/f/transparency');
  // #25 kids message patterns: ids only ever leave the phone, and only with the parent's consent.
  Future<Map<String, dynamic>> kidsPatterns() => _get('/api/f/kids/patterns');
  Future<Map<String, dynamic>> kidsPattern(List<String> patternIds, String app) => _post('/api/f/kids/pattern', {'pattern_ids': patternIds, 'app': app});
  // #11 app-install guard shares the download-guard table (kind "apk", machine = this phone).
  Future<Map<String, dynamic>> downloadsScan(Map<String, dynamic> body) => _post('/api/f/downloads/scan', body);
  Future<Map<String, dynamic>> downloadDecision(dynamic id, String decision) => _post('/api/f/downloads/$id/decision', {'decision': decision});
  Future<Map<String, dynamic>> downloads() => _get('/api/f/downloads');
  // #19/#18 devices: a device that left the house; the firmware version typed by the person.
  Future<Map<String, dynamic>> offboardDevice(String ip) => _post('/api/f/devices/${Uri.encodeComponent(ip)}/offboard', {});
  Future<Map<String, dynamic>> deviceFirmware(String ip, String version) => _post('/api/f/devices/${Uri.encodeComponent(ip)}/firmware', {'version': version});

  // ---- Part 4 / Guardian 2 (CONTRACT-PART4.md): approvals, budget, cards, agents and the advisor. One method per
  // endpoint; the screens read every reply defensively because the server modules are built in parallel.
  static String _q(Map<String, Object?> q) {
    final parts = [for (final e in q.entries) if (e.value != null && e.value.toString().isNotEmpty) '${e.key}=${Uri.encodeQueryComponent(e.value.toString())}'];
    return parts.isEmpty ? '' : '?${parts.join('&')}';
  }
  static String _id(Object id) => Uri.encodeComponent(id.toString());
  // purchases.py: the approval engine
  /// The ONE decision path: {actor, member?, merchant, amount, currency, items?, channel, cart_hash?, note?} -> Decision.
  Future<Map<String, dynamic>> purchaseRequest(Map<String, dynamic> request) => _post('/api/f/purchases/request', request);
  Future<Map<String, dynamic>> purchaseVerify(String approvalToken, {required num amount, required Object merchant, String? cartHash, bool consume = false}) =>
      _post('/api/f/purchases/verify', {'approval_token': approvalToken, 'amount': amount, 'merchant': merchant, if (cartHash != null) 'cart_hash': cartHash, if (consume) 'consume': true});
  /// Requests this phone may decide: its own L2s, and L3s when it is a verifier.
  Future<Map<String, dynamic>> purchasesPending() => _get('/api/f/purchases/pending');
  /// [decision] is "approve" or "decline". The app asks for the fingerprint / face before an approve.
  Future<Map<String, dynamic>> purchaseDecide(String id, String decision, {String? note}) =>
      _post('/api/f/purchases/${_id(id)}/decide', {'decision': decision, if (note != null && note.isNotEmpty) 'note': note});
  Future<Map<String, dynamic>> purchases({String? member, int days = 30, int limit = 100}) => _get('/api/f/purchases${_q({'member': member, 'days': days, 'limit': limit})}');
  Future<Map<String, dynamic>> purchasePolicy({String? member}) => _get('/api/f/purchases/policy${_q({'member': member})}');
  Future<Map<String, dynamic>> setPurchasePolicy(Map<String, dynamic> policy, {String? member}) => _post('/api/f/purchases/policy${_q({'member': member})}', policy);
  Future<Map<String, dynamic>> purchaseLevels() => _get('/api/f/purchases/levels');
  // budget.py: envelopes
  Future<Map<String, dynamic>> budget({String? member}) => _get('/api/f/budget${_q({'member': member})}');
  Future<Map<String, dynamic>> setBudget(String category, num limit, {String? member, bool? rollover}) =>
      _post('/api/f/budget', {'category': category, 'limit': limit, if (member != null) 'member': member, if (rollover != null) 'rollover': rollover});
  Future<Map<String, dynamic>> budgetInsights({String? member}) => _get('/api/f/budget/insights${_q({'member': member})}');
  /// Advisor-proposed envelopes from the last 90 days; the member accepts each row with [setBudget].
  Future<Map<String, dynamic>> budgetSuggest({String? member}) async =>
      _decode(await _send((b) => http.post(Uri.parse('$b/api/f/budget/suggest'), headers: _h, body: jsonEncode({if (member != null) 'member': member})), timeout: const Duration(seconds: 30)));
  // cards.py: the sandbox issuer (virtual cards only; no real card numbers ever reach the phone)
  Future<Map<String, dynamic>> cards() => _get('/api/f/cards');
  Future<Map<String, dynamic>> createCard(String label, {String? member}) => _post('/api/f/cards', {'label': label, if (member != null) 'member': member});
  /// {locked?, per_txn_max?, monthly_max?, allow_mcc?, block_mcc?, allow_merchants?}
  Future<Map<String, dynamic>> cardControls(String id, Map<String, dynamic> controls) => _post('/api/f/cards/${_id(id)}/controls', controls);
  /// "Try a tap": the full authorization path as if the processor called ({merchant: {name, mcc?}, amount}).
  Future<Map<String, dynamic>> cardSimulate(String id, Map<String, dynamic> merchant, num amount) =>
      _post('/api/f/cards/${_id(id)}/simulate', {'merchant': merchant, 'amount': amount});
  // agents.py: assistants that buy on the member's behalf
  Future<Map<String, dynamic>> agents() => _get('/api/f/agents');
  /// Returns {id, token: "gag_…" (shown once), limits}. The token is never stored on the phone.
  Future<Map<String, dynamic>> createAgent(String name, Map<String, dynamic> limits, {String? member}) =>
      _post('/api/f/agents', {'name': name, 'limits': limits, if (member != null) 'member': member});
  Future<Map<String, dynamic>> agentLimits(String id, Map<String, dynamic> limits) => _post('/api/f/agents/${_id(id)}/limits', limits);
  Future<void> revokeAgent(String id) => _delete('/api/f/agents/${_id(id)}');
  // advisor.py: the AI that understands the member
  Future<Map<String, dynamic>> advisorProfile({String? member}) => _get('/api/f/advisor/profile${_q({'member': member})}');
  Future<Map<String, dynamic>> setAdvisorProfile(Map<String, dynamic> profile, {String? member}) => _post('/api/f/advisor/profile${_q({'member': member})}', profile);
  /// "Ask Guardian": {answer, suggestions: [{label, action}]}. The model runs on the home PC's GPU and can take ~13 s when
  /// it reloads, so it gets a 25 s wait. `action` is one of the advisor's route ids (today, money.approvals, money.budget…).
  Future<Map<String, dynamic>> advisorAsk(String question, {String? member}) async =>
      _decode(await _send((b) => http.post(Uri.parse('$b/api/f/advisor/ask'), headers: _h, body: jsonEncode({'question': question, if (member != null) 'member': member})), timeout: const Duration(seconds: 25)));
  Future<Map<String, dynamic>> advisorInsights({String? member}) => _get('/api/f/advisor/insights${_q({'member': member})}');
  /// The five first-launch questions.
  Future<Map<String, dynamic>> advisorOnboarding() => _get('/api/f/advisor/onboarding');
  /// The advisor's member-tuned words for one request: {explanation, best_option, why, level?} (the level may only be higher).
  Future<Map<String, dynamic>> advisorAdvice(String requestId) => _get('/api/f/advisor/advice/${_id(requestId)}');

  // Part 6: Home protection when away (tunnel.py). Enrolment itself happens on the Android side (HomeTunnel.kt), which
  // keeps the keys; the phone only reads the home PC's view here and removes itself.
  /// {ready, reason?, endpoint, endpoint_is_dns, port, me: {address, last_handshake, rx, tx} | null, service_installed, listening}
  Future<Map<String, dynamic>> tunnelStatus() => _get('/api/f/tunnel/status');
  Future<void> tunnelRemove() => _delete('/api/f/tunnel/me');

  // Part 7: My exposure (exposure.py, CONTRACT-PART7.md) — a self-check of the member's OWN exposed information. The node
  // scopes every route to this phone's member; identifiers are only ever added from the member's own phone. Name, city and
  // phone are never sent to a third party: the node only builds the links the person opens. Replies are read defensively.
  /// {score 0-100, summary: {breaches, pastes, brokers_open, profiles, fixed}, identifiers: [{id, kind, label (masked), verified,
  /// verified_how}], findings: [...], next_steps, last_scan, circle_ok?}
  Future<Map<String, dynamic>> exposure() => _get('/api/f/exposure');
  /// [kind] is email | phone | username | name | city_state. An email starts verification (mailbox, a code, or self-declared).
  Future<Map<String, dynamic>> exposureAdd(String kind, String value, {String? label}) =>
      _post('/api/f/exposure/identifiers', {'kind': kind, 'value': value, if (label != null && label.isNotEmpty) 'label': label});
  /// {code}, or {resend: true} for a new code (the node sends one only when SMTP is set up at home).
  Future<Map<String, dynamic>> exposureVerify(Object id, String code, {bool resend = false}) =>
      _post('/api/f/exposure/identifiers/${_id(id)}/verify', {'code': code, if (resend) 'resend': true});
  Future<void> exposureRemove(Object id) => _delete('/api/f/exposure/identifiers/${_id(id)}');
  /// Starts a background scan: 202 {scan_id}. One full scan per identifier per 24 h (the node says so in its own words).
  Future<Map<String, dynamic>> exposureScan() => _post('/api/f/exposure/scan', {});
  Future<Map<String, dynamic>> exposureScanStatus(Object id) => _get('/api/f/exposure/scan/${_id(id)}');
  /// [status] is open | fixing | fixed | ignored; "Not me" is ignored with reason "not_me".
  Future<Map<String, dynamic>> exposureFinding(Object id, String status, {String? reason}) =>
      _post('/api/f/exposure/findings/${_id(id)}', {'status': status, if (reason != null) 'reason': reason});
  /// People-search sites: [{id, name, search_url (pre-filled in the reply only), optout_url, steps, status}].
  Future<Map<String, dynamic>> exposureBrokers() => _get('/api/f/exposure/brokers');
  /// [status] is found | requested | gone | not_listed.
  Future<Map<String, dynamic>> exposureBroker(Object id, String status) => _post('/api/f/exposure/brokers/${_id(id)}', {'status': status});
  /// "Let my circle check my exposure", from this member's own phone only.
  Future<Map<String, dynamic>> exposureConsent(bool circleOk) => _post('/api/f/exposure/consent', {'circle_ok': circleOk});
  /// The catalog of tools and playbooks (breach, paste, broker, profile, search, credit, gov, account, phone, google).
  Future<Map<String, dynamic>> exposureCatalog() => _get('/api/f/exposure/catalog');

  // Part 7B: "Opt me out" (CONTRACT-PART7B.md) — removal requests for the member's OWN data. Guardian writes the letters;
  // the member sends them from their own mail app (mailto), fills guided forms themselves, and taps what happened.
  // Guardian never sends mail for them, never fills or submits a form, and never needs their mail password.
  /// The letter profile, masked: {full_name, state, city?, email_for_replies} (possibly under "profile").
  Future<Map<String, dynamic>> optoutProfile() => _get('/api/f/exposure/optout/profile');
  /// {full_name?, state, city?, email_for_replies?} — a blank field is left out so the node reuses what it already has.
  Future<Map<String, dynamic>> optoutSaveProfile(Map<String, dynamic> profile) => _post('/api/f/exposure/optout/profile', profile);
  /// The queue: {brokers: [{id, name, method, to?, subject?, body?, mailto?, form_url?, checklist?, requires, status, due}], nationwide: [...]}.
  Future<Map<String, dynamic>> optoutPlan() => _post('/api/f/exposure/optout/plan', {});
  /// [status] is sent | awaiting_confirmation | confirmed | gone | refused | no_reply.
  Future<Map<String, dynamic>> optoutStatus(String broker, String status) => _post('/api/f/exposure/optout/${_id(broker)}/status', {'status': status});
  /// The follow-up letter once a broker's deadline has passed without a confirmation.
  Future<Map<String, dynamic>> optoutFollowup(String broker) => _get('/api/f/exposure/optout/followup/${_id(broker)}');

  // Self-update
  Future<Map<String, dynamic>> appLatest(String abi) => _get('/api/app/latest?abi=${Uri.encodeQueryComponent(abi)}');
  /// #31 the Ed25519 public key the node signs release manifests with ({public_key: base64}).
  Future<Map<String, dynamic>> appPubkey() => _get('/api/app/pubkey');
  /// A bare request with the bearer header, for streamed downloads.
  http.Request request(String method, String path) => http.Request(method, Uri.parse('$server$path'))..headers.addAll(_h);
  Future<Map<String, dynamic>> ingestSession(Map<String, dynamic> body) => _post('/api/ingest/session', body);
}

class ApiError implements Exception { final String message; ApiError(this.message); @override String toString() => message; }
