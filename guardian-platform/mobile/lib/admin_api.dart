import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';
import 'api.dart';

/// Admin session for the dashboard/admin endpoints (detection log, overrides, lists, categories, callers,
/// device tokens, circle management).
///
/// Signs in with the admin password once and keeps ONLY the session cookie (the node issues a 7-day
/// `guardian_session` cookie); the password is never stored. Admin sessions are per node, so this client is
/// bound to one node: the app's primary (the home PC) by default.
class AdminApi {
  final Api api;
  String server = '';
  String cookie = '';
  AdminApi(this.api);

  bool get signedIn => cookie.isNotEmpty && server.isNotEmpty;

  Future<void> load() async {
    final p = await SharedPreferences.getInstance();
    server = p.getString('admin_server') ?? '';
    cookie = p.getString('admin_cookie') ?? '';
  }

  Future<void> _save() async {
    final p = await SharedPreferences.getInstance();
    await p.setString('admin_server', server);
    await p.setString('admin_cookie', cookie);
  }

  Map<String, String> get _h => {
        'content-type': 'application/json',
        if (cookie.isNotEmpty) 'cookie': 'guardian_session=$cookie',
      };

  /// The addresses this phone can reach the home PC by, best first: the one the app is using right now (it already
  /// failed over if Tailscale is off), then the rest of the linked list. The home PC is one node, so its session
  /// cookie is valid whichever of its addresses carries it (Tailscale name, home Wi-Fi address, tunnel address).
  List<String> _candidates([String? first]) => {
        if (first != null && first.isNotEmpty) first,
        if (api.server.isNotEmpty) api.server,
        ...api.servers,
        Api.tunnelServer,                 // the PC inside Guardian's own tunnel, when away with it on
      }.toList();

  /// Sign in to [node] (default: whichever address of the home PC answers). Throws [ApiError] with a plain message.
  Future<void> signIn(String password, {String? node}) async {
    final candidates = node != null ? [node] : _candidates();
    if (candidates.isEmpty) throw ApiError('Link this phone first so the app knows your node.');
    http.Response? r;
    var base = '';
    for (final c in candidates) {
      try {
        r = await http
            .post(Uri.parse('$c/api/login'),
                headers: {'content-type': 'application/json'}, body: jsonEncode({'password': password}))
            .timeout(const Duration(seconds: 6));
        base = c;
        break;
      } on SocketException {
        continue;
      } on TimeoutException {
        continue;
      } on http.ClientException {
        continue;
      }
    }
    if (r == null) throw ApiError('The home PC did not answer at any of its addresses. Check you are on the home Wi-Fi or connected away from home.');
    if (r.statusCode == 401) throw ApiError('Wrong admin password.');
    if (r.statusCode >= 400) throw ApiError('Sign-in failed (${r.statusCode}).');
    final m = RegExp(r'guardian_session=([^;]+)').firstMatch(r.headers['set-cookie'] ?? '');
    if (m == null) throw ApiError('The node did not return a session.');
    server = base;
    cookie = m.group(1)!;
    await _save();
  }

  Future<void> signOut() async {
    try {
      if (signedIn) await http.post(Uri.parse('$server/api/logout'), headers: _h).timeout(const Duration(seconds: 5));
    } catch (_) {}
    cookie = '';
    await _save();
  }

  Future<dynamic> _send(String method, String path, [Map<String, dynamic>? body]) async {
    if (!signedIn) throw ApiError('Sign in as admin first.');
    http.Response? r;
    for (final base in _candidates(server)) {           // the signed-in address first, then the PC's other addresses
      final uri = Uri.parse('$base$path');
      try {
        final f = switch (method) {
          'POST' => http.post(uri, headers: _h, body: jsonEncode(body ?? <String, dynamic>{})),
          'DELETE' => http.delete(uri, headers: _h),
          _ => http.get(uri, headers: _h),
        };
        r = await f.timeout(const Duration(seconds: 10));
        if (base != server) { server = base; await _save(); }
        break;
      } on SocketException {
        continue;
      } on TimeoutException {
        continue;
      } on http.ClientException {
        continue;
      }
    }
    if (r == null) throw ApiError('The home PC did not answer at any of its addresses.');
    if (r.statusCode == 401) {
      cookie = '';
      await _save();
      throw ApiError('Admin session expired. Sign in again.');
    }
    if (r.statusCode >= 400) {
      String? detail;
      try {
        detail = (jsonDecode(r.body) as Map)['detail']?.toString();
      } catch (_) {}
      throw ApiError(detail ?? 'Server error ${r.statusCode}');
    }
    return r.body.isEmpty ? <String, dynamic>{} : jsonDecode(r.body);
  }

  Future<Map<String, dynamic>> _get(String p) async => _map(await _send('GET', p));
  /// A bare list reply is wrapped as {items: [...]} so the Guardian 2 readers never hit a cast error.
  static Map<String, dynamic> _map(dynamic v) => v is List ? <String, dynamic>{'items': v} : v is Map ? v.cast<String, dynamic>() : <String, dynamic>{};
  static String _q(Map<String, Object?> q) {
    final parts = [for (final e in q.entries) if (e.value != null && e.value.toString().isNotEmpty) '${e.key}=${Uri.encodeQueryComponent(e.value.toString())}'];
    return parts.isEmpty ? '' : '?${parts.join('&')}';
  }
  static String _id(Object id) => Uri.encodeComponent(id.toString());
  Future<Map<String, dynamic>> _post(String p, [Map<String, dynamic>? b]) async => _map(await _send('POST', p, b));
  Future<void> _delete(String p) => _send('DELETE', p);

  // ---- node + detection log
  Future<Map<String, dynamic>> status() => _get('/api/admin/status');
  Future<Map<String, dynamic>> overview() => _get('/api/overview');
  Future<Map<String, dynamic>> events({String? status, String q = '', int limit = 300}) => _get(
      '/api/admin/events?limit=$limit${status != null ? '&status=$status' : ''}${q.isNotEmpty ? '&q=${Uri.encodeQueryComponent(q)}' : ''}');
  Future<Map<String, dynamic>> shadow({int days = 14, String? verdict}) =>
      _get('/api/center/shadow?days=$days${verdict != null ? '&verdict=$verdict' : ''}');
  Future<void> shadowVerdict(int rowId, String verdict) => _post('/api/center/shadow/$rowId/verdict', {'verdict': verdict});
  Future<void> approve(int eventId, Map<String, dynamic> body) => _post('/api/events/$eventId/approve', body);
  Future<void> deny(int eventId) => _post('/api/events/$eventId/deny');

  // ---- customization
  Future<List<dynamic>> overrides() async => (await _send('GET', '/api/overrides')) as List<dynamic>;
  Future<void> addOverride(String domain, String action) => _post('/api/overrides', {'domain': domain, 'action': action});
  Future<void> deleteOverride(int id) => _delete('/api/overrides/$id');
  Future<Map<String, dynamic>> list(String name) => _get('/api/admin/lists/$name');
  Future<void> editList(String name, {List<String> add = const [], List<String> remove = const []}) =>
      _post('/api/admin/lists/$name', {'add': add, 'remove': remove});
  Future<Map<String, dynamic>> categories() => _get('/api/admin/categories');
  Future<void> toggleCategory(String key, bool enabled) => _post('/api/admin/categories/$key', {'enabled': enabled});
  Future<Map<String, dynamic>> callers() => _get('/api/admin/callers');
  Future<void> callerOverride(String number, String category, String note) =>
      _post('/api/admin/callers/override', {'number': number, 'category': category, 'note': note});
  Future<void> deleteCallerOverride(String nhash) => _delete('/api/admin/callers/override/$nhash');

  // ---- users: device tokens + trusted circle
  Future<List<dynamic>> tokens() async => (await _send('GET', '/api/devices/tokens')) as List<dynamic>;
  Future<Map<String, dynamic>> mintToken(String name, String kind) => _post('/api/devices/tokens', {'name': name, 'kind': kind});
  Future<void> revokeToken(int id) => _delete('/api/devices/tokens/$id');
  Future<Map<String, dynamic>> circle() => _get('/api/admin/circle');
  Future<Map<String, dynamic>> invite(String name, {String role = 'verifier'}) => _post('/api/admin/circle/invite', {'name': name, 'role': role});
  Future<void> setRole(int deviceId, String role) => _post('/api/admin/circle/members/$deviceId/role', {'role': role});
  Future<void> removeMember(int deviceId) => _delete('/api/admin/circle/members/$deviceId');

  // ---- home devices (area 1): cutting a device off from the internet is an admin decision
  Future<Map<String, dynamic>> quarantine(String ip, bool on) => _post('/api/f/devices/${Uri.encodeComponent(ip)}/quarantine', {'on': on});
  // ---- Part 3: the one-time factory-password check needs consent (#18); the router audit is admin-only (#16/#17)
  Future<Map<String, dynamic>> deviceConsent(String ip, bool checks) => _post('/api/f/devices/${Uri.encodeComponent(ip)}/consent', {'checks': checks});
  Future<Map<String, dynamic>> netAudit() => _get('/api/f/net/audit');

  // ---- assurance (Part 2): the court ledger (every serious alert's verdict, including the refuted ones) and a drill now
  Future<Map<String, dynamic>> courtLedger() => _get('/api/f/assurance/court');
  Future<Map<String, dynamic>> runDrill() => _post('/api/f/assurance/drill');

  // ---- Part 4 / Guardian 2 (CONTRACT-PART4.md), Explore -> Manage: the household's approvals, limits, budgets, cards
  // and assistants. The node enforces who may decide (L3 needs a verifier; a caregiver never decides).
  Future<Map<String, dynamic>> purchasesPending() => _get('/api/f/purchases/pending');
  Future<Map<String, dynamic>> purchaseDecide(String id, String decision, {String? note}) =>
      _post('/api/f/purchases/${_id(id)}/decide', {'decision': decision, if (note != null && note.isNotEmpty) 'note': note});
  Future<Map<String, dynamic>> purchases({String? member, int days = 30, int limit = 100}) => _get('/api/f/purchases${_q({'member': member, 'days': days, 'limit': limit})}');
  Future<Map<String, dynamic>> purchasePolicy(String member) => _get('/api/f/purchases/policy${_q({'member': member})}');
  Future<Map<String, dynamic>> setPurchasePolicy(String member, Map<String, dynamic> policy) => _post('/api/f/purchases/policy${_q({'member': member})}', policy);
  Future<Map<String, dynamic>> purchaseLevels() => _get('/api/f/purchases/levels');
  Future<Map<String, dynamic>> budget({String? member}) => _get('/api/f/budget${_q({'member': member})}');
  Future<Map<String, dynamic>> setBudget(String category, num limit, {String? member, bool? rollover}) =>
      _post('/api/f/budget', {'category': category, 'limit': limit, if (member != null) 'member': member, if (rollover != null) 'rollover': rollover});
  Future<Map<String, dynamic>> budgetSuggest({String? member}) => _post('/api/f/budget/suggest', {if (member != null) 'member': member});
  Future<Map<String, dynamic>> cards() => _get('/api/f/cards');
  Future<Map<String, dynamic>> cardControls(String id, Map<String, dynamic> controls) => _post('/api/f/cards/${_id(id)}/controls', controls);
  Future<Map<String, dynamic>> agents() => _get('/api/f/agents');
  Future<Map<String, dynamic>> agentLimits(String id, Map<String, dynamic> limits) => _post('/api/f/agents/${_id(id)}/limits', limits);
  Future<void> revokeAgent(String id) => _delete('/api/f/agents/${_id(id)}');
  Future<Map<String, dynamic>> advisorProfile(String member) => _get('/api/f/advisor/profile${_q({'member': member})}');
  Future<Map<String, dynamic>> advisorInsights({String? member}) => _get('/api/f/advisor/insights${_q({'member': member})}');
  Future<Map<String, dynamic>> advisorAdvice(String requestId) => _get('/api/f/advisor/advice/${_id(requestId)}');

  // ---- Part 7 (CONTRACT-PART7.md): the My exposure catalog grows without code changes. New entries are validated by the
  // node against the catalog schema; built-in entries can only be hidden, never deleted.
  Future<Map<String, dynamic>> exposureCatalog() => _get('/api/f/exposure/catalog');
  Future<Map<String, dynamic>> exposureCatalogAdd(Map<String, dynamic> entry) => _post('/api/admin/exposure/catalog', entry);
  Future<Map<String, dynamic>> exposureCatalogHide(String id) => _post('/api/admin/exposure/catalog/${_id(id)}/hide');

  // ---- Part 5 (CONTRACT-PART5.md), Explore -> Manage -> Quick actions: setup from anywhere. Keys and secrets are
  // write-only: the node reports set / not set (a URL's host at most), never a value, and this client never keeps one.
  // (link-browser is not here: it hands a browser its link code and only the admin page on that browser can use it.)
  static List<Map<String, dynamic>> _rows(dynamic v, List<String> keys) {
    if (v is List) return v.whereType<Map>().map((e) => e.cast<String, dynamic>()).toList();
    if (v is Map) {
      for (final k in keys) {
        if (v[k] is List) return _rows(v[k], const []);
      }
    }
    return <Map<String, dynamic>>[];
  }

  /// The setup checklist: [{id, title, ok: true|false|null, detail, action?}].
  Future<List<Map<String, dynamic>>> quickStatus() async => _rows(await _send('GET', '/api/admin/quick/status'), const ['items', 'checks', 'status']);
  /// The allow-listed settings: [{key, label, help, set, hint, group}] (never a value).
  Future<List<Map<String, dynamic>>> quickSettings() async => _rows(await _send('GET', '/api/admin/quick/settings'), const ['items', 'settings']);
  /// Write one setting ("" clears it) -> {ok, key, set, restart_needed}.
  Future<Map<String, dynamic>> setQuickSetting(String key, String value) => _post('/api/admin/quick/settings', {'key': key, 'value': value});
  /// Push "Test from Guardian" through the notifier -> {sent, error?}.
  Future<Map<String, dynamic>> quickTestAlert() => _post('/api/admin/quick/test-alert');
  /// Restart the server on the PC -> {restarting, back_in_s}. The node exits about a second after answering.
  Future<Map<String, dynamic>> quickRestart() => _post('/api/admin/quick/restart', {'confirm': 'restart'});

  /// Is the node answering? (GET /api/health, no session needed; never throws.)
  Future<bool> health() async {
    if (server.isEmpty) return false;
    try {
      final r = await http.get(Uri.parse('$server/api/health')).timeout(const Duration(seconds: 3));
      return r.statusCode == 200;
    } catch (_) {
      return false;
    }
  }
}
