import 'package:flutter/material.dart';
import 'package:mobile_scanner/mobile_scanner.dart';
import 'package:permission_handler/permission_handler.dart';

/// Ask for the camera, then scan one QR code. Returns its text, or null (with [problem] told why).
Future<String?> scanCode(BuildContext context, void Function(String) problem) async {
  // The scanner needs the camera; Android only grants it when asked at runtime.
  final perm = await Permission.camera.request();
  if (!perm.isGranted) {
    problem(perm.isPermanentlyDenied
        ? 'Camera permission is off for this app. Allow it in the phone settings, or type the code instead.'
        : 'Camera permission was not granted, so the code cannot be scanned. Type it instead.');
    if (perm.isPermanentlyDenied) openAppSettings();
    return null;
  }
  if (!context.mounted) return null;
  return Navigator.of(context).push<String>(MaterialPageRoute(builder: (_) => const ScanScreen()));
}

class ScanScreen extends StatelessWidget {
  const ScanScreen({super.key});
  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('Scan the code')),
    body: MobileScanner(
      onDetect: (cap) {
        final v = cap.barcodes.firstOrNull?.rawValue;
        if (v != null) Navigator.of(context).pop(v);
      },
      errorBuilder: (context, error, _) => Center(child: Padding(padding: const EdgeInsets.all(24), child: Column(mainAxisSize: MainAxisSize.min, children: [
        const Icon(Icons.no_photography_outlined, size: 48),
        const SizedBox(height: 12),
        Text(switch (error.errorCode) {
          MobileScannerErrorCode.permissionDenied => 'The app is not allowed to use the camera. Allow it in the phone settings, or type the code in Settings.',
          MobileScannerErrorCode.unsupported => 'This phone has no usable camera for scanning. Type the code in Settings.',
          _ => 'The camera could not be started (${error.errorDetails?.message ?? error.errorCode.name}). Type the code in Settings.',
        }, textAlign: TextAlign.center, style: Theme.of(context).textTheme.bodyLarge),
        const SizedBox(height: 16),
        if (error.errorCode == MobileScannerErrorCode.permissionDenied) const FilledButton(onPressed: openAppSettings, child: Text('Open app settings')),
        TextButton(onPressed: () => Navigator.of(context).pop(), child: const Text('Back')),
      ])))));
}
