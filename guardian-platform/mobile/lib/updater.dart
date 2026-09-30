import 'dart:io';
import 'package:crypto/crypto.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;
import 'package:package_info_plus/package_info_plus.dart';
import 'package:path_provider/path_provider.dart';
import 'api.dart';

/// Self-update from the linked Security Center node.
///
/// The node hosts APK revisions (`/api/app/latest`, `/api/app/download/{id}`). The phone compares
/// (version, build) with what it runs, downloads over its own bearer token, verifies the SHA-256 the
/// node published, then hands the file to Android's package installer through a native channel.
/// Android asks the person once to allow installs from this app; nothing installs silently.
class UpdateInfo {
  final int id; final String version; final int build; final String abi, notes, sha256, url; final int size; final bool mandatory;
  UpdateInfo.fromJson(Map<String, dynamic> j)
    : id = j['id'] as int, version = j['version'] as String, build = (j['build'] as num).toInt(), abi = j['abi'] as String,
      notes = (j['notes'] ?? '') as String, sha256 = j['sha256'] as String, url = j['url'] as String,
      size = (j['size'] as num).toInt(), mandatory = j['mandatory'] == true;
  String get label => '$version (build $build)';
}

class Updater {
  static const _ch = MethodChannel('securitycenter/update');
  final Api api;
  Updater(this.api);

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

  /// Newer release for this phone's ABI, or null. Never throws (an unreachable node is just "no update").
  Future<UpdateInfo?> check() async {
    if (!api.linked) return null;
    try {
      final r = await api.appLatest(await abi());
      final rel = r['release'];
      if (rel is! Map<String, dynamic>) return null;
      final info = UpdateInfo.fromJson(rel);
      final p = await PackageInfo.fromPlatform();
      return newer(info.version, info.build, p.version, int.tryParse(p.buildNumber) ?? 0) ? info : null;
    } catch (_) { return null; }
  }

  /// Download to the app cache with progress (0..1), verify the hash, return the file path.
  Future<String> download(UpdateInfo info, void Function(double) onProgress) async {
    final dir = Directory('${(await getTemporaryDirectory()).path}/updates');
    await dir.create(recursive: true);
    final file = File('${dir.path}/SecurityCenter-${info.version}-${info.build}.apk');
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
      throw ApiError('The downloaded file did not match the node\'s checksum, so it was discarded.');
    }
    return file.path;
  }

  Future<bool> canInstall() async {
    try { return (await _ch.invokeMethod<bool>('canInstall')) ?? false; } catch (_) { return false; }
  }
  Future<void> openInstallSettings() => _ch.invokeMethod('openInstallSettings');
  Future<void> install(String path) => _ch.invokeMethod('install', {'path': path});
}
