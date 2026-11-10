// The install dialog for a release from Guardian at home: this app's own update, or (build 17) Security Center
// installing Guardian Money. The signed manifest and the checksum are checked before Android is asked to install.
import 'package:flutter/material.dart';
import 'apps.dart';
import 'g2/ui.dart' show plainError;
import 'updater.dart';

class UpdateDialog extends StatefulWidget {
  final Updater updater; final UpdateInfo info; final bool force;
  const UpdateDialog({super.key, required this.updater, required this.info, this.force = false, this.installing = false});
  /// Installing the other app (Security Center installing Guardian Money), not updating this one.
  final bool installing;
  @override
  State<UpdateDialog> createState() => _UpdateDialogState();
}

class _UpdateDialogState extends State<UpdateDialog> {
  double? progress; String? error; String? path; ManifestTrust? trust;

  Future<void> _go() async {
    setState(() { error = null; progress = 0; });
    try {
      if (!await widget.updater.canInstall()) {
        setState(() { error = 'Android needs a one-time permission to let ${GuardianApps.nameOf(GuardianApps.current)} install ${widget.installing ? 'apps from Guardian at home' : 'its own updates'}. Allow it, then tap Install again.'; progress = null; });
        await widget.updater.openInstallSettings();
        return;
      }
      final p = path ?? await widget.updater.download(widget.info, (v) { if (mounted) setState(() => progress = v); },
          onTrust: (v) { if (mounted) setState(() => trust = v); });
      path = p;
      await widget.updater.install(p, app: widget.info.app);
      if (mounted) setState(() => progress = null);
    } catch (e) {
      if (mounted) setState(() { error = plainError(e); progress = null; });
    }
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: Text(widget.installing ? 'Install ${widget.info.app == 'money' ? 'Guardian Money' : 'Security Center'} ${widget.info.label}' : 'Update to ${widget.info.label}'),
    content: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(widget.installing ? 'Guardian at home has it ready for this phone. It uses the link this phone already has.'
          : widget.info.notes.isNotEmpty ? widget.info.notes : 'A newer build is on Guardian at home.'),
      const SizedBox(height: 8),
      Text('${(widget.info.size / 1048576).toStringAsFixed(1)} MB, ${widget.info.abi}. '
           '${trust == ManifestTrust.signed ? 'Your node\'s signature on this release checked out, and the file is checked against its checksum before Android installs it.'
             : trust == ManifestTrust.checksumOnly ? 'Guardian at home does not sign releases yet; the file is checked against its checksum before Android installs it.'
             : 'Guardian at home\'s signature and checksum are checked before Android installs it.'}',
           style: Theme.of(context).textTheme.bodySmall),
      if (progress != null) ...[const SizedBox(height: 12), LinearProgressIndicator(value: progress), const SizedBox(height: 4), Text('Downloading ${(progress! * 100).round()}%')],
      if (error != null) ...[const SizedBox(height: 12), Text(error!, style: TextStyle(color: Theme.of(context).colorScheme.error))],
    ]),
    actions: [
      if (!widget.force) TextButton(onPressed: () => Navigator.pop(context), child: const Text('Later')),
      FilledButton(onPressed: progress == null ? _go : null, child: Text(path == null ? 'Install' : 'Install again')),
    ]);
}
