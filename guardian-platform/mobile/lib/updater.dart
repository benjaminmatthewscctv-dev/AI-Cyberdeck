import 'dart:convert';
import 'dart:io';
import 'package:crypto/crypto.dart';
import 'package:cryptography/cryptography.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;
import 'package:package_info_plus/package_info_plus.dart';
import 'package:path_provider/path_provider.dart';
import 'api.dart';
import 'apps.dart';

/// Self-update from the linked Security Center node.
///
/// The node hosts APK revisions (`/api/app/latest`, `/api/app/download/{id}`). The phone compares
/// (version, build) with what it runs, downloads over its own bearer token, verifies the SHA-256 the
/// node published, then hands the file to Android's package installer through a native channel.
/// Android asks the person once to allow installs from this app; nothing installs silently.
///
/// Part 3 #31: the node signs each release manifest `{"build":N,"sha256":"…","version":"…"}` (canonical JSON:
/// sorted keys, no spaces) with its Ed25519 analysis key and publishes the public key at `/api/app/pubkey`.
/// The phone verifies that signature before trusting the checksum, and the checksum before installing. A node
/// that publishes a key but sends an unsigned or wrongly signed release is refused. A node that does not
/// publish a key yet (older build) falls back to the checksum alone and says so in the dialog.
class UpdateInfo {
  final int id; final String version; final int build; final String abi, notes, sha256, url; final int size; final bool mandatory;
  /// Which app this release is (build 17): "security" (Security Center, also every release from before the split) or "money".
  final String app;
  /// base64 Ed25519 signature over the canonical manifest, or '' when the node did not send one.
  final String signature;
  UpdateInfo.fromJson(Map<String, dynamic> j)
    : id = (j['id'] as num).toInt(), version = j['version'].toString(), build = (j['build'] as num).toInt(), abi = (j['abi'] ?? 'arm64-v8a').toString(),
      notes = (j['notes'] ?? '').toString(), sha256 = (j['sha256'] ?? '').toString().toLowerCase(), url = (j['url'] ?? '').toString(),
      size = ((j['size'] as num?) ?? 0).toInt(), mandatory = j['mandatory'] == true, app = (j['app'] ?? 'security').toString(),
      signature = (j['signature'] ?? j['manifest_signature'] ?? j['sig'] ?? '').toString();

  String get label => '$version (build $build)';
  /// Exactly what the node signed: sorted keys, no spaces.
  String get canonicalManifest => canonicalManifestFor(version: version, build: build, sha256: sha256, app: app);

  /// Security Center's manifest is the three keys every phone since #31 checks; another app's also signs its name
  /// (sorted first: {"app":"money","build":…}), so one app's release can't be passed off as the other's.
  static String canonicalManifestFor({required String version, required int build, required String sha256, String app = 'security'}) =>
      '{${app == 'security' ? '' : '"app":${jsonEncode(app)},'}"build":$build,"sha256":${jsonEncode(sha256)},"version":${jsonEncode(version)}}';
}

/// How the manifest was checked, for the dialog: signed and verified, or checksum-only on a node without a key.
enum ManifestTrust { signed, checksumOnly }

class Updater {
  static const _ch = MethodChannel('securitycenter/update');
  final Api api;
  /// The release channel this updater follows: this app's own ("security" or "money").
  final String app;
  Updater(this.api, {GuardianApp? app}) : app = GuardianApps.channelOf(app ?? GuardianApps.current);

  static Future<String> abi() async {
    try { return (await _ch.invokeMethod<String>('abi')) ?? 'arm64-v8a'; } catch (_) { return 'arm64-v8a'; }
  }

  static Future<String> installedLabel() async {
    final p = await PackageInfo.fromPlatform();
    return '${p.version} (build ${p.buildNumber})';
  }

  static List<int> _key(String version, int build) => [...version.split('.').map((x) => int.tryParse(x) ?? 0), build];
  static bool newer(String version, int build, String curVersion, int curBuild) {
    final a = _key(version, build), b = _key(curVersion, curBuild);
    for (var i = 0; i < a.length || i < b.length; i++) {
      final x = i < a.length ? a[i] : 0, y = i < b.length ? b[i] : 0;
      if (x != y) return x > y;
    }
    return false;
  }

  /// The newest release of [app] for this phone's ABI, installed or not; null when the node has none. Security
  /// Center uses it to install Guardian Money from home. Never throws.
  Future<UpdateInfo?> latest() async {
    if (!api.linked) return null;
    try {
      final r = await api.appLatest(await abi(), app: app);
      var rel = r['release'];
      if (rel is! Map<String, dynamic>) return null;
      // the node answers {release, manifest: {version, build, sha256, signature, algorithm[, app]} | null}
      final man = r['manifest'];
      if (man is Map && rel['signature'] == null && man['signature'] != null) rel = {...rel, 'signature': man['signature']};
      final info = UpdateInfo.fromJson(rel);
      return info.app == app ? info : null;           // an older node without the split only has Security Center releases
    } catch (_) { return null; }
  }

  /// Newer release of this app for this phone's ABI, or null. Never throws (an unreachable node is just "no update").
  Future<UpdateInfo?> check() async {
    if (!api.linked) return null;
    try {
      final info = await latest();
      if (info == null) return null;
      final p = await PackageInfo.fromPlatform();
      return newer(info.version, info.build, p.version, int.tryParse(p.buildNumber) ?? 0) ? info : null;
    } catch (_) { return null; }
  }

  // ---- #31 signed manifest

  /// The raw 32-byte Ed25519 public key from what the node sent: base64 or hex, raw or SPKI-wrapped (44 bytes).
  static List<int>? decodePublicKey(dynamic v) {
    if (v == null) return null;
    final s = v.toString().trim().replaceAll(RegExp(r'-----[A-Z ]+-----|\s'), '');
    if (s.isEmpty) return null;
    List<int>? b;
    if (RegExp(r'^[0-9a-fA-F]+$').hasMatch(s) && (s.length == 64 || s.length == 88)) {
      b = [for (var i = 0; i < s.length; i += 2) int.parse(s.substring(i, i + 2), radix: 16)];
    } else {
      try { b = base64Decode(base64.normalize(s)); } catch (_) { try { b = base64Url.decode(base64Url.normalize(s)); } catch (_) { return null; } }
    }
    if (b.length == 44) b = b.sublist(12);                 // SubjectPublicKeyInfo prefix for Ed25519
    return b.length == 32 ? b : null;
  }

  static List<int>? decodeSignature(String s) {
    final v = s.trim();
    if (v.isEmpty) return null;
    try {
      final b = RegExp(r'^[0-9a-fA-F]{128}$').hasMatch(v)
          ? [for (var i = 0; i < v.length; i += 2) int.parse(v.substring(i, i + 2), radix: 16)]
          : base64Decode(base64.normalize(v.replaceAll(RegExp(r'\s'), '')));
      return b.length == 64 ? b : null;
    } catch (_) { return null; }
  }

  /// Pure check, used by the tests: does [signatureB64] sign the canonical manifest under [publicKey]?
  static Future<bool> verifyManifest({required String version, required int build, required String sha256,
      required String signatureB64, required List<int> publicKey, String app = 'security'}) async {
    final sig = decodeSignature(signatureB64);
    if (sig == null || publicKey.length != 32) return false;
    final msg = utf8.encode(UpdateInfo.canonicalManifestFor(version: version, build: build, sha256: sha256, app: app));
    try {
      return await Ed25519().verify(msg, signature: Signature(sig, publicKey: SimplePublicKey(publicKey, type: KeyPairType.ed25519)));
    } catch (_) { return false; }
  }

  /// Fetch the node's key and verify the release manifest. Throws [ApiError] in plain words when the node has a
  /// key and the release does not check out; returns [ManifestTrust.checksumOnly] when the node has no key yet.
  Future<ManifestTrust> verifyRelease(UpdateInfo info) async {
    List<int>? key;
    try {
      final r = await api.appPubkey();
      key = decodePublicKey(r['public_key'] ?? r['pubkey'] ?? r['key']);
      if (key == null && r.isNotEmpty && (r['public_key'] ?? r['pubkey'] ?? r['key']) != null) {
        throw ApiError('Guardian at home\'s signing key could not be read, so this update was not installed.');
      }
    } on ApiError catch (e) {
      // 404 / "not found" style answers mean an older node without signing; anything else is a real refusal
      final m = e.message.toLowerCase();
      if (m.contains('not found') || m.contains('404') || m.contains('not answer')) { key = null; } else { rethrow; }
    }
    if (key == null) return ManifestTrust.checksumOnly;
    if (info.signature.isEmpty) throw ApiError('This release is not signed by Guardian at home, so it was not installed.');
    final ok = await verifyManifest(version: info.version, build: info.build, sha256: info.sha256, signatureB64: info.signature, publicKey: key, app: info.app);
    if (!ok) throw ApiError('The release\'s signature did not match Guardian at home\'s key, so it was not installed.');
    return ManifestTrust.signed;
  }

  /// Download to the app cache with progress (0..1), verify the signed manifest and the hash, return the file path.
  Future<String> download(UpdateInfo info, void Function(double) onProgress, {void Function(ManifestTrust)? onTrust}) async {
    final trust = await verifyRelease(info);                                    // before a single byte is fetched
    onTrust?.call(trust);
    if (!RegExp(r'^[0-9a-f]{64}$').hasMatch(info.sha256)) throw ApiError('Guardian at home did not publish a checksum for this release, so it was not installed.');
    final dir = Directory('${(await getTemporaryDirectory()).path}/updates');
    await dir.create(recursive: true);
    final file = File('${dir.path}/${info.app == 'money' ? 'GuardianMoney' : 'SecurityCenter'}-${info.version}-${info.build}.apk');
    final client = http.Client();
    try {
      final resp = await client.send(api.request('GET', info.url));
      if (resp.statusCode != 200) throw ApiError('Download failed (${resp.statusCode})');
      final sink = file.openWrite();
      var got = 0;
      final total = resp.contentLength ?? info.size;
      await for (final chunk in resp.stream) {
        sink.add(chunk); got += chunk.length;
        if (total > 0) onProgress(got / total);
      }
      await sink.close();
    } finally { client.close(); }
    final digest = await sha256.bind(file.openRead()).first;
    if (digest.toString() != info.sha256) {
      await file.delete();
      throw ApiError('The downloaded file did not match Guardian at home\'s checksum, so it was discarded.');
    }
    return file.path;
  }

  Future<bool> canInstall() async {
    try { return (await _ch.invokeMethod<bool>('canInstall')) ?? false; } catch (_) { return false; }
  }
  Future<void> openInstallSettings() => _ch.invokeMethod('openInstallSettings');
  /// Hands the file to Android's installer. The native side first checks the file really is [app]'s package
  /// (a release filed under the wrong app on the node is refused, never installed).
  Future<void> install(String path, {String? app}) async {
    final a = (app ?? this.app) == 'money' ? GuardianApp.money : GuardianApp.security;
    try {
      await _ch.invokeMethod('install', {'path': path, 'package': GuardianApps.packageOf(a)});
    } on PlatformException catch (e) {
      if (e.code == 'wrong_app') throw ApiError('That download is not ${GuardianApps.nameOf(a)}, so it was not installed. Tell the household admin.');
      rethrow;
    }
  }
}
