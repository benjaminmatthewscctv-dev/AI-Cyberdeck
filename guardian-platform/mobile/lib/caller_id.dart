import 'dart:io';
import 'package:flutter/services.dart';
import 'api.dart';

/// Bridge to the native caller-screening pieces.
///
/// Android: CallScreeningService (android/.../ScreeningService.kt). The system
/// hands us each incoming number *before* it rings; we answer from a local
/// cache filled by `sync()` and may silence or reject it.
///
/// iOS: a Call Directory Extension (ios/CallDirectory). iOS never lets an app
/// see a live incoming number, so we push a *list* of numbers with labels
/// ("Security Center: reported scam") and iOS shows the label on the call
/// screen. The list is refreshed from the server's hot-number feed.
class CallerId {
  static const _ch = MethodChannel('securitycenter/callerid');
  final Api api;
  CallerId(this.api);

  Future<bool> get enabled async => (await _ch.invokeMethod<bool>('isEnabled')) ?? false;
  Future<void> requestRole() => _ch.invokeMethod('requestRole');   // Android ROLE_CALL_SCREENING; iOS opens Settings

  /// Pull the numbers currently hitting many users and hand them to the OS.
  /// Server sends hashes; we can't reverse them, so the phone sends its own
  /// recent-callers list (hashed the same way) and gets back matches. On iOS
  /// the extension needs full numbers, so blocklist entries the user has
  /// confirmed locally are the ones that get written.
  Future<int> sync() async {
    if (!api.linked) return 0;
    final local = await _ch.invokeMethod<List<dynamic>>('flaggedNumbers') ?? [];
    await _ch.invokeMethod('reload', {'numbers': local});
    return local.length;
  }

  /// Called from the native side (Android) for each incoming call.
  static void bind(Future<Map<String, dynamic>> Function(String number) onIncoming) {
    _ch.setMethodCallHandler((call) async {
      if (call.method == 'incoming') return onIncoming(call.arguments as String);
      return null;
    });
  }

  Future<void> markLocal(String number, String category) =>
      _ch.invokeMethod('mark', {'number': number, 'category': category});

  static bool get isAndroid => Platform.isAndroid;
}
