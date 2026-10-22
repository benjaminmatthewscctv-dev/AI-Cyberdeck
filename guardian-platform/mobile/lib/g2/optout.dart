// Part 7B (CONTRACT-PART7B.md, phone): "Opt me out" — one place where a member asks every data broker to delete and
// stop selling THEIR OWN information. Guardian does the paperwork and the tracking; the member does only what a site
// needs a person for. The guardrails of Part 7 all still hold:
//   • letters go from the member's OWN mail app (mailto: with to/subject/body filled in); Guardian never sends mail for
//     them and never needs their mail password;
//   • a guided web form is opened for the member, with a checklist that puts ONE item at a time on the clipboard when
//     tapped; the member completes CAPTCHAs and confirmations; nothing is filled in or submitted by Guardian;
//   • whatever is copied is wiped from the clipboard after 60 seconds;
//   • only the member's own profile, from their own phone; shown masked when the node sends it back.
// The server routes are built in parallel, so every reply is read defensively: a missing key is a calm blank.
import 'dart:async';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../api.dart';
import 'exposure.dart';
import 'levels.dart';
import 'models.dart';
import 'ui.dart';

// ------------------------------------------------------------------ clipboard, wiped after 60 s
/// Copies one thing to the clipboard and wipes it again after [wipeAfter] (if it is still what was copied, or when the
/// clipboard can no longer be read because the app is in the background).
class ClipboardGuard {
  static Duration wipeAfter = const Duration(seconds: 60);
  static Timer? _timer;
  static String? _last;

  static Future<bool> copy(String text) async {
    if (text.isEmpty) return false;
    try { await Clipboard.setData(ClipboardData(text: text)); } catch (_) { return false; }
    _timer?.cancel();
    _last = text;
    _timer = Timer(wipeAfter, wipeNow);
    return true;
  }

  /// True while something Guardian copied is still waiting to be wiped.
  static bool get pending => _timer?.isActive ?? false;

  static Future<void> wipeNow() async {
    _timer?.cancel(); _timer = null;
    final t = _last; _last = null;
    if (t == null) return;
    try {
      final cur = await Clipboard.getData(Clipboard.kTextPlain);
      if (cur?.text == null || cur!.text == t) await Clipboard.setData(const ClipboardData(text: ''));
    } catch (_) {}
  }
}

// ------------------------------------------------------------------ links
/// Only real mailto: links are handed to the mail app.
Uri? mailLink(dynamic v) {
  final s = str(v);
  if (!s.toLowerCase().startsWith('mailto:')) return null;
  final u = Uri.tryParse(s);
  return u != null && u.scheme.toLowerCase() == 'mailto' ? u : null;
}

final _addr = RegExp(r'^[^@\s,;?&/]+@[^@\s,;?&/]+\.[A-Za-z]{2,}$');

/// A mailto: link with the address, subject and body filled in (percent-encoded, CRLF line breaks as RFC 6068 asks).
Uri? buildMailto(String to, String subject, String body) {
  final a = to.trim();
  if (!_addr.hasMatch(a)) return null;
  final b = body.replaceAll('\r\n', '\n').replaceAll('\n', '\r\n');
  final q = [if (subject.isNotEmpty) 'subject=${Uri.encodeComponent(subject)}', if (b.isNotEmpty) 'body=${Uri.encodeComponent(b)}'].join('&');
  return Uri.parse('mailto:$a${q.isEmpty ? '' : '?$q'}');
}

/// The body of a mailto: link, decoded (for "Copy the letter" when the node sent only the link).
String mailBody(Uri u) {
  final m = RegExp(r'(?:^|&)body=([^&]*)').firstMatch(u.query);
  if (m == null) return '';
  try { return Uri.decodeComponent(m.group(1)!).replaceAll('\r\n', '\n'); } catch (_) { return ''; }
}

String mailSubject(Uri u) {
  final m = RegExp(r'(?:^|&)subject=([^&]*)').firstMatch(u.query);
  if (m == null) return '';
  try { return Uri.decodeComponent(m.group(1)!); } catch (_) { return ''; }
}

/// One letter, ready for the mail app. A long letter may come as several drafts (part 1 of 2…).
class MailDraft {
  final Uri uri; final String to, subject, body;
  const MailDraft(this.uri, {this.to = '', this.subject = '', this.body = ''});
  String get text => body.isNotEmpty ? body : mailBody(uri);
}

/// Reads the drafts from a reply: drafts: [{mailto|to, subject, body}], mailto: "..." | [...], or to + subject + body.
List<MailDraft> draftsOf(Map<String, dynamic> m) {
  final to = str(m['to'] ?? m['privacy_email'] ?? m['email']), subject = str(m['subject']), body = str(m['body'] ?? m['letter']);
  final out = <MailDraft>[];
  void add(Uri? u, {String t = '', String s = '', String b = ''}) {
    if (u != null && !out.any((d) => d.uri.toString() == u.toString())) out.add(MailDraft(u, to: t, subject: s, body: b));
  }
  for (final d in maps(m['drafts'])) {
    final t = str(d['to']).isEmpty ? to : str(d['to']), s = str(d['subject']).isEmpty ? subject : str(d['subject']), b = str(d['body']);
    add(mailLink(d['mailto'] ?? d['url'] ?? d['uri']) ?? buildMailto(t, s, b), t: t, s: s, b: b);
  }
  if (out.isEmpty) {
    final raw = m['mailto'] ?? m['mailtos'];
    final list = raw is List ? raw : [raw];
    for (final x in list) {
      final u = mailLink(x is Map ? (x['mailto'] ?? x['url'] ?? x['uri']) : x);
      // one link carries the whole letter; split links carry their own parts, so the body is read from each link
      add(u, t: to, s: subject, b: list.length == 1 ? body : (x is Map ? str(x['body']) : ''));
    }
  }
  if (out.isEmpty && to.isNotEmpty) add(buildMailto(to, subject, body), t: to, s: subject, b: body);
  return out;
}

// ------------------------------------------------------------------ what a site asks of the person
const kOptoutRequires = {
  'captcha': ('A "prove you are a person" puzzle (CAPTCHA)', Icons.extension_outlined),
  'email_confirm': ('A confirmation email: open it and tap its link', Icons.mark_email_read_outlined),
  'id_upload': ('A photo of your ID', Icons.badge_outlined),
  'phone_confirm': ('A call or text to your phone to confirm', Icons.phone_iphone),
};
(String, IconData) requireWords(String k) => kOptoutRequires[k] ?? (k.replaceAll('_', ' '), Icons.info_outline);

List<String> _requires(dynamic v) {
  if (v is Map) return [for (final e in v.entries) if (e.value == true || e.value == 1) str(e.key).toLowerCase()];
  if (v is String) return v.split(RegExp(r'[,\s]+')).map((s) => s.trim().toLowerCase()).where((s) => s.isNotEmpty).toList();
  return strs(v).map((s) => s.toLowerCase()).toList();
}

// ------------------------------------------------------------------ the guided form checklist
class ChecklistItem {
  final String label, value, kind;
  const ChecklistItem(this.label, {this.value = '', this.kind = ''});
  bool get copyable => value.isNotEmpty;

  static ChecklistItem? fromAny(dynamic e) {
    if (e is Map) {
      final m = e.cast<String, dynamic>();
      final kind = str(m['kind'] ?? m['field'] ?? m['type'] ?? m['key']).toLowerCase();
      final value = str(m['value'] ?? m['copy'] ?? m['clipboard'] ?? m['text_to_copy']);
      var label = str(m['label'] ?? m['step'] ?? m['text'] ?? m['title'] ?? m['instruction']);
      if (label.isEmpty) label = fieldWords(kind);
      return label.isEmpty && value.isEmpty ? null : ChecklistItem(label.isEmpty ? 'Copy this' : label, value: value, kind: kind);
    }
    final s = str(e);
    return s.isEmpty ? null : ChecklistItem(s);
  }

  /// What is shown on the row: the person's own detail, masked; a link shows only its site.
  String get preview {
    final v = value;
    if (v.isEmpty) return '';
    final u = Uri.tryParse(v);
    if (u != null && (u.scheme == 'http' || u.scheme == 'https') && u.host.isNotEmpty) return '${u.host.replaceFirst('www.', '')}/…';
    if (kind.contains('email') || RegExp(r'^[^@\s]+@[^@\s]+$').hasMatch(v)) return maskIdentifier('email', v);
    if (kind.contains('phone')) return maskIdentifier('phone', v);
    if (kind.contains('city') || kind.contains('state') || kind == 'zip') return v;
    return maskIdentifier('name', v);
  }
}

String fieldWords(String kind) => switch (kind) {
  'profile_url' || 'listing_url' || 'url' || 'profile' || 'listing' => 'Paste the link to your listing',
  'name' || 'full_name' => 'Type your full name',
  'first_name' => 'Your first name', 'last_name' => 'Your last name',
  'city' => 'Your city', 'state' => 'Your state', 'city_state' => 'Your city and state',
  'email' || 'email_for_replies' => 'Your email (for their confirmation)',
  'phone' => 'Your phone number',
  _ => kind.replaceAll('_', ' '),
};

// ------------------------------------------------------------------ one broker in the queue
String normOptoutStatus(dynamic v) {
  final s = str(v).toLowerCase().replaceAll(RegExp(r'[\s-]+'), '_');
  return switch (s) {
    '' || 'todo' || 'to_do' || 'pending' || 'new' || 'ready' || 'not_sent' || 'queued' || 'draft' || 'open' || 'not_started' => 'todo',
    'requested' || 'submitted' => 'sent',
    'awaiting' || 'confirm' || 'needs_confirmation' || 'to_confirm' => 'awaiting_confirmation',
    'removed' || 'done' || 'deleted' => 'gone',
    'overdue' => 'no_reply',
    _ => s,
  };
}

const kOptoutStatusWords = {
  'todo': 'Not sent yet', 'sent': 'Sent, waiting for a reply', 'awaiting_confirmation': 'Waiting for you to confirm',
  'confirmed': 'They confirmed the removal', 'gone': 'Your listing is gone', 'refused': 'They said no', 'no_reply': 'No reply yet',
};

class OptoutBroker {
  final String id, name, method, status, to, subject, body, note;
  final List<MailDraft> drafts; final Uri? form, confirm; final List<ChecklistItem> checklist; final List<String> requires, steps;
  final DateTime? due, sent; final bool overdueFlag; final int? typicalDays; final String law;
  const OptoutBroker({required this.id, required this.name, this.method = 'email', this.status = 'todo', this.to = '', this.subject = '', this.body = '',
      this.note = '', this.drafts = const [], this.form, this.confirm, this.checklist = const [], this.requires = const [], this.steps = const [],
      this.due, this.sent, this.overdueFlag = false, this.typicalDays, this.law = ''});

  factory OptoutBroker.fromMap(Map<String, dynamic> m) {
    final drafts = draftsOf(m);
    final form = webLink(m['form_url'] ?? m['optout_url'] ?? m['form']);
    var method = str(m['method']).toLowerCase();
    if (!const {'email', 'form', 'both'}.contains(method)) method = drafts.isNotEmpty && form != null ? 'both' : form != null ? 'form' : 'email';
    final conf = m['confirmation'];
    final status = normOptoutStatus(m['status']);
    return OptoutBroker(
      id: str(m['id'] ?? m['broker'] ?? m['broker_id']), name: str(m['name']).isEmpty ? str(m['id']) : str(m['name']),
      method: method, status: status, to: str(m['to'] ?? m['privacy_email']), subject: str(m['subject']), body: str(m['body'] ?? m['letter']),
      note: str(m['note'] ?? m['message']), drafts: drafts, form: form,
      confirm: webLink(m['confirm_url'] ?? m['confirm_link'] ?? (conf is Map ? (conf['url'] ?? conf['link']) : null)),
      checklist: ((m['checklist'] is List) ? m['checklist'] as List : const []).map(ChecklistItem.fromAny).whereType<ChecklistItem>().toList(),
      requires: _requires(m['requires']), steps: strs(m['steps']),
      due: whenOf(m['due'] ?? m['due_ts'] ?? m['due_date']), sent: whenOf(m['sent_ts'] ?? m['sent'] ?? m['status_ts']),
      overdueFlag: m['overdue'] == true || m['followup'] == true || m['followup_ready'] == true || m['follow_up'] == true,
      typicalDays: numOf(m['typical_days'])?.round(), law: str(m['law'] ?? m['law_name'] ?? m['legal_basis']));
  }

  OptoutBroker withStatus(String s, {Uri? confirm}) => OptoutBroker(id: id, name: name, method: method, status: s, to: to, subject: subject, body: body,
      note: note, drafts: drafts, form: form, confirm: confirm ?? this.confirm, checklist: checklist, requires: requires, steps: steps,
      due: due, sent: sent, overdueFlag: s == status && overdueFlag, typicalDays: typicalDays, law: law);

  bool get isTodo => status == 'todo';
  bool get hasMail => drafts.isNotEmpty && method != 'form';
  bool get removed => status == 'confirmed' || status == 'gone';
  bool get waiting => status == 'sent' || status == 'no_reply';
  bool get needsConfirm => status == 'awaiting_confirmation';
  bool get finished => removed || status == 'refused';

  /// Whole days until the reply is due (negative once it is late). Null when there is no date.
  int? daysLeft(DateTime now) {
    final d = due;
    if (d == null) return null;
    return DateTime(d.year, d.month, d.day).difference(DateTime(now.year, now.month, now.day)).inDays;
  }

  bool overdue(DateTime now) => waiting && (overdueFlag || status == 'no_reply' || ((daysLeft(now) ?? 0) < 0));

  String waitingWords(DateTime now) {
    final d = daysLeft(now);
    if (overdue(now)) return d != null && d < 0 ? 'Reply overdue by ${-d} day${d == -1 ? '' : 's'}. Time for the follow-up letter.' : 'No reply yet. Time for the follow-up letter.';
    if (d == null) return 'Sent. Waiting for their reply.';
    if (d == 0) return 'Their reply is due today.';
    return '$d day${d == 1 ? '' : 's'} left for their reply.';
  }
}

// ------------------------------------------------------------------ statewide and national opt-outs
const _usStates = [
  ('AL', 'Alabama'), ('AK', 'Alaska'), ('AZ', 'Arizona'), ('AR', 'Arkansas'), ('CA', 'California'), ('CO', 'Colorado'), ('CT', 'Connecticut'),
  ('DE', 'Delaware'), ('DC', 'District of Columbia'), ('FL', 'Florida'), ('GA', 'Georgia'), ('HI', 'Hawaii'), ('ID', 'Idaho'), ('IL', 'Illinois'),
  ('IN', 'Indiana'), ('IA', 'Iowa'), ('KS', 'Kansas'), ('KY', 'Kentucky'), ('LA', 'Louisiana'), ('ME', 'Maine'), ('MD', 'Maryland'),
  ('MA', 'Massachusetts'), ('MI', 'Michigan'), ('MN', 'Minnesota'), ('MS', 'Mississippi'), ('MO', 'Missouri'), ('MT', 'Montana'), ('NE', 'Nebraska'),
  ('NV', 'Nevada'), ('NH', 'New Hampshire'), ('NJ', 'New Jersey'), ('NM', 'New Mexico'), ('NY', 'New York'), ('NC', 'North Carolina'),
  ('ND', 'North Dakota'), ('OH', 'Ohio'), ('OK', 'Oklahoma'), ('OR', 'Oregon'), ('PA', 'Pennsylvania'), ('RI', 'Rhode Island'),
  ('SC', 'South Carolina'), ('SD', 'South Dakota'), ('TN', 'Tennessee'), ('TX', 'Texas'), ('UT', 'Utah'), ('VT', 'Vermont'), ('VA', 'Virginia'),
  ('WA', 'Washington'), ('WV', 'West Virginia'), ('WI', 'Wisconsin'), ('WY', 'Wyoming'),
];
/// "AL", "Alabama", "madison, al" → "AL"; unknown → "".
String stateCode(String v) {
  final s = v.trim();
  if (s.isEmpty) return '';
  final tail = s.contains(',') ? s.split(',').last.trim() : s;
  for (final st in _usStates) {
    if (st.$1.toLowerCase() == tail.toLowerCase() || st.$2.toLowerCase() == tail.toLowerCase()) return st.$1;
  }
  return '';
}
String stateName(String code) => _usStates.where((s) => s.$1 == code).map((s) => s.$2).firstOrNull ?? code;

class NationwideOptout {
  final String id, name, note; final Uri? url; final List<String> steps, states; final List<ExposureLink> links;
  const NationwideOptout({required this.id, required this.name, this.note = '', this.url, this.steps = const [], this.states = const [], this.links = const []});
  factory NationwideOptout.fromMap(Map<String, dynamic> m) {
    final st = <String>{
      for (final s in strs(m['states'] ?? m['only_states'])) stateCode(s),
      for (final k in const ['state', 'only_state', 'residents']) if (stateCode(str(m[k])).isNotEmpty) stateCode(str(m[k])),
    }..remove('');
    return NationwideOptout(id: str(m['id']), name: str(m['name']).isEmpty ? str(m['id']) : str(m['name']), note: str(m['note'] ?? m['description']),
        url: webLink(m['url'] ?? m['optout_url']), steps: strs(m['steps']), states: st.toList(),
        links: [for (final l in maps(m['links'])) if (webLink(l['url']) != null) ExposureLink(str(l['label']).isEmpty ? 'Open the page' : str(l['label']), webLink(l['url'])!)]);
  }
  /// California's DROP is only for California residents; any entry limited to some states shows only there.
  bool get californiaOnly => states.isEmpty && RegExp(r'(^|[_\s-])drop($|[_\s-])|california|delete request and opt-out', caseSensitive: false).hasMatch('$id $name');
  bool showFor(String state) => states.isNotEmpty ? states.contains(state) : californiaOnly ? state == 'CA' : true;
}

// ------------------------------------------------------------------ the member's letter profile
class OptoutProfile {
  final String name, state, city, email; final bool isSet;
  const OptoutProfile({this.name = '', this.state = '', this.city = '', this.email = '', this.isSet = false});
  factory OptoutProfile.fromMap(Map<String, dynamic> r) {
    final p = mapOf(r['profile']).isNotEmpty ? mapOf(r['profile']) : r;
    final name = maskIdentifier('name', str(p['full_name'] ?? p['name']));
    final email = maskIdentifier('email', str(p['email_for_replies'] ?? p['email']));
    final state = stateCode(str(p['state']));
    final set = r['set'] == true || r['exists'] == true || r['configured'] == true || p['set'] == true ||
        (r['set'] == null && r['exists'] == null && state.isNotEmpty && (name.isNotEmpty || email.isNotEmpty));
    return OptoutProfile(name: name, state: state, city: str(p['city']), email: email, isSet: set);
  }
  String get words => [if (name.isNotEmpty) name, [if (city.isNotEmpty) city, if (state.isNotEmpty) stateName(state)].join(', '), if (email.isNotEmpty) 'replies to $email']
      .where((s) => s.isNotEmpty).join(' · ');
}

// ------------------------------------------------------------------ the whole queue
class OptoutPlan {
  final List<OptoutBroker> brokers; final List<NationwideOptout> nationwide; final String state;
  const OptoutPlan({this.brokers = const [], this.nationwide = const [], this.state = ''});

  factory OptoutPlan.fromMap(Map<String, dynamic> r, {String state = ''}) {
    final st = stateCode(str(r['state'] ?? mapOf(r['profile'])['state'])).isNotEmpty ? stateCode(str(r['state'] ?? mapOf(r['profile'])['state'])) : state;
    var brokers = listIn(r, const ['brokers', 'queue', 'items']).map(OptoutBroker.fromMap).where((b) => b.id.isNotEmpty).toList();
    // the mailbox catcher's "Confirm your <broker> removal" items: broker id + the link the member opens
    for (final c in [...maps(r['confirmations']), ...maps(r['confirm'])]) {
      final id = str(c['broker'] ?? c['broker_id'] ?? c['id']);
      final i = brokers.indexWhere((b) => b.id == id);
      if (i >= 0 && !brokers[i].finished) brokers[i] = brokers[i].withStatus('awaiting_confirmation', confirm: webLink(c['url'] ?? c['link']));
    }
    return OptoutPlan(brokers: brokers, state: st,
        nationwide: maps(r['nationwide']).map(NationwideOptout.fromMap).where((n) => n.name.isNotEmpty && n.showFor(st)).toList());
  }

  List<OptoutBroker> get toSend => brokers.where((b) => b.isTodo && b.hasMail).toList();
  List<OptoutBroker> get toFill => brokers.where((b) => b.isTodo && !b.hasMail && b.form != null).toList();
  List<OptoutBroker> get toConfirm => brokers.where((b) => b.needsConfirm).toList();
  List<OptoutBroker> get waiting => brokers.where((b) => b.waiting).toList();
  List<OptoutBroker> get finished => brokers.where((b) => b.finished).toList();
  List<OptoutBroker> overdue(DateTime now) => brokers.where((b) => b.overdue(now)).toList();
  int get removed => brokers.where((b) => b.removed).length;
  /// Things only the member can do now: letters to send, forms to fill, confirmations, follow-ups.
  int waitingOnMember(DateTime now) => toSend.length + toFill.length + toConfirm.length + overdue(now).length;
}

/// Ticks for the nationwide opt-outs: the member's own notes, kept on this phone.
class NationwideTicks {
  static const _k = 'optout.nationwide.done';
  static Future<Set<String>> load() async { try { return ((await SharedPreferences.getInstance()).getStringList(_k) ?? const []).toSet(); } catch (_) { return {}; } }
  static Future<void> save(Set<String> s) async { try { await (await SharedPreferences.getInstance()).setStringList(_k, s.toList()); } catch (_) {} }
}

// ------------------------------------------------------------------ setup sheet
/// Full name, state, city, reply email. Prefilled from what the member already added under My exposure; a blank name
/// or email keeps the one the node already has (it reuses the member's own identifiers). True when saved.
Future<bool> showOptoutSetup(BuildContext context, Api api, {OptoutProfile? current, ExposureView? exposure}) async {
  final ok = await showModalBottomSheet<bool>(context: context, isScrollControlled: true, showDragHandle: true,
      builder: (c) => _SetupSheet(api: api, current: current ?? const OptoutProfile(), exposure: exposure));
  return ok == true;
}

class _SetupSheet extends StatefulWidget {
  final Api api; final OptoutProfile current; final ExposureView? exposure;
  const _SetupSheet({required this.api, required this.current, this.exposure});
  @override
  State<_SetupSheet> createState() => _SetupSheetState();
}

class _SetupSheetState extends State<_SetupSheet> {
  final name = TextEditingController(), city = TextEditingController(), email = TextEditingController();
  String state = ''; String? error; bool busy = false;
  String knownName = '', knownEmail = '';

  @override
  void initState() {
    super.initState();
    final p = widget.current, ids = widget.exposure?.identifiers ?? const [];
    knownName = p.name.isNotEmpty ? p.name : ids.where((i) => i.kind == 'name').map((i) => i.label).where((l) => l.isNotEmpty).firstOrNull ?? '';
    knownEmail = p.email.isNotEmpty ? p.email
        : ids.where((i) => i.kind == 'email' && i.verified).map((i) => i.label).where((l) => l.isNotEmpty).firstOrNull ?? '';
    // a city and state is not an identifier on its own, so My exposure sends it back as typed ("Madison, AL")
    final cs = ids.where((i) => i.kind == 'city_state').map((i) => i.label).firstOrNull ?? '';
    state = p.state.isNotEmpty ? p.state : stateCode(cs);
    city.text = p.city.isNotEmpty ? p.city : cs.contains(',') ? cs.split(',').first.trim() : '';
  }

  @override
  void dispose() { name.dispose(); city.dispose(); email.dispose(); super.dispose(); }

  Future<void> _save() async {
    final n = name.text.trim(), e = email.text.trim(), c = city.text.trim();
    String? bad;
    if (n.isEmpty && knownName.isEmpty) { bad = 'Type your full name as the sites list it.'; }
    else if (n.isNotEmpty && (n.length < 2 || !n.contains(RegExp(r'[A-Za-z]')))) { bad = 'Type your full name as the sites list it.'; }
    else if (state.isEmpty) { bad = 'Pick the state you live in. It decides which privacy law the letters use.'; }
    else if (e.isEmpty && knownEmail.isEmpty) { bad = 'Type the email address the sites should reply to.'; }
    else if (e.isNotEmpty && validateIdentifier('email', e) != null) { bad = 'That does not look like an email address.'; }
    if (bad != null) { setState(() => error = bad); return; }
    setState(() { busy = true; error = null; });
    try {
      await widget.api.optoutSaveProfile({if (n.isNotEmpty) 'full_name': n, 'state': state, if (c.isNotEmpty) 'city': c, if (e.isNotEmpty) 'email_for_replies': e});
      name.clear(); email.clear();
      if (mounted) Navigator.pop(context, true);
    } catch (x) { if (mounted) setState(() { busy = false; error = x.toString(); }); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Padding(padding: EdgeInsets.only(bottom: MediaQuery.viewInsetsOf(context).bottom), child: SafeArea(child: ConstrainedBox(
      constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(context).height * .9),
      child: SingleChildScrollView(padding: const EdgeInsets.fromLTRB(Gap.xl, 0, Gap.xl, Gap.xl), child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Text('Opt me out', style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800)),
        const SizedBox(height: Gap.xs),
        Text('Guardian writes one removal letter for each site. These details go into the letters, which you send from your own email.',
            style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
        const SizedBox(height: Gap.l),
        TextField(key: const ValueKey('optout-name'), controller: name, textCapitalization: TextCapitalization.words, autofillHints: const [AutofillHints.name],
            decoration: InputDecoration(labelText: 'Your full name', helperText: knownName.isEmpty ? null : 'Leave blank to use $knownName')),
        const SizedBox(height: Gap.m),
        DropdownButtonFormField<String>(key: const ValueKey('optout-state'), initialValue: state.isEmpty ? null : state, isExpanded: true,
            decoration: const InputDecoration(labelText: 'Your state'),
            items: [for (final s in _usStates) DropdownMenuItem(value: s.$1, child: Text(s.$2))],
            onChanged: busy ? null : (v) => setState(() => state = v ?? '')),
        const SizedBox(height: Gap.m),
        TextField(key: const ValueKey('optout-city'), controller: city, textCapitalization: TextCapitalization.words, autofillHints: const [AutofillHints.addressCity],
            decoration: const InputDecoration(labelText: 'Your city (if you like)')),
        const SizedBox(height: Gap.m),
        TextField(key: const ValueKey('optout-email'), controller: email, keyboardType: TextInputType.emailAddress, autocorrect: false, autofillHints: const [AutofillHints.email],
            decoration: InputDecoration(labelText: 'Email for their replies', helperText: knownEmail.isEmpty ? 'Use the address you send the letters from.' : 'Leave blank to use $knownEmail')),
        if (error != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(error!, key: const ValueKey('optout-setup-error'), style: t.bodyMedium?.copyWith(color: cs.error))),
        const SizedBox(height: Gap.l),
        FilledButton.icon(key: const ValueKey('optout-setup-save'), onPressed: busy ? null : _save, icon: const Icon(Icons.edit_document), label: const Text('Write my letters')),
        const SizedBox(height: Gap.s),
        Text('Kept encrypted at home. Never sent to any site by Guardian: only you send the letters.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
      ])))));
  }
}

// ------------------------------------------------------------------ the queue screen
class OptoutScreen extends StatefulWidget {
  final Api api; final LinkOpener? opener;
  /// Opens the setup sheet by itself when there is no profile yet.
  final bool autoSetup;
  /// Tests hand in "now".
  final DateTime Function()? clock;
  const OptoutScreen({super.key, required this.api, this.opener, this.autoSetup = true, this.clock});
  @override
  State<OptoutScreen> createState() => _OptoutScreenState();
}

class _OptoutScreenState extends State<OptoutScreen> {
  OptoutProfile? profile; OptoutPlan? plan; ExposureView? exposure; String? err, profileErr;
  bool asked = false; final busy = <String>{}; final opened = <String>{}; Set<String> ticks = {};
  LinkOpener get _opener => widget.opener ?? openOutside;
  DateTime get now => (widget.clock ?? DateTime.now)();

  @override
  void initState() { super.initState(); _load(); NationwideTicks.load().then((v) { if (mounted) setState(() => ticks = v); }); }

  Future<void> _load() async {
    if (!widget.api.linked) { if (mounted) setState(() => err = 'This phone is not linked to Security Center.'); return; }
    ExposureView? ex;
    try { ex = ExposureView.fromMap(await widget.api.exposure()); } catch (_) {}
    OptoutProfile p; String? pErr;
    try { p = OptoutProfile.fromMap(await widget.api.optoutProfile()); } catch (e) { p = const OptoutProfile(); pErr = e.toString(); }
    OptoutPlan? pl; String? e2;
    if (p.isSet) {
      try { pl = OptoutPlan.fromMap(await widget.api.optoutPlan(), state: p.state); } catch (e) { e2 = e.toString(); }
    }
    if (!mounted) return;
    setState(() { exposure = ex ?? exposure; profile = p; profileErr = pErr; plan = pl; err = e2; });
    if (!p.isSet && pErr == null && widget.autoSetup && !asked) {
      asked = true;
      WidgetsBinding.instance.addPostFrameCallback((_) { if (mounted) _setup(); });
    }
  }

  Future<void> _setup() async {
    final ok = await showOptoutSetup(context, widget.api, current: profile, exposure: exposure);
    if (ok) { if (mounted) say(context, 'Your letters are ready.'); await _load(); }
  }

  Future<void> _mark(OptoutBroker b, String status, {String? said}) async {
    if (busy.contains(b.id)) return;
    setState(() => busy.add(b.id));
    try {
      await widget.api.optoutStatus(b.id, status);
      final p = plan;
      if (p != null && mounted) {
        setState(() => plan = OptoutPlan(brokers: [for (final x in p.brokers) x.id == b.id ? x.withStatus(status) : x], nationwide: p.nationwide, state: p.state));
      }
      if (said != null && mounted) say(context, said);
      unawaited(_load());      // the node works out the reply deadline
    } catch (e) { if (mounted) say(context, e.toString()); }
    if (mounted) setState(() => busy.remove(b.id));
  }

  Future<void> _mail(OptoutBroker b, MailDraft d) async {
    final ok = await _opener(d.uri);
    if (!mounted) return;
    if (!ok) { say(context, 'No mail app opened. Copy the letter instead and paste it into an email to ${d.to.isEmpty ? b.to : d.to}.'); return; }
    setState(() => opened.add(b.id));
  }

  Future<void> _copy(String text, String what) async {
    final ok = await ClipboardGuard.copy(text);
    if (mounted) say(context, ok ? '$what copied. It is wiped from the clipboard in a minute.' : 'Could not copy.');
  }

  Future<void> _go(Uri? u) async {
    if (u == null) return;
    if (!await _opener(u) && mounted) say(context, 'No browser could open the page.');
  }

  Future<void> _form(OptoutBroker b) async {
    final sent = await push<bool>(context, OptoutFormScreen(api: widget.api, broker: b, opener: widget.opener));
    if (sent == true) await _load();
  }

  Future<void> _flow() async {
    final p = plan;
    if (p == null || p.toSend.isEmpty) return;
    await push(context, OptoutSendFlow(api: widget.api, brokers: p.toSend, opener: widget.opener));
    await _load();
  }

  Future<void> _followup(OptoutBroker b) async {
    final sent = await showFollowupSheet(context, widget.api, b, opener: _opener);
    if (sent) await _load();
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final p = profile, x = plan;
    final children = <Widget>[];
    if (p == null && err == null) {
      children.addAll([Skeleton.card(lines: 3), const SizedBox(height: Gap.m), Skeleton.card()]);
    } else if (p == null || !p.isSet) {
      children.add(G2Card(key: const ValueKey('optout-intro'), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [IconTile(Icons.mark_email_unread_outlined, color: cs.primary), const SizedBox(width: Gap.m),
          Expanded(child: Text('Ask every data broker to delete you', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)))]),
        const SizedBox(height: Gap.m),
        Text('Guardian writes a removal letter for each people-search site, using your state\'s privacy law where there is one. '
            'You send each one from your own email with one tap. Some sites only take a web form: Guardian opens it and hands you each detail to paste. '
            'Then Guardian keeps track of who replied.', style: t.bodyMedium),
        if (profileErr != null) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text(profileErr!, style: t.bodySmall?.copyWith(color: cs.error))),
        const SizedBox(height: Gap.l),
        SizedBox(width: double.infinity, child: FilledButton.icon(key: const ValueKey('optout-start'), onPressed: _setup, icon: const Icon(Icons.edit_document), label: const Text('Start'))),
      ])));
    } else if (x == null) {
      children.add(G2Card(child: EmptyState(icon: Icons.cloud_off_outlined, title: "Couldn't load your removal requests", body: err, action: 'Try again', onAction: _load)));
    } else {
      final n = now;
      final total = x.brokers.length, removed = x.removed, sentN = x.waiting.length + x.toConfirm.length;
      // ---- progress
      children.add(G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(total == 0 ? 'No sites on the list yet' : 'Removed from $removed of $total site${total == 1 ? '' : 's'}', key: const ValueKey('optout-progress'),
            style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
        if (total > 0) Padding(padding: const EdgeInsets.symmetric(vertical: Gap.s), child: Bar(value: removed / total, color: Level.auto.accent)),
        Text([if (sentN > 0) '$sentN sent', if (x.overdue(n).isNotEmpty) '${x.overdue(n).length} overdue', if (x.toSend.length + x.toFill.length > 0) '${x.toSend.length + x.toFill.length} to do']
            .join(' · ').ifEmptyThen(total == 0 ? 'Guardian at home has not sent its list yet.' : 'All requests are on their way.'), style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
        const Divider(height: Gap.xl),
        Row(children: [
          Expanded(child: Text(p.words.isEmpty ? 'Your letter details' : p.words, key: const ValueKey('optout-profile'), style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
          TextButton(key: const ValueKey('optout-edit'), onPressed: _setup, child: const Text('Change')),
        ]),
      ])));

      // ---- confirm these (the mailbox catcher)
      if (x.toConfirm.isNotEmpty) {
        children.add(G2Section('Confirm these', trailing: _Count(x.toConfirm.length, Level.confirm)));
        for (final b in x.toConfirm) {
          children.add(_card(b, color: Level.confirm.wash(context), children: [
            Text(b.confirm != null ? '${b.name} emailed you a link to confirm the removal. Open it and follow its steps.'
                : 'Find the email from ${b.name} in your inbox and tap its confirmation link.', style: t.bodyMedium),
            const SizedBox(height: Gap.s),
            Wrap(spacing: Gap.s, runSpacing: Gap.xs, children: [
              if (b.confirm != null) FilledButton.tonalIcon(key: ValueKey('optout-confirm-open-${b.id}'), onPressed: () => _go(b.confirm),
                  icon: const Icon(Icons.open_in_new, size: 18), label: const Text('Open the confirmation')),
              FilledButton(key: ValueKey('optout-confirmed-${b.id}'), onPressed: busy.contains(b.id) ? null : () => _mark(b, 'confirmed', said: 'Marked as confirmed.'),
                  child: const Text('I confirmed it')),
            ]),
          ]));
        }
      }

      // ---- send these requests
      final send = x.toSend;
      if (send.isNotEmpty) {
        children.add(G2Section('Send these requests', trailing: _Count(send.length, Level.notify)));
        children.add(Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text('Each one opens your mail app with the letter ready. Press send there, then come back and tap Sent.', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
          const SizedBox(height: Gap.s),
          if (send.length > 1) FilledButton.icon(key: const ValueKey('optout-flow'), onPressed: _flow, icon: const Icon(Icons.forward_to_inbox), label: Text('Send them one by one (${send.length})')),
        ])));
        for (final b in send) {
          final didOpen = opened.contains(b.id);
          children.add(_card(b, children: [
            if (b.to.isNotEmpty || b.drafts.first.to.isNotEmpty) Text('To ${b.to.isNotEmpty ? b.to : b.drafts.first.to}', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
            if (b.law.isNotEmpty) Text(b.law, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
            const SizedBox(height: Gap.s),
            Wrap(spacing: Gap.s, runSpacing: Gap.xs, children: [
              for (var i = 0; i < b.drafts.length; i++) FilledButton.tonalIcon(key: ValueKey('optout-mail-${b.id}-$i'), onPressed: () => _mail(b, b.drafts[i]),
                  icon: const Icon(Icons.mail_outline, size: 18), label: Text(b.drafts.length == 1 ? 'Open the letter' : 'Letter ${i + 1} of ${b.drafts.length}'),
                  style: FilledButton.styleFrom(minimumSize: const Size(0, 42))),
              _btn(didOpen ? _Look.filled : _Look.outlined, key: ValueKey('optout-sent-${b.id}'),
                  onPressed: busy.contains(b.id) ? null : () => _mark(b, 'sent', said: 'Sent. Guardian watches for their reply.'),
                  icon: const Icon(Icons.check, size: 18), label: const Text('Sent')),
            ]),
            _LetterPeek(draft: b.drafts.first, onCopy: (s) => _copy(s, 'The letter')),
            if (b.method == 'both' && b.form != null) Align(alignment: Alignment.centerLeft, child: TextButton(key: ValueKey('optout-or-form-${b.id}'),
                onPressed: () => _form(b), child: const Text('Or use their web form instead'))),
          ]));
        }
      }

      // ---- fill these forms
      final fill = x.toFill;
      if (fill.isNotEmpty) {
        children.add(G2Section('Fill these forms', trailing: _Count(fill.length, Level.notify)));
        children.add(Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: Text('These sites only take a web form. Guardian opens it and hands you each detail to paste, one at a time. '
            'You do the puzzles and the clicks.', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))));
        for (final b in fill) {
          children.add(_card(b, onTap: () => _form(b), children: [
            if (b.requires.isNotEmpty) Padding(padding: const EdgeInsets.only(bottom: Gap.s), child: _RequiresChips(b.requires)),
            FilledButton.tonalIcon(key: ValueKey('optout-form-${b.id}'), onPressed: () => _form(b), icon: const Icon(Icons.checklist, size: 18),
                label: const Text('Open the form and checklist'), style: FilledButton.styleFrom(minimumSize: const Size(0, 42))),
          ]));
        }
      }

      // ---- waiting on a reply
      final wait = x.waiting..sort((a, b) => (a.daysLeft(n) ?? 9999) - (b.daysLeft(n) ?? 9999));
      if (wait.isNotEmpty) {
        children.add(G2Section('Waiting on a reply', trailing: _Count(wait.length, Level.notify)));
        for (final b in wait) {
          final late = b.overdue(n);
          children.add(_card(b, color: late ? Level.confirm.wash(context) : null, children: [
            Text(b.waitingWords(n), key: ValueKey('optout-wait-${b.id}'), style: t.bodyMedium?.copyWith(fontWeight: late ? FontWeight.w700 : null)),
            const SizedBox(height: Gap.s),
            if (late) Padding(padding: const EdgeInsets.only(bottom: Gap.s), child: FilledButton.icon(key: ValueKey('optout-followup-${b.id}'), onPressed: () => _followup(b),
                icon: const Icon(Icons.reply_all, size: 18), label: const Text('Send the follow-up letter'))),
            Wrap(spacing: Gap.xs, runSpacing: 0, children: [
              for (final s in const [('confirmed', 'They confirmed'), ('gone', "I checked: it's gone"), ('refused', 'They said no')])
                ActionChip(key: ValueKey('optout-${b.id}-${s.$1}'), label: Text(s.$2), visualDensity: VisualDensity.compact,
                    onPressed: busy.contains(b.id) ? null : () => _mark(b, s.$1, said: s.$1 == 'refused' ? 'Noted. You can send the follow-up letter or ask your state attorney general for help.' : 'Well done.')),
            ]),
          ]));
        }
      }

      // ---- nationwide opt-outs
      if (x.nationwide.isNotEmpty) {
        children.add(const G2Section('Nationwide opt-outs'));
        children.add(Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: Text('One request each that reaches many companies at once. Open the page and follow the steps; '
            'tick it when done (the tick stays on this phone).', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))));
        for (final o in x.nationwide) {
          final done = ticks.contains(o.id);
          children.add(Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(key: ValueKey('optout-nationwide-${o.id}'), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [
              Expanded(child: Text(o.name, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800, decoration: done ? TextDecoration.lineThrough : null))),
              Checkbox(key: ValueKey('optout-nationwide-tick-${o.id}'), value: done, onChanged: (v) {
                setState(() => v == true ? ticks.add(o.id) : ticks.remove(o.id));
                NationwideTicks.save(ticks);
              }),
            ]),
            if (o.note.isNotEmpty) Text(o.note, style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
            for (var i = 0; i < o.steps.length; i++) Padding(padding: const EdgeInsets.only(top: 4), child: Text('${i + 1}. ${o.steps[i]}', style: t.bodyMedium)),
            if (o.url != null || o.links.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Wrap(spacing: Gap.s, runSpacing: Gap.xs, children: [
              if (o.url != null) FilledButton.tonalIcon(onPressed: () => _go(o.url), icon: const Icon(Icons.open_in_new, size: 18), label: const Text('Open the page'),
                  style: FilledButton.styleFrom(minimumSize: const Size(0, 42))),
              for (final l in o.links) OutlinedButton.icon(onPressed: () => _go(l.uri), icon: const Icon(Icons.open_in_new, size: 18), label: Text(l.label)),
            ])),
          ]))));
        }
      }

      // ---- finished
      final fin = x.finished;
      if (fin.isNotEmpty) {
        children.add(G2Card(padding: EdgeInsets.zero, child: ExpansionTile(key: const ValueKey('optout-finished'), shape: const Border(), collapsedShape: const Border(),
          leading: Icon(Icons.task_alt, color: Level.auto.ink(context)),
          title: Text('Finished ($removed removed${fin.length > removed ? ', ${fin.length - removed} said no' : ''})', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
          children: [for (final b in fin) ListTile(title: Text(b.name), subtitle: Text(kOptoutStatusWords[b.status] ?? b.status),
              trailing: b.status == 'refused' ? TextButton(onPressed: () => _followup(b), child: const Text('Follow-up letter')) : null)])));
      }
      if (total > 0 && send.isEmpty && fill.isEmpty && x.toConfirm.isEmpty && wait.isEmpty && fin.length == total) {
        children.add(Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text('Every site has answered. Listings can come back, so check the people-search sites again in a few months.',
            style: t.bodyMedium)));
      }
      children.add(Padding(padding: const EdgeInsets.only(top: Gap.l), child: Text(
          'Guardian never sends these letters for you and never fills in a form: you send each one from your own email, so replies come straight to you. '
          'Anything you copy here is wiped from the clipboard after a minute.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))));
    }
    return Scaffold(appBar: AppBar(title: const Text('Opt me out')), body: PageBody(onRefresh: _load, maxWidth: 760, children: children));
  }

  Widget _card(OptoutBroker b, {required List<Widget> children, Color? color, VoidCallback? onTap}) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(key: ValueKey('optout-${b.id}'), color: color, onTap: onTap,
        padding: const EdgeInsets.fromLTRB(Gap.l, Gap.m, Gap.l, Gap.m), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Expanded(child: Text(b.name, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800))),
        if (b.typicalDays != null && b.isTodo) Text('usually ${b.typicalDays} days', style: t.labelSmall?.copyWith(color: cs.onSurfaceVariant)),
      ]),
      const SizedBox(height: 2),
      ...children,
    ])));
  }
}

class _Count extends StatelessWidget {
  final int n; final Level level;
  const _Count(this.n, this.level);
  @override
  Widget build(BuildContext context) => Container(padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(color: level.accent.withValues(alpha: .15), borderRadius: BorderRadius.circular(999)),
      child: Text('$n', style: TextStyle(color: level.ink(context), fontWeight: FontWeight.w800)));
}

class _RequiresChips extends StatelessWidget {
  final List<String> requires;
  const _RequiresChips(this.requires);
  @override
  Widget build(BuildContext context) => Wrap(spacing: Gap.xs, runSpacing: Gap.xs, children: [
    for (final r in requires) Chip(avatar: Icon(requireWords(r).$2, size: 16), label: Text(requireWords(r).$1), visualDensity: VisualDensity.compact, side: BorderSide.none),
  ]);
}

/// The letter itself, folded away, with a copy button for mail apps that drop a long body.
class _LetterPeek extends StatelessWidget {
  final MailDraft draft; final void Function(String text) onCopy;
  const _LetterPeek({required this.draft, required this.onCopy});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final text = draft.text, subject = draft.subject.isNotEmpty ? draft.subject : mailSubject(draft.uri);
    if (text.isEmpty) return const SizedBox.shrink();
    return Theme(data: Theme.of(context).copyWith(dividerColor: Colors.transparent), child: ExpansionTile(tilePadding: EdgeInsets.zero,
        title: Text('Read the letter', style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w700)),
        childrenPadding: const EdgeInsets.only(bottom: Gap.s), expandedCrossAxisAlignment: CrossAxisAlignment.start, children: [
      if (subject.isNotEmpty) Text(subject, style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w700)),
      const SizedBox(height: Gap.xs),
      SelectableText(text, style: t.bodyMedium),
      Align(alignment: Alignment.centerLeft, child: TextButton.icon(onPressed: () => onCopy(text), icon: const Icon(Icons.copy, size: 18), label: const Text('Copy the letter'))),
    ]));
  }
}

extension on String { String ifEmptyThen(String other) => isEmpty ? other : this; }

enum _Look { filled, tonal, outlined, text }
Widget _btn(_Look look, {Key? key, required VoidCallback? onPressed, required Widget icon, required Widget label}) => switch (look) {
  _Look.filled => FilledButton.icon(key: key, onPressed: onPressed, icon: icon, label: label),
  _Look.tonal => FilledButton.tonalIcon(key: key, onPressed: onPressed, icon: icon, label: label),
  _Look.outlined => OutlinedButton.icon(key: key, onPressed: onPressed, icon: icon, label: label),
  _Look.text => TextButton.icon(key: key, onPressed: onPressed, icon: icon, label: label),
};

// ------------------------------------------------------------------ "next": send them one by one
class OptoutSendFlow extends StatefulWidget {
  final Api api; final List<OptoutBroker> brokers; final LinkOpener? opener;
  const OptoutSendFlow({super.key, required this.api, required this.brokers, this.opener});
  @override
  State<OptoutSendFlow> createState() => _OptoutSendFlowState();
}

class _OptoutSendFlowState extends State<OptoutSendFlow> {
  int i = 0, sent = 0, part = 0; bool opened = false, busy = false;
  LinkOpener get _opener => widget.opener ?? openOutside;

  Future<void> _open(OptoutBroker b) async {
    final d = b.drafts[part.clamp(0, b.drafts.length - 1)];
    final ok = await _opener(d.uri);
    if (!mounted) return;
    if (!ok) { say(context, 'No mail app opened. Copy the letter instead.'); return; }
    setState(() { opened = true; if (part < b.drafts.length - 1) part++; });
  }

  Future<void> _sent(OptoutBroker b) async {
    setState(() => busy = true);
    try {
      await widget.api.optoutStatus(b.id, 'sent');
      sent++;
      _next();
    } catch (e) { if (mounted) say(context, e.toString()); }
    if (mounted) setState(() => busy = false);
  }

  void _next() => setState(() { i++; part = 0; opened = false; });

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final list = widget.brokers;
    if (i >= list.length) {
      return Scaffold(appBar: AppBar(title: const Text('Send the requests')), body: PageBody(maxWidth: 640, children: [
        G2Card(key: const ValueKey('optout-flow-done'), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(Icons.mark_email_read_outlined, color: Level.auto.ink(context), size: 36),
          const SizedBox(height: Gap.s),
          Text(sent == 0 ? 'Nothing sent this time' : '$sent request${sent == 1 ? '' : 's'} sent', style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800)),
          const SizedBox(height: Gap.xs),
          Text(sent == 0 ? 'They stay on your list for later.' : 'Guardian keeps track of the replies and tells you if a site misses its deadline.', style: t.bodyMedium),
          const SizedBox(height: Gap.l),
          FilledButton(key: const ValueKey('optout-flow-back'), onPressed: () => Navigator.pop(context), child: const Text('Back to the list')),
        ])),
      ]));
    }
    final b = list[i];
    final d = b.drafts[part.clamp(0, b.drafts.length - 1)];
    return Scaffold(appBar: AppBar(title: Text('Request ${i + 1} of ${list.length}')), body: PageBody(maxWidth: 640, children: [
      Bar(value: i / list.length, color: Level.auto.accent, height: 8),
      const SizedBox(height: Gap.l),
      G2Card(key: ValueKey('optout-flow-${b.id}'), child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Text(b.name, style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800)),
        if ((d.to.isNotEmpty ? d.to : b.to).isNotEmpty) Text('To ${d.to.isNotEmpty ? d.to : b.to}', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
        if (b.drafts.length > 1) Text('This letter is in ${b.drafts.length} parts. Send each one.', style: t.bodyMedium),
        const SizedBox(height: Gap.l),
        FilledButton.icon(key: const ValueKey('optout-flow-open'), onPressed: () => _open(b), icon: const Icon(Icons.mail_outline),
            label: Text(b.drafts.length > 1 ? 'Open letter ${part + 1} of ${b.drafts.length} in my mail app' : opened ? 'Open it again' : 'Open it in my mail app')),
        const SizedBox(height: Gap.s),
        _btn(opened ? _Look.filled : _Look.outlined, key: const ValueKey('optout-flow-sent'), onPressed: busy ? null : () => _sent(b),
            icon: const Icon(Icons.check), label: const Text('Sent. Next one')),
        TextButton(key: const ValueKey('optout-flow-skip'), onPressed: busy ? null : _next, child: const Text('Skip for now')),
        _LetterPeek(draft: d, onCopy: (s) async {
          final ok = await ClipboardGuard.copy(s);
          if (context.mounted) say(context, ok ? 'The letter is copied. It is wiped from the clipboard in a minute.' : 'Could not copy.');
        }),
      ])),
      const SizedBox(height: Gap.m),
      Text('Press send in your mail app, then come back here. Guardian never sends mail for you.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
    ]));
  }
}

// ------------------------------------------------------------------ the guided form
class OptoutFormScreen extends StatefulWidget {
  final Api api; final OptoutBroker broker; final LinkOpener? opener;
  const OptoutFormScreen({super.key, required this.api, required this.broker, this.opener});
  @override
  State<OptoutFormScreen> createState() => _OptoutFormScreenState();
}

class _OptoutFormScreenState extends State<OptoutFormScreen> {
  final copied = <int>{}; bool busy = false, openedForm = false;

  List<ChecklistItem> get items {
    final b = widget.broker;
    if (b.checklist.isNotEmpty) return b.checklist;
    return [
      const ChecklistItem('Open the form with the button above.'),
      for (final s in b.steps) ChecklistItem(s),
      if (b.steps.isEmpty) const ChecklistItem('Fill in your details as the form asks.'),
      if (b.requires.contains('captcha')) const ChecklistItem('Solve the puzzle that proves you are a person.'),
      const ChecklistItem('Submit the form yourself.'),
      if (b.requires.contains('email_confirm')) const ChecklistItem('Open the email they send you and tap its link.'),
    ];
  }

  Future<void> _copy(int i, ChecklistItem it) async {
    final ok = await ClipboardGuard.copy(it.value);
    if (!mounted) return;
    setState(() { if (ok) copied.add(i); });
    say(context, ok ? 'Copied. Paste it into the form. It is wiped from the clipboard in a minute.' : 'Could not copy.');
  }

  Future<void> _open() async {
    final u = widget.broker.form;
    if (u == null) return;
    final ok = await (widget.opener ?? openOutside)(u);
    if (!mounted) return;
    if (!ok) { say(context, 'No browser could open the form.'); return; }
    setState(() => openedForm = true);
  }

  Future<void> _sent() async {
    setState(() => busy = true);
    try {
      // a site that emails a confirmation link waits for the member's click before it removes anything
      await widget.api.optoutStatus(widget.broker.id, widget.broker.requires.contains('email_confirm') ? 'awaiting_confirmation' : 'sent');
      if (mounted) Navigator.pop(context, true);
    } catch (e) { if (mounted) { setState(() => busy = false); say(context, e.toString()); } }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final b = widget.broker, list = items;
    final next = [for (var i = 0; i < list.length; i++) if (list[i].copyable && !copied.contains(i)) i].firstOrNull;
    return Scaffold(appBar: AppBar(title: Text(b.name)), body: PageBody(maxWidth: 680, children: [
      Text('${b.name} only takes removal requests on its own web form. Guardian opens it for you and hands you each detail to paste, one at a time. '
          'You fill it in and press its button yourself.', style: t.bodyLarge?.copyWith(color: cs.onSurfaceVariant)),
      const SizedBox(height: Gap.l),
      if (b.form != null) FilledButton.icon(key: const ValueKey('optout-form-open'), onPressed: _open, icon: const Icon(Icons.open_in_new),
          label: Text(openedForm ? 'Open the form again' : 'Open the form')),
      if (b.requires.isNotEmpty) ...[
        const G2Section('What the site will ask of you'),
        G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
          for (final r in b.requires) G2Row(dense: true, leading: Icon(requireWords(r).$2, color: cs.primary), title: requireWords(r).$1),
        ])),
      ],
      const G2Section('Step by step'),
      G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.m, vertical: Gap.s), child: Column(children: [
        for (var i = 0; i < list.length; i++) Padding(padding: const EdgeInsets.symmetric(vertical: 6), child: Row(children: [
          CircleAvatar(radius: 14, backgroundColor: copied.contains(i) ? Level.auto.accent : i == next ? cs.primary : cs.surfaceContainerHighest,
              child: copied.contains(i) ? const Icon(Icons.check, size: 16, color: Colors.white)
                  : Text('${i + 1}', style: TextStyle(fontWeight: FontWeight.w800, color: i == next ? cs.onPrimary : cs.onSurfaceVariant))),
          const SizedBox(width: Gap.m),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(list[i].label, style: t.bodyLarge?.copyWith(fontWeight: i == next ? FontWeight.w700 : null)),
            if (list[i].preview.isNotEmpty) Text(list[i].preview, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          ])),
          if (list[i].copyable) _btn(i == next ? _Look.tonal : _Look.text, key: ValueKey('optout-copy-$i'), onPressed: () => _copy(i, list[i]),
              icon: Icon(copied.contains(i) ? Icons.done_all : Icons.copy, size: 18), label: Text(copied.contains(i) ? 'Again' : 'Copy')),
        ])),
      ])),
      const SizedBox(height: Gap.l),
      FilledButton.icon(key: const ValueKey('optout-form-sent'), onPressed: busy ? null : _sent, icon: const Icon(Icons.check), label: const Text('I sent the form')),
      const SizedBox(height: Gap.s),
      Text('Guardian never fills in or submits a form for you, and never solves its puzzles. What you copy is wiped from the clipboard after a minute.',
          style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
    ]));
  }
}

// ------------------------------------------------------------------ the follow-up letter
/// The follow-up letter for a site that missed its deadline: open it in the mail app, copy it, then "Sent". True when sent.
Future<bool> showFollowupSheet(BuildContext context, Api api, OptoutBroker b, {LinkOpener? opener}) async {
  Map<String, dynamic> r;
  try { r = await api.optoutFollowup(b.id); } catch (e) { if (context.mounted) say(context, e.toString()); return false; }
  if (!context.mounted) return false;
  final m = mapOf(r['followup']).isNotEmpty ? mapOf(r['followup']) : mapOf(r['letter']).isNotEmpty ? mapOf(r['letter']) : r;
  final drafts = draftsOf({...m, if (str(m['to']).isEmpty && b.to.isNotEmpty) 'to': b.to});
  if (drafts.isEmpty) { say(context, str(m['message']).isEmpty ? 'The follow-up letter is not ready yet.' : str(m['message'])); return false; }
  var sent = false;
  final open = opener ?? openOutside;
  await showModalBottomSheet<void>(context: context, isScrollControlled: true, showDragHandle: true, builder: (c) {
    final t = Theme.of(c).textTheme; final cs = Theme.of(c).colorScheme;
    var busy = false;
    return StatefulBuilder(builder: (c, setS) => SafeArea(child: ConstrainedBox(constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(c).height * .88), child: SingleChildScrollView(
      padding: const EdgeInsets.fromLTRB(Gap.xl, 0, Gap.xl, Gap.xl),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Text('Follow-up to ${b.name}', style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800)),
        const SizedBox(height: Gap.xs),
        Text('Their time to answer has passed. This letter reminds them of your request and asks again. Send it from the same email.',
            style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
        const SizedBox(height: Gap.l),
        for (var i = 0; i < drafts.length; i++) Padding(padding: const EdgeInsets.only(bottom: Gap.s), child: FilledButton.tonalIcon(key: ValueKey('optout-followup-mail-$i'),
            onPressed: () async { if (!await open(drafts[i].uri) && c.mounted) say(c, 'No mail app opened. Copy the letter instead.'); },
            icon: const Icon(Icons.mail_outline), label: Text(drafts.length == 1 ? 'Open it in my mail app' : 'Letter ${i + 1} of ${drafts.length}'))),
        FilledButton.icon(key: const ValueKey('optout-followup-sent'), icon: const Icon(Icons.check), onPressed: busy ? null : () async {
          setS(() => busy = true);
          try {
            await api.optoutStatus(b.id, 'sent');
            sent = true;
            if (c.mounted) Navigator.pop(c);
            if (context.mounted) say(context, 'Follow-up sent. Guardian starts a new deadline.');
          } catch (e) { setS(() => busy = false); if (context.mounted) say(context, e.toString()); }
        }, label: const Text('Sent')),
        _LetterPeek(draft: drafts.first, onCopy: (s) async {
          final ok = await ClipboardGuard.copy(s);
          if (c.mounted) say(c, ok ? 'The letter is copied. It is wiped from the clipboard in a minute.' : 'Could not copy.');
        }),
      ])))));
  });
  return sent;
}

// ------------------------------------------------------------------ entry points
/// The "Opt me out" button on My exposure.
class OptoutEntryCard extends StatelessWidget {
  final VoidCallback onTap;
  const OptoutEntryCard({super.key, required this.onTap});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return G2Card(key: const ValueKey('optout-entry'), onTap: onTap, color: cs.primaryContainer, child: Row(children: [
      Icon(Icons.mark_email_unread_outlined, color: cs.onPrimaryContainer, size: 30), const SizedBox(width: Gap.m),
      Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('Opt me out', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800, color: cs.onPrimaryContainer)),
        Text('Guardian writes the removal letters to every data broker. You send them from your own email.',
            style: t.bodyMedium?.copyWith(color: cs.onPrimaryContainer)),
      ])),
      Icon(Icons.chevron_right, color: cs.onPrimaryContainer),
    ]));
  }
}

/// Today: a card while removal requests are waiting on the member (letters to send, forms, confirmations, follow-ups).
class OptoutTodayCard extends StatefulWidget {
  final Api api; final VoidCallback onOpen; final DateTime? stamp;
  /// Tests hand in a plan instead of asking the node.
  final OptoutPlan? plan;
  const OptoutTodayCard({super.key, required this.api, required this.onOpen, this.stamp, this.plan});
  @override
  State<OptoutTodayCard> createState() => _OptoutTodayCardState();
}

class _OptoutTodayCardState extends State<OptoutTodayCard> {
  OptoutPlan? plan;
  @override
  void initState() { super.initState(); plan = widget.plan; if (plan == null) _load(); }
  @override
  void didUpdateWidget(OptoutTodayCard old) { super.didUpdateWidget(old); if (old.stamp != widget.stamp && widget.plan == null) _load(); }
  Future<void> _load() async {
    if (!widget.api.linked) return;
    try {
      final p = OptoutProfile.fromMap(await widget.api.optoutProfile());
      if (!p.isSet) return;                      // nothing asked yet: no card
      final pl = OptoutPlan.fromMap(await widget.api.optoutPlan(), state: p.state);
      if (mounted) setState(() => plan = pl);
    } catch (_) {}
  }

  @override
  Widget build(BuildContext context) {
    final x = plan;
    final now = DateTime.now();
    if (x == null || x.waitingOnMember(now) == 0) return const SizedBox.shrink();
    final t = Theme.of(context).textTheme;
    final n = x.waitingOnMember(now), conf = x.toConfirm, late = x.overdue(now);
    final title = conf.length == 1 ? 'Confirm your ${conf.first.name} removal'
        : conf.length > 1 ? 'Confirm ${conf.length} removals'
        : late.isNotEmpty && x.toSend.isEmpty && x.toFill.isEmpty ? '${late.length} site${late.length == 1 ? '' : 's'} missed the deadline'
        : '$n removal request${n == 1 ? ' is' : 's are'} waiting on you';
    final body = conf.isNotEmpty ? 'Tap the link in their email so they can remove you.'
        : late.isNotEmpty && x.toSend.isEmpty && x.toFill.isEmpty ? 'Guardian has the follow-up letter ready.'
        : 'Guardian wrote the letters. Send them from your own email, one tap each.';
    return Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(key: const ValueKey('optout-today'), color: Level.confirm.wash(context),
        border: Level.confirm.accent.withValues(alpha: .5), onTap: widget.onOpen, child: Row(children: [
      Icon(Icons.mark_email_unread_outlined, color: Level.confirm.ink(context), size: 30), const SizedBox(width: Gap.m),
      Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(title, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
        Text(body, style: t.bodyMedium),
        if (x.brokers.isNotEmpty) Text('Removed from ${x.removed} of ${x.brokers.length} sites so far.', style: t.bodySmall),
      ])),
      const Icon(Icons.chevron_right),
    ])));
  }
}
