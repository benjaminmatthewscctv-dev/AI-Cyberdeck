import 'dart:convert';
import 'dart:math';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';
import 'testing_phase.dart';

/// Client for the Security Center add-on API. Bearer token minted from the dashboard.
class Api {
  String server = '';
  String token = '';
  bool get linked => server.isNotEmpty && token.isNotEmpty;

  Future<void> load() async {
    final p = await SharedPreferences.getInstance();
    server = p.getString('server') ?? '';
    token = p.getString('token') ?? '';
  }

  Future<void> save(String s, String t) async {
    final u = Uri.tryParse(s.trim());
    if (u == null || !(u.scheme == 'http' || u.scheme == 'https') || u.host.isEmpty) throw ApiError('Enter the full address, like https://guard.example.com');
    if (!serverAllowed(u)) throw ApiError('This build only links to https:// nodes.');   // [TESTING-PHASE] see testing_phase.dart
    server = s.trim().replaceAll(RegExp(r'/$'), '');
    token = t.trim();
    final p = await SharedPreferences.getInstance();
    await p.setString('server', server);
    await p.setString('token', token);
  }

  Map<String, String> get _h => {'content-type': 'application/json', 'authorization': 'Bearer $token'};

  Future<Map<String, dynamic>> _post(String path, Map<String, dynamic> body) async {
    final r = await http.post(Uri.parse('$server$path'), headers: _h, body: jsonEncode(body))
        .timeout(const Duration(seconds: 5));
    if (r.statusCode == 401) throw ApiError('This phone is not linked to Security Center.');
    if (r.statusCode >= 400) throw ApiError('Server error ${r.statusCode}');
    return jsonDecode(r.body) as Map<String, dynamic>;
  }

  Future<Map<String, dynamic>> _get(String path) async {
    final r = await http.get(Uri.parse('$server$path'), headers: _h).timeout(const Duration(seconds: 5));
    if (r.statusCode == 401) throw ApiError('This phone is not linked to Security Center.');
    if (r.statusCode >= 400) throw ApiError('Server error ${r.statusCode}');
    return jsonDecode(r.body) as Map<String, dynamic>;
  }

  Future<bool> test() async { await _get('/api/ext/policy'); return true; }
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

  // Self-update
  Future<Map<String, dynamic>> appLatest(String abi) => _get('/api/app/latest?abi=${Uri.encodeQueryComponent(abi)}');
  /// A bare request with the bearer header, for streamed downloads.
  http.Request request(String method, String path) => http.Request(method, Uri.parse('$server$path'))..headers.addAll(_h);
  Future<Map<String, dynamic>> ingestSession(Map<String, dynamic> body) => _post('/api/ingest/session', body);
}

class ApiError implements Exception { final String message; ApiError(this.message); @override String toString() => message; }
