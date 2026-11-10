// Build 17: two apps from one codebase. Security Center (lib/main.dart, the "security" flavor) keeps the phone safe;
// Guardian Money (lib/main_money.dart, the "money" flavor) holds purchases, approvals, the budget, cards and
// assistants. Each can see whether the other is installed and open it at a screen; Guardian Money borrows this phone's
// Guardian link from Security Center (android/.../AppLinks.kt) so both act as the same family member.
import 'package:flutter/services.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'api.dart';

enum GuardianApp { security, money }

class GuardianApps {
  static const _ch = MethodChannel('guardian/apps');
  static const securityPackage = 'com.guardian.securitycenter';
  static const moneyPackage = 'com.guardian.money';

  /// Set once by the entry point (main.dart / main_money.dart) before runApp.
  static GuardianApp current = GuardianApp.security;
  static bool get isMoney => current == GuardianApp.money;

  /// The release channel name on the node (`/api/app/latest?app=`).
  static String channelOf(GuardianApp a) => a == GuardianApp.money ? 'money' : 'security';
  static String nameOf(GuardianApp a) => a == GuardianApp.money ? 'Guardian Money' : 'Security Center';
  static String packageOf(GuardianApp a) => a == GuardianApp.money ? moneyPackage : securityPackage;
  static GuardianApp get other => isMoney ? GuardianApp.security : GuardianApp.money;

  /// The apps this household runs (its tier; the node's GUARDIAN_APPS setting, read from /api/app/catalog and kept
  /// for the next start). Both until the node says otherwise, so nothing disappears because the node was slow.
  static Set<GuardianApp> enabled = {GuardianApp.security, GuardianApp.money};
  static bool has(GuardianApp a) => enabled.contains(a);
  static const _pref = 'apps_enabled';

  static Set<GuardianApp> _parse(Iterable<String> ids) {
    final out = <GuardianApp>{for (final a in GuardianApp.values) if (ids.contains(channelOf(a))) a};
    return out.isEmpty ? {GuardianApp.security, GuardianApp.money} : out;       // never "no apps at all"
  }

  /// Ask the node which apps the household runs. An older node (no catalog) or no answer keeps what was known.
  static Future<void> refreshCatalog(Api api) async {
    SharedPreferences? p;
    try { p = await SharedPreferences.getInstance(); enabled = _parse(p.getStringList(_pref) ?? const ['security', 'money']); } catch (_) {}
    if (!api.linked) return;
    try {
      final r = await api.appCatalog();
      final ids = [for (final a in (r['apps'] as List? ?? const [])) if (a is Map && a['enabled'] == true) a['app'].toString()];
      if (ids.isEmpty) return;
      enabled = _parse(ids);
      try { await p?.setStringList(_pref, [for (final a in enabled) channelOf(a)]); } catch (_) {}
    } on ApiError catch (e) {
      if (e.status == 404) { enabled = {GuardianApp.security, GuardianApp.money}; try { await p?.remove(_pref); } catch (_) {} }
    } catch (_) { /* offline: keep what was known */ }
  }

  /// Routes that belong to the Money app; everything else is Security Center's. This is the ONE test both routers
  /// use: Security Center forwards exactly the routes for which it is true, Guardian Money exactly the rest, so a
  /// route can never bounce between the two apps.
  static bool isMoneyRoute(String route) {
    final id = route.split(':').first.trim().toLowerCase();
    if (id.startsWith('protect.') || id == 'bank_alerts') return false;          // "protect.money" is the bank-alert check
    return id == 'money' || id.startsWith('money.') || id.contains('budget') || const {
      'approvals', 'purchases', 'budget', 'envelopes', 'envelope', 'cards', 'try_a_tap', 'agents', 'assistants', 'agents.connect',
      'buy', 'about_to_buy', 'explore.levels', 'levels', 'policy', 'approvals.how', 'family.approvals', 'budget.family',
    }.contains(id);
  }

  static Future<bool> installed(GuardianApp a) async {
    try { return (await _ch.invokeMethod<bool>('installed', {'pkg': packageOf(a)})) ?? false; } catch (_) { return false; }
  }

  /// Open [a] at [route]. False when it is not installed (or there is no native side, as in tests).
  static Future<bool> open(GuardianApp a, [String route = '']) async {
    try { return (await _ch.invokeMethod<bool>('open', {'pkg': packageOf(a), 'route': route})) ?? false; } catch (_) { return false; }
  }

  /// The route the other app asked this one to open at launch, if any; later ones arrive through [onRoute].
  static Future<String?> bind(void Function(String route) onRoute) async {
    _ch.setMethodCallHandler((call) async { if (call.method == 'route' && call.arguments != null) onRoute(call.arguments.toString()); return null; });
    try { return await _ch.invokeMethod<String>('launchRoute'); } catch (_) { return null; }
  }

  /// Security Center only: Guardian Money is on this phone (signed with the same key) and checked in recently as
  /// linked and allowed to notify. Only then does Security Center stop posting purchase notifications.
  static Future<bool> moneyReady() async {
    try { return (await _ch.invokeMethod<bool>('moneyReady')) ?? false; } catch (_) { return false; }
  }

  /// Guardian Money only: tell Security Center whether this app is linked and may notify.
  static Future<void> reportReady(bool ready) async {
    try { await _ch.invokeMethod('reportReady', {'ready': ready}); } catch (_) {}
  }

  /// Guardian Money only: ask Security Center for this phone's link. ({servers, token}) or an error word:
  /// not_installed, not_linked, not_allowed, cancelled.
  static Future<({List<String> servers, String token, String? error})> linkFromSecurity() async {
    try {
      final r = await _ch.invokeMapMethod<String, dynamic>('linkFromSecurity');
      if (r == null || r['ok'] != true) return (servers: const <String>[], token: '', error: (r?['error'] ?? 'cancelled').toString());
      return (servers: [for (final s in (r['servers'] as List? ?? const [])) s.toString()], token: (r['token'] ?? '').toString(), error: null);
    } catch (_) {
      return (servers: const <String>[], token: '', error: 'not_installed');
    }
  }

  static String linkErrorWords(String? e) => switch (e) {
    'not_installed' => 'Security Center is not on this phone. Link with an invite code instead.',
    'not_linked' => 'Security Center on this phone is not linked to Guardian yet. Link it first, or use an invite code here.',
    'not_allowed' => 'Security Center did not recognise this app. Install both apps from Guardian at home.',
    'busy' => 'Still asking Security Center. Try again in a moment.',
    _ => 'Nothing was linked.',
  };
}
