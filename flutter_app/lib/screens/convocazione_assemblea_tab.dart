import 'dart:typed_data';
import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:intl/intl.dart';
import '../models/models.dart';
import '../services/api_service.dart';
import '../utils/file_download_helper.dart';

class ConvocazioneAssembleaTab extends StatefulWidget {
  const ConvocazioneAssembleaTab({super.key});

  @override
  State<ConvocazioneAssembleaTab> createState() => _ConvocazioneAssembleaTabState();
}

class _ConvocazioneAssembleaTabState extends State<ConvocazioneAssembleaTab> {
  final ApiService _api = ApiService();
  final _formKey = GlobalKey<FormState>();

  static const String _defaultBodyTemplate = '''Gentile Socio/a,

con la presente è convocata l'Assemblea {tipo_assemblea} dei Soci dell'associazione {nome_asd} ("{titolo}"), che si terrà presso {luogo} ({indirizzo}) in:
- Prima convocazione: il giorno {data_assemblea} alle ore {ora_prima}
- Seconda convocazione: il giorno {data_assemblea} alle ore {ora_seconda}

Ordine del Giorno:
{ordine_del_giorno}

{note}
Cordiali saluti,
Il Consiglio Direttivo
{nome_asd}''';

  // Sub-vista: 0 = Nuova Convocazione, 1 = Storico Convocazioni
  int _subViewIndex = 0;

  bool _loadingInitial = true;
  bool _sending = false;
  bool _loadingStorico = false;

  // Dati assemblea
  final _titoloCtl = TextEditingController(text: 'Assemblea Ordinaria dei Soci');
  String _tipoAssemblea = 'ORDINARIA';
  DateTime _dataAssemblea = DateTime.now().add(const Duration(days: 15));
  final _dataAssembleaCtl = TextEditingController();
  final _oraPrimaCtl = TextEditingController(text: '19:00');
  final _oraSecondaCtl = TextEditingController(text: '20:00');
  final _luogoCtl = TextEditingController();
  final _indirizzoCtl = TextEditingController();
  final _odgCtl = TextEditingController(
    text: '1. Approvazione del rendiconto economico-finanziario\n2. Programmazione attività sociali\n3. Varie ed eventuali',
  );
  final _noteCtl = TextEditingController();

  // Configurazione email
  final _emailMittenteCtl = TextEditingController();
  final _nomeMittenteCtl = TextEditingController(text: 'TantoTango ASD');
  final _emailTecnicaToCtl = TextEditingController();
  final _oggettoCtl = TextEditingController();
  final _corpoCtl = TextEditingController(text: _defaultBodyTemplate);
  bool _oggettoModificatoManualmente = false;

  // Destinatari attivi
  int _totaleSociAttivi = 0;
  int _conEmailCount = 0;
  int _senzaEmailCount = 0;
  List<Map<String, dynamic>> _destinatariAttivi = [];
  List<Map<String, dynamic>> _sociSenzaEmail = [];

  // Allegati locali: [{'name': String, 'bytes': Uint8List, 'size': int}]
  final List<Map<String, dynamic>> _allegati = [];

  // Storico
  List<ConvocazioneAssemblea> _storico = [];

  // Info SMTP
  bool _smtpConfigured = false;
  String _smtpHost = '';

  @override
  void initState() {
    super.initState();
    _dataAssembleaCtl.text = DateFormat('dd/MM/yyyy').format(_dataAssemblea);
    _updateDefaultSubject();
    _loadInitialData();
  }

  @override
  void dispose() {
    _titoloCtl.dispose();
    _dataAssembleaCtl.dispose();
    _oraPrimaCtl.dispose();
    _oraSecondaCtl.dispose();
    _luogoCtl.dispose();
    _indirizzoCtl.dispose();
    _odgCtl.dispose();
    _noteCtl.dispose();
    _emailMittenteCtl.dispose();
    _nomeMittenteCtl.dispose();
    _emailTecnicaToCtl.dispose();
    _oggettoCtl.dispose();
    _corpoCtl.dispose();
    super.dispose();
  }

  void _updateDefaultSubject() {
    if (_oggettoModificatoManualmente) return;
    final tipoLabel = _tipoAssemblea == 'STRAORDINARIA' ? 'Straordinaria' : 'Ordinaria';
    final dataStr = _dataAssembleaCtl.text.trim();
    _oggettoCtl.text = 'Convocazione Assemblea $tipoLabel dei Soci - $dataStr';
  }

  Future<void> _loadInitialData() async {
    setState(() => _loadingInitial = true);
    try {
      final results = await Future.wait([
        _api.getConfigurazioneASD(),
        _api.getConvocazioneSmtpConfig(),
        _api.getDestinatariSociAttivi(),
        _api.getConvocazioniAssemblea(),
      ]);

      final asd = results[0] as ConfigurazioneASD?;
      final smtp = results[1] as Map<String, dynamic>;
      final dest = results[2] as Map<String, dynamic>;
      final storico = results[3] as List<ConvocazioneAssemblea>;

      if (!mounted) return;
      setState(() {
        if (asd != null) {
          if (asd.nome.trim().isNotEmpty) {
            _nomeMittenteCtl.text = asd.nome.trim();
          }
          if (asd.sedeOperativa.trim().isNotEmpty && _luogoCtl.text.trim().isEmpty) {
            _luogoCtl.text = 'Sede ${asd.nome.trim().isNotEmpty ? asd.nome.trim() : "Associazione"}';
            _indirizzoCtl.text = asd.sedeOperativa.trim();
          } else if (asd.sedeLegale.trim().isNotEmpty && _indirizzoCtl.text.trim().isEmpty) {
            _indirizzoCtl.text = asd.sedeLegale.trim();
          }
        }
        final defEmail = (smtp['email_mittente_default'] ?? '').toString().trim();
        if (defEmail.isNotEmpty && _emailMittenteCtl.text.trim().isEmpty) {
          _emailMittenteCtl.text = defEmail;
        }
        _emailTecnicaToCtl.text = (smtp['email_tecnica_destinatario'] ?? '').toString().trim();
        _smtpHost = (smtp['smtp_host'] ?? '').toString().trim();
        _smtpConfigured = _smtpHost.isNotEmpty;

        _totaleSociAttivi = (dest['totale_soci_attivi'] as int?) ?? 0;
        _conEmailCount = (dest['con_email_count'] as int?) ?? 0;
        _senzaEmailCount = (dest['senza_email_count'] as int?) ?? 0;
        _destinatariAttivi = List<Map<String, dynamic>>.from(
          ((dest['destinatari'] as List?) ?? const []).map((e) => Map<String, dynamic>.from(e as Map)),
        );
        _sociSenzaEmail = List<Map<String, dynamic>>.from(
          ((dest['soci_senza_email'] as List?) ?? const []).map((e) => Map<String, dynamic>.from(e as Map)),
        );
        _storico = storico;
        _loadingInitial = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() => _loadingInitial = false);
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Errore caricamento dati convocazione: $e'), backgroundColor: Colors.red),
      );
    }
  }

  Future<void> _refreshStorico() async {
    setState(() => _loadingStorico = true);
    try {
      final list = await _api.getConvocazioniAssemblea();
      if (!mounted) return;
      setState(() {
        _storico = list;
        _loadingStorico = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() => _loadingStorico = false);
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Errore aggiornamento storico: $e'), backgroundColor: Colors.red),
      );
    }
  }

  String _renderBodyTemplate() {
    final tipoLabel = _tipoAssemblea == 'STRAORDINARIA' ? 'Straordinaria' : 'Ordinaria';
    final noteRaw = _noteCtl.text.trim();
    final noteRendered = noteRaw.isNotEmpty ? 'Note aggiuntive:\n$noteRaw\n' : '';
    return _corpoCtl.text
        .replaceAll('{tipo_assemblea}', tipoLabel)
        .replaceAll('{titolo}', _titoloCtl.text.trim())
        .replaceAll('{nome_asd}', _nomeMittenteCtl.text.trim())
        .replaceAll('{data_assemblea}', _dataAssembleaCtl.text.trim())
        .replaceAll('{ora_prima}', _oraPrimaCtl.text.trim())
        .replaceAll('{ora_seconda}', _oraSecondaCtl.text.trim())
        .replaceAll('{luogo}', _luogoCtl.text.trim())
        .replaceAll('{indirizzo}', _indirizzoCtl.text.trim())
        .replaceAll('{ordine_del_giorno}', _odgCtl.text.trim())
        .replaceAll('{note}', noteRendered);
  }

  Future<void> _pickDate() async {
    final picked = await showDatePicker(
      context: context,
      initialDate: _dataAssemblea,
      firstDate: DateTime(2020),
      lastDate: DateTime(2040),
    );
    if (picked != null) {
      setState(() {
        _dataAssemblea = picked;
        _dataAssembleaCtl.text = DateFormat('dd/MM/yyyy').format(picked);
        _updateDefaultSubject();
      });
    }
  }

  Future<void> _pickAttachment() async {
    try {
      final file = await FilePicker.pickFile(
        type: FileType.custom,
        allowedExtensions: ['pdf', 'doc', 'docx', 'jpg', 'jpeg', 'png', 'xlsx', 'txt'],
      );
      if (file != null) {
        final bytes = await file.readAsBytes();
        setState(() {
          _allegati.add({
            'name': file.name,
            'bytes': bytes,
            'size': bytes.length,
          });
        });
      }
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Errore selezione allegato: $e'), backgroundColor: Colors.red),
      );
    }
  }

  void _showPreviewDialog() {
    final renderedBody = _renderBodyTemplate();
    final toAddr = _emailTecnicaToCtl.text.trim().isNotEmpty
        ? _emailTecnicaToCtl.text.trim()
        : _emailMittenteCtl.text.trim();

    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Row(
          children: [
            Icon(Icons.visibility_outlined, color: Color(0xFF8B2529)),
            SizedBox(width: 8),
            Text('Anteprima Email Convocazione'),
          ],
        ),
        content: SizedBox(
          width: 650,
          child: SingleChildScrollView(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                _previewHeaderRow('Da:', '${_nomeMittenteCtl.text.trim()} <${_emailMittenteCtl.text.trim()}>'),
                _previewHeaderRow('A (Privacy):', toAddr.isNotEmpty ? toAddr : '(mittente)'),
                _previewHeaderRow('CCN / BCC:', '$_conEmailCount soci attivi (indirizzi nascosti tra loro)'),
                _previewHeaderRow('Oggetto:', _oggettoCtl.text.trim()),
                if (_allegati.isNotEmpty)
                  _previewHeaderRow(
                    'Allegati:',
                    _allegati.map((a) => '${a['name']} (${((a['size'] as int) / 1024).toStringAsFixed(1)} KB)').join(', '),
                  ),
                const Divider(height: 20),
                Container(
                  width: double.infinity,
                  padding: const EdgeInsets.all(14),
                  decoration: BoxDecoration(
                    color: Colors.grey.shade50,
                    borderRadius: BorderRadius.circular(8),
                    border: Border.all(color: Colors.grey.shade300),
                  ),
                  child: SelectableText(
                    renderedBody,
                    style: const TextStyle(fontSize: 13.5, height: 1.45),
                  ),
                ),
              ],
            ),
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('Chiudi'),
          ),
        ],
      ),
    );
  }

  Widget _previewHeaderRow(String label, String value) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 4),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 95,
            child: Text(label, style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 13)),
          ),
          Expanded(child: Text(value, style: const TextStyle(fontSize: 13))),
        ],
      ),
    );
  }

  Future<void> _sendConvocazione() async {
    if (!_formKey.currentState!.validate()) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Compila tutti i campi obbligatori evidenziati prima di inviare.'),
          backgroundColor: Colors.orange,
        ),
      );
      return;
    }

    if (_conEmailCount == 0) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Nessun socio attivo con indirizzo email valido presente in anagrafica.'),
          backgroundColor: Colors.red,
        ),
      );
      return;
    }

    final confirm = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Conferma invio convocazione'),
        content: Text(
          'Stai per inviare la convocazione a $_conEmailCount soci attivi in modalità CCN/BCC (privacy garantita).\n\n'
          'L\'operazione verrà registrata nello Storico Convocazioni come prova dell\'invio. Procedere?',
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Annulla')),
          ElevatedButton.icon(
            style: ElevatedButton.styleFrom(backgroundColor: const Color(0xFF8B2529), foregroundColor: Colors.white),
            onPressed: () => Navigator.pop(ctx, true),
            icon: const Icon(Icons.send),
            label: const Text('Invia convocazione'),
          ),
        ],
      ),
    );

    if (confirm != true) return;

    setState(() => _sending = true);
    try {
      final renderedBody = _renderBodyTemplate();
      final res = await _api.inviaConvocazioneAssemblea(
        fields: {
          'titolo': _titoloCtl.text.trim(),
          'tipo_assemblea': _tipoAssemblea,
          'data_assemblea': _dataAssembleaCtl.text.trim(),
          'ora_prima_convocazione': _oraPrimaCtl.text.trim(),
          'ora_seconda_convocazione': _oraSecondaCtl.text.trim(),
          'luogo': _luogoCtl.text.trim(),
          'indirizzo_completo': _indirizzoCtl.text.trim(),
          'ordine_del_giorno': _odgCtl.text.trim(),
          'note_aggiuntive': _noteCtl.text.trim(),
          'email_mittente': _emailMittenteCtl.text.trim(),
          'nome_mittente': _nomeMittenteCtl.text.trim(),
          'email_destinatario_to': _emailTecnicaToCtl.text.trim(),
          'oggetto_email': _oggettoCtl.text.trim(),
          'corpo_email': renderedBody,
        },
        allegati: _allegati,
      );

      if (!mounted) return;
      setState(() => _sending = false);

      await _refreshStorico();

      if (res['success'] == true) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(res['message']?.toString() ?? 'Convocazione inviata con successo!'),
            backgroundColor: Colors.green,
          ),
        );
        setState(() => _subViewIndex = 1);
      } else {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(res['error']?.toString() ?? 'Errore durante l\'invio della convocazione.'),
            backgroundColor: Colors.red,
            duration: const Duration(seconds: 6),
          ),
        );
      }
    } catch (e) {
      if (!mounted) return;
      setState(() => _sending = false);
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Errore di rete durante l\'invio: $e'), backgroundColor: Colors.red),
      );
    }
  }

  Future<void> _showSmtpConfigDialog() async {
    Map<String, dynamic> current = {};
    try {
      current = await _api.getConvocazioneSmtpConfig();
    } catch (_) {}

    if (!mounted) return;

    final hostCtl = TextEditingController(text: (current['smtp_host'] ?? '').toString());
    final portCtl = TextEditingController(text: (current['smtp_port'] ?? 587).toString());
    final userCtl = TextEditingController(text: (current['smtp_username'] ?? '').toString());
    final pwdCtl = TextEditingController();
    final techToCtl = TextEditingController(text: (current['email_tecnica_destinatario'] ?? '').toString());
    bool useTls = current['smtp_use_tls'] != false;
    bool useSsl = current['smtp_use_ssl'] == true;
    final pwdConfigured = current['smtp_password_configured'] == true;
    bool saving = false;

    await showDialog(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setDlgState) => AlertDialog(
          title: const Row(
            children: [
              Icon(Icons.settings_outlined, color: Color(0xFF8B2529)),
              SizedBox(width: 8),
              Text('Impostazioni Email / SMTP'),
            ],
          ),
          content: SizedBox(
            width: 500,
            child: SingleChildScrollView(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  TextField(
                    controller: hostCtl,
                    decoration: const InputDecoration(
                      labelText: 'Server SMTP (es. smtp.gmail.com / smtps.aruba.it)',
                      border: OutlineInputBorder(),
                    ),
                  ),
                  const SizedBox(height: 10),
                  TextField(
                    controller: portCtl,
                    keyboardType: TextInputType.number,
                    decoration: const InputDecoration(
                      labelText: 'Porta SMTP (587 TLS / 465 SSL)',
                      border: OutlineInputBorder(),
                    ),
                  ),
                  const SizedBox(height: 10),
                  TextField(
                    controller: userCtl,
                    decoration: const InputDecoration(
                      labelText: 'Username SMTP',
                      border: OutlineInputBorder(),
                    ),
                  ),
                  const SizedBox(height: 10),
                  TextField(
                    controller: pwdCtl,
                    obscureText: true,
                    decoration: InputDecoration(
                      labelText: pwdConfigured ? 'Password SMTP (lascia vuoto per mantenere)' : 'Password / App Password SMTP',
                      border: const OutlineInputBorder(),
                    ),
                  ),
                  const SizedBox(height: 10),
                  TextField(
                    controller: techToCtl,
                    decoration: const InputDecoration(
                      labelText: 'Email tecnica campo "A" (opzionale)',
                      helperText: 'Se vuota, viene usato l\'indirizzo del mittente.',
                      border: OutlineInputBorder(),
                    ),
                  ),
                  SwitchListTile(
                    title: const Text('Usa STARTTLS (porta 587)'),
                    value: useTls,
                    onChanged: (v) => setDlgState(() {
                      useTls = v;
                      if (v) useSsl = false;
                    }),
                  ),
                  SwitchListTile(
                    title: const Text('Usa SSL/TLS implicito (porta 465)'),
                    value: useSsl,
                    onChanged: (v) => setDlgState(() {
                      useSsl = v;
                      if (v) useTls = false;
                    }),
                  ),
                ],
              ),
            ),
          ),
          actions: [
            TextButton(onPressed: saving ? null : () => Navigator.pop(ctx), child: const Text('Annulla')),
            ElevatedButton(
              onPressed: saving
                  ? null
                  : () async {
                      setDlgState(() => saving = true);
                      try {
                        await _api.saveConvocazioneSmtpConfig({
                          'smtp_host': hostCtl.text.trim(),
                          'smtp_port': int.tryParse(portCtl.text.trim()) ?? 587,
                          'smtp_username': userCtl.text.trim(),
                          if (pwdCtl.text.trim().isNotEmpty) 'smtp_password': pwdCtl.text,
                          'smtp_use_tls': useTls,
                          'smtp_use_ssl': useSsl,
                          'email_tecnica_destinatario': techToCtl.text.trim(),
                        });
                        if (!mounted) return;
                        setState(() {
                          _smtpHost = hostCtl.text.trim();
                          _smtpConfigured = _smtpHost.isNotEmpty;
                          _emailTecnicaToCtl.text = techToCtl.text.trim();
                        });
                        Navigator.pop(ctx);
                        ScaffoldMessenger.of(context).showSnackBar(
                          const SnackBar(content: Text('Configurazione SMTP salvata!'), backgroundColor: Colors.green),
                        );
                      } catch (e) {
                        setDlgState(() => saving = false);
                        ScaffoldMessenger.of(context).showSnackBar(
                          SnackBar(content: Text('Errore salvataggio SMTP: $e'), backgroundColor: Colors.red),
                        );
                      }
                    },
              child: Text(saving ? 'Salvataggio...' : 'Salva SMTP'),
            ),
          ],
        ),
      ),
    );
  }

  void _showDestinatariDialog() {
    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text('Soci Attivi Destinatari ($_conEmailCount con email)'),
        content: SizedBox(
          width: 560,
          height: 420,
          child: ListView(
            children: [
              if (_sociSenzaEmail.isNotEmpty) ...[
                Container(
                  padding: const EdgeInsets.all(10),
                  margin: const EdgeInsets.only(bottom: 12),
                  decoration: BoxDecoration(
                    color: Colors.orange.shade50,
                    border: Border.all(color: Colors.orange.shade300),
                    borderRadius: BorderRadius.circular(8),
                  ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        'Soci attivi privi di email (${_sociSenzaEmail.length}) — esclusi dall\'invio:',
                        style: TextStyle(fontWeight: FontWeight.bold, color: Colors.orange.shade900),
                      ),
                      const SizedBox(height: 4),
                      ..._sociSenzaEmail.map(
                        (s) => Text('• Tessera ${s['numero_tessera']} - ${s['cognome']} ${s['nome']}'),
                      ),
                    ],
                  ),
                ),
              ],
              ..._destinatariAttivi.map(
                (d) => ListTile(
                  dense: true,
                  leading: const Icon(Icons.person_outline, size: 18),
                  title: Text('${d['cognome']} ${d['nome']} (Tessera ${d['numero_tessera']})'),
                  subtitle: Text(d['email'] ?? ''),
                ),
              ),
            ],
          ),
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('Chiudi')),
        ],
      ),
    );
  }

  Future<void> _reinviaConvocazione(ConvocazioneAssemblea conv) async {
    final confirm = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Reinvia convocazione'),
        content: Text(
          'Vuoi reinviare la convocazione "${conv.titolo}" a tutti i soci attivi in CCN/BCC, conservando una nuova prova nello storico?',
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Annulla')),
          ElevatedButton.icon(
            style: ElevatedButton.styleFrom(backgroundColor: const Color(0xFF8B2529), foregroundColor: Colors.white),
            onPressed: () => Navigator.pop(ctx, true),
            icon: const Icon(Icons.replay),
            label: const Text('Reinvia'),
          ),
        ],
      ),
    );
    if (confirm != true) return;

    try {
      final res = await _api.reinviaConvocazioneAssemblea(conv.id);
      if (!mounted) return;
      await _refreshStorico();
      if (res['success'] == true) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text(res['message']?.toString() ?? 'Convocazione reinviata!'), backgroundColor: Colors.green),
        );
      } else {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text(res['error']?.toString() ?? 'Errore reinvio'), backgroundColor: Colors.red),
        );
      }
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Errore reinvio: $e'), backgroundColor: Colors.red),
      );
    }
  }

  void _showStoricoDetailDialog(ConvocazioneAssemblea c) {
    final isSuccess = c.statoInvio == 'SUCCESSO';
    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Row(
          children: [
            Icon(
              isSuccess ? Icons.verified_outlined : Icons.error_outline,
              color: isSuccess ? Colors.green.shade700 : Colors.red.shade700,
            ),
            const SizedBox(width: 8),
            Expanded(child: Text(c.titolo)),
          ],
        ),
        content: SizedBox(
          width: 700,
          height: 540,
          child: SingleChildScrollView(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                _previewHeaderRow('Stato:', isSuccess ? 'Inviata con successo' : 'Errore invio'),
                if (!isSuccess && c.erroreDettaglio.isNotEmpty)
                  _previewHeaderRow('Errore:', c.erroreDettaglio),
                _previewHeaderRow('Data/Ora Invio:', c.dataInvioItaliana),
                _previewHeaderRow('Utente:', c.inviatoDaUsername.isNotEmpty ? c.inviatoDaUsername : 'N/D'),
                _previewHeaderRow('Message-ID:', c.messageId),
                _previewHeaderRow('Tipo / Data:', '${c.tipoAssembleaDisplay} — ${c.dataAssembleaItaliana}'),
                _previewHeaderRow('Orari:', '1ª conv: ${c.oraPrimaConvocazione} | 2ª conv: ${c.oraSecondaConvocazione}'),
                _previewHeaderRow('Luogo:', '${c.luogo} — ${c.indirizzoCompleto}'),
                _previewHeaderRow('Mittente:', '${c.nomeMittente} <${c.emailMittente}>'),
                _previewHeaderRow('Campo A (To):', c.emailDestinatarioTo),
                _previewHeaderRow('Destinatari BCC:', '${c.destinatariCount} soci attivi'),
                _previewHeaderRow('Oggetto:', c.oggettoEmail),
                if (c.allegatiSalvati.isNotEmpty) ...[
                  const SizedBox(height: 8),
                  const Text('Allegati conservati:', style: TextStyle(fontWeight: FontWeight.bold)),
                  Wrap(
                    spacing: 8,
                    children: c.allegatiSalvati
                        .map(
                          (a) => ActionChip(
                            avatar: const Icon(Icons.download, size: 16),
                            label: Text('${a.nomeOriginale} (${(a.dimensione / 1024).toStringAsFixed(1)} KB)'),
                            onPressed: () async {
                              try {
                                final bytes = await _api.downloadConvocazioneAllegato(a.id);
                                await saveFileBytes(Uint8List.fromList(bytes), a.nomeOriginale);
                              } catch (e) {
                                if (!mounted) return;
                                ScaffoldMessenger.of(context).showSnackBar(
                                  SnackBar(content: Text('Errore download: $e'), backgroundColor: Colors.red),
                                );
                              }
                            },
                          ),
                        )
                        .toList(),
                  ),
                ],
                const Divider(height: 20),
                const Text('Corpo email inviato:', style: TextStyle(fontWeight: FontWeight.bold)),
                const SizedBox(height: 6),
                Container(
                  width: double.infinity,
                  padding: const EdgeInsets.all(12),
                  decoration: BoxDecoration(
                    color: Colors.grey.shade50,
                    borderRadius: BorderRadius.circular(8),
                    border: Border.all(color: Colors.grey.shade300),
                  ),
                  child: SelectableText(c.corpoEmail, style: const TextStyle(fontSize: 13)),
                ),
                const Divider(height: 20),
                Text(
                  'Elenco destinatari (snapshot soci attivi al momento dell\'invio - ${c.destinatariJson.length}):',
                  style: const TextStyle(fontWeight: FontWeight.bold),
                ),
                const SizedBox(height: 6),
                ...c.destinatariJson.map(
                  (d) => Padding(
                    padding: const EdgeInsets.symmetric(vertical: 2),
                    child: Text(
                      '• Tessera ${d['numero_tessera'] ?? '-'} | ${d['cognome'] ?? ''} ${d['nome'] ?? ''} — ${d['email'] ?? ''}',
                      style: const TextStyle(fontSize: 12.5),
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('Chiudi')),
          ElevatedButton.icon(
            style: ElevatedButton.styleFrom(backgroundColor: const Color(0xFF8B2529), foregroundColor: Colors.white),
            onPressed: () {
              Navigator.pop(ctx);
              _reinviaConvocazione(c);
            },
            icon: const Icon(Icons.replay),
            label: const Text('Reinvia convocazione'),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    if (_loadingInitial) {
      return const Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            CircularProgressIndicator(),
            SizedBox(height: 12),
            Text('Caricamento modulo Convocazione Assemblea...'),
          ],
        ),
      );
    }

    return Column(
      children: [
        Container(
          color: Colors.white,
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
          child: Row(
            children: [
              SegmentedButton<int>(
                segments: [
                  const ButtonSegment<int>(
                    value: 0,
                    icon: Icon(Icons.mail_outline),
                    label: Text('Nuova Convocazione'),
                  ),
                  ButtonSegment<int>(
                    value: 1,
                    icon: const Icon(Icons.history),
                    label: Text('Storico Convocazioni (${_storico.length})'),
                  ),
                ],
                selected: {_subViewIndex},
                onSelectionChanged: (s) => setState(() => _subViewIndex = s.first),
              ),
              const Spacer(),
              OutlinedButton.icon(
                onPressed: _showSmtpConfigDialog,
                icon: Icon(
                  _smtpConfigured ? Icons.mark_email_read_outlined : Icons.warning_amber_rounded,
                  color: _smtpConfigured ? Colors.green.shade700 : Colors.orange.shade800,
                ),
                label: Text(_smtpConfigured ? 'SMTP: $_smtpHost' : 'Configura SMTP'),
              ),
            ],
          ),
        ),
        const Divider(height: 1),
        Expanded(
          child: _subViewIndex == 0 ? _buildFormView() : _buildStoricoView(),
        ),
      ],
    );
  }

  Widget _buildFormView() {
    return Form(
      key: _formKey,
      child: ListView(
        padding: const EdgeInsets.all(20),
        children: [
          Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 960),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  // 1. Destinatari (Soci Attivi + Privacy)
                  Card(
                    color: Colors.indigo.shade50,
                    child: Padding(
                      padding: const EdgeInsets.all(14),
                      child: Row(
                        children: [
                          Icon(Icons.privacy_tip_outlined, color: Colors.indigo.shade800, size: 28),
                          const SizedBox(width: 12),
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  'Destinatari automatici: $_conEmailCount soci attivi con email (su $_totaleSociAttivi attivi)',
                                  style: TextStyle(fontWeight: FontWeight.bold, color: Colors.indigo.shade900),
                                ),
                                const SizedBox(height: 3),
                                Text(
                                  'Privacy garantita: campo "A" impostato sul mittente/indirizzo tecnico, tutti i soci inseriti in CCN/BCC.'
                                  '${_senzaEmailCount > 0 ? " ($_senzaEmailCount soci attivi privi di email)" : ""}',
                                  style: TextStyle(fontSize: 12.5, color: Colors.indigo.shade800),
                                ),
                              ],
                            ),
                          ),
                          TextButton.icon(
                            onPressed: _showDestinatariDialog,
                            icon: const Icon(Icons.people_outline),
                            label: const Text('Vedi elenco'),
                          ),
                        ],
                      ),
                    ),
                  ),
                  const SizedBox(height: 16),

                  // 2. Dati Assemblea
                  Card(
                    child: Padding(
                      padding: const EdgeInsets.all(18),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          const Text(
                            'Dati Assemblea',
                            style: TextStyle(fontSize: 17, fontWeight: FontWeight.bold, color: Color(0xFF8B2529)),
                          ),
                          const Divider(height: 20),
                          Row(
                            children: [
                              Expanded(
                                flex: 2,
                                child: TextFormField(
                                  controller: _titoloCtl,
                                  decoration: const InputDecoration(labelText: 'Titolo assemblea *', border: OutlineInputBorder()),
                                  validator: (v) => (v == null || v.trim().isEmpty) ? 'Campo obbligatorio' : null,
                                ),
                              ),
                              const SizedBox(width: 12),
                              Expanded(
                                child: DropdownButtonFormField<String>(
                                  value: _tipoAssemblea,
                                  decoration: const InputDecoration(labelText: 'Tipo assemblea *', border: OutlineInputBorder()),
                                  items: const [
                                    DropdownMenuItem(value: 'ORDINARIA', child: Text('Ordinaria')),
                                    DropdownMenuItem(value: 'STRAORDINARIA', child: Text('Straordinaria')),
                                  ],
                                  onChanged: (v) {
                                    if (v != null) {
                                      setState(() {
                                        _tipoAssemblea = v;
                                        _updateDefaultSubject();
                                      });
                                    }
                                  },
                                ),
                              ),
                            ],
                          ),
                          const SizedBox(height: 12),
                          Row(
                            children: [
                              Expanded(
                                child: TextFormField(
                                  controller: _dataAssembleaCtl,
                                  readOnly: true,
                                  onTap: _pickDate,
                                  decoration: const InputDecoration(
                                    labelText: 'Data assemblea *',
                                    suffixIcon: Icon(Icons.calendar_today),
                                    border: OutlineInputBorder(),
                                  ),
                                  validator: (v) => (v == null || v.trim().isEmpty) ? 'Campo obbligatorio' : null,
                                ),
                              ),
                              const SizedBox(width: 12),
                              Expanded(
                                child: TextFormField(
                                  controller: _oraPrimaCtl,
                                  decoration: const InputDecoration(labelText: 'Ora prima convocazione *', border: OutlineInputBorder()),
                                  validator: (v) => (v == null || v.trim().isEmpty) ? 'Campo obbligatorio' : null,
                                ),
                              ),
                              const SizedBox(width: 12),
                              Expanded(
                                child: TextFormField(
                                  controller: _oraSecondaCtl,
                                  decoration: const InputDecoration(labelText: 'Ora seconda convocazione *', border: OutlineInputBorder()),
                                  validator: (v) => (v == null || v.trim().isEmpty) ? 'Campo obbligatorio' : null,
                                ),
                              ),
                            ],
                          ),
                          const SizedBox(height: 12),
                          Row(
                            children: [
                              Expanded(
                                child: TextFormField(
                                  controller: _luogoCtl,
                                  decoration: const InputDecoration(labelText: "Luogo dell'assemblea *", border: OutlineInputBorder()),
                                  validator: (v) => (v == null || v.trim().isEmpty) ? 'Campo obbligatorio' : null,
                                ),
                              ),
                              const SizedBox(width: 12),
                              Expanded(
                                flex: 2,
                                child: TextFormField(
                                  controller: _indirizzoCtl,
                                  decoration: const InputDecoration(labelText: 'Indirizzo completo *', border: OutlineInputBorder()),
                                  validator: (v) => (v == null || v.trim().isEmpty) ? 'Campo obbligatorio' : null,
                                ),
                              ),
                            ],
                          ),
                          const SizedBox(height: 12),
                          TextFormField(
                            controller: _odgCtl,
                            maxLines: 5,
                            decoration: const InputDecoration(
                              labelText: 'Ordine del giorno *',
                              alignLabelWithHint: true,
                              border: OutlineInputBorder(),
                            ),
                            validator: (v) => (v == null || v.trim().isEmpty) ? 'Campo obbligatorio' : null,
                          ),
                          const SizedBox(height: 12),
                          TextFormField(
                            controller: _noteCtl,
                            maxLines: 2,
                            decoration: const InputDecoration(
                              labelText: 'Note aggiuntive (opzionale)',
                              border: OutlineInputBorder(),
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                  const SizedBox(height: 16),

                  // 3. Configurazione Email & Template
                  Card(
                    child: Padding(
                      padding: const EdgeInsets.all(18),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            children: [
                              const Expanded(
                                child: Text(
                                  'Configurazione Email & Template',
                                  style: TextStyle(fontSize: 17, fontWeight: FontWeight.bold, color: Color(0xFF8B2529)),
                                ),
                              ),
                              TextButton.icon(
                                onPressed: () => setState(() => _corpoCtl.text = _defaultBodyTemplate),
                                icon: const Icon(Icons.restore, size: 18),
                                label: const Text('Ripristina template standard'),
                              ),
                            ],
                          ),
                          const Divider(height: 20),
                          Row(
                            children: [
                              Expanded(
                                child: TextFormField(
                                  controller: _emailMittenteCtl,
                                  decoration: const InputDecoration(labelText: 'Indirizzo email mittente *', border: OutlineInputBorder()),
                                  validator: (v) {
                                    final s = (v ?? '').trim();
                                    if (s.isEmpty || !s.contains('@')) return 'Inserisci un indirizzo email valido';
                                    return null;
                                  },
                                ),
                              ),
                              const SizedBox(width: 12),
                              Expanded(
                                child: TextFormField(
                                  controller: _nomeMittenteCtl,
                                  decoration: const InputDecoration(labelText: 'Nome mittente visualizzato *', border: OutlineInputBorder()),
                                  validator: (v) => (v == null || v.trim().isEmpty) ? 'Campo obbligatorio' : null,
                                ),
                              ),
                              const SizedBox(width: 12),
                              Expanded(
                                child: TextFormField(
                                  controller: _emailTecnicaToCtl,
                                  decoration: const InputDecoration(
                                    labelText: 'Email campo "A" (tecnica, opzionale)',
                                    helperText: 'Vuoto = usa indirizzo mittente',
                                    border: OutlineInputBorder(),
                                  ),
                                ),
                              ),
                            ],
                          ),
                          const SizedBox(height: 12),
                          TextFormField(
                            controller: _oggettoCtl,
                            onChanged: (_) => _oggettoModificatoManualmente = true,
                            decoration: const InputDecoration(labelText: 'Oggetto email *', border: OutlineInputBorder()),
                            validator: (v) => (v == null || v.trim().isEmpty) ? 'Campo obbligatorio' : null,
                          ),
                          const SizedBox(height: 12),
                          TextFormField(
                            controller: _corpoCtl,
                            maxLines: 10,
                            decoration: const InputDecoration(
                              labelText: 'Corpo email (con segnaposto automatici) *',
                              alignLabelWithHint: true,
                              border: OutlineInputBorder(),
                            ),
                            validator: (v) => (v == null || v.trim().isEmpty) ? 'Campo obbligatorio' : null,
                          ),
                          const SizedBox(height: 8),
                          Wrap(
                            spacing: 6,
                            runSpacing: 4,
                            children: [
                              '{tipo_assemblea}',
                              '{titolo}',
                              '{nome_asd}',
                              '{data_assemblea}',
                              '{ora_prima}',
                              '{ora_seconda}',
                              '{luogo}',
                              '{indirizzo}',
                              '{ordine_del_giorno}',
                              '{note}',
                            ]
                                .map(
                                  (tag) => ActionChip(
                                    label: Text(tag, style: const TextStyle(fontSize: 11)),
                                    visualDensity: VisualDensity.compact,
                                    onPressed: () => setState(() => _corpoCtl.text += ' $tag'),
                                  ),
                                )
                                .toList(),
                          ),
                        ],
                      ),
                    ),
                  ),
                  const SizedBox(height: 16),

                  // 4. Allegati facoltativi
                  Card(
                    child: Padding(
                      padding: const EdgeInsets.all(18),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            children: [
                              const Expanded(
                                child: Text(
                                  'Allegati facoltativi (PDF, DOCX, immagini, ecc.)',
                                  style: TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
                                ),
                              ),
                              ElevatedButton.icon(
                                onPressed: _pickAttachment,
                                icon: const Icon(Icons.attach_file),
                                label: const Text('Aggiungi allegato'),
                              ),
                            ],
                          ),
                          if (_allegati.isEmpty)
                            Padding(
                              padding: const EdgeInsets.only(top: 8),
                              child: Text('Nessun allegato selezionato.', style: TextStyle(color: Colors.grey.shade600)),
                            )
                          else
                            Padding(
                              padding: const EdgeInsets.only(top: 10),
                              child: Wrap(
                                spacing: 8,
                                runSpacing: 8,
                                children: _allegati.asMap().entries.map((entry) {
                                  final idx = entry.key;
                                  final a = entry.value;
                                  return Chip(
                                    avatar: const Icon(Icons.insert_drive_file_outlined, size: 16),
                                    label: Text('${a['name']} (${((a['size'] as int) / 1024).toStringAsFixed(1)} KB)'),
                                    onDeleted: () => setState(() => _allegati.removeAt(idx)),
                                  );
                                }).toList(),
                              ),
                            ),
                        ],
                      ),
                    ),
                  ),
                  const SizedBox(height: 20),

                  // 5. Azioni finali
                  Row(
                    mainAxisAlignment: MainAxisAlignment.end,
                    children: [
                      OutlinedButton.icon(
                        onPressed: _sending ? null : _showPreviewDialog,
                        style: OutlinedButton.styleFrom(padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 14)),
                        icon: const Icon(Icons.visibility_outlined),
                        label: const Text('Anteprima Email'),
                      ),
                      const SizedBox(width: 12),
                      ElevatedButton.icon(
                        onPressed: _sending ? null : _sendConvocazione,
                        style: ElevatedButton.styleFrom(
                          backgroundColor: const Color(0xFF8B2529),
                          foregroundColor: Colors.white,
                          padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 14),
                        ),
                        icon: _sending
                            ? const SizedBox(
                                width: 18,
                                height: 18,
                                child: CircularProgressIndicator(color: Colors.white, strokeWidth: 2),
                              )
                            : const Icon(Icons.send),
                        label: Text(_sending ? 'Invio in corso...' : 'Invia convocazione'),
                      ),
                    ],
                  ),
                  const SizedBox(height: 30),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildStoricoView() {
    if (_loadingStorico) {
      return const Center(child: CircularProgressIndicator());
    }
    if (_storico.isEmpty) {
      return Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(Icons.history_toggle_off, size: 56, color: Colors.grey.shade400),
            const SizedBox(height: 12),
            const Text('Nessuna convocazione presente nello storico.', style: TextStyle(fontSize: 16)),
          ],
        ),
      );
    }

    return RefreshIndicator(
      onRefresh: _refreshStorico,
      child: ListView.builder(
        padding: const EdgeInsets.all(20),
        itemCount: _storico.length,
        itemBuilder: (context, idx) {
          final c = _storico[idx];
          final isSuccess = c.statoInvio == 'SUCCESSO';
          return Card(
            margin: const EdgeInsets.only(bottom: 12),
            child: ListTile(
              contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
              leading: CircleAvatar(
                backgroundColor: isSuccess ? Colors.green.shade50 : Colors.red.shade50,
                child: Icon(
                  isSuccess ? Icons.mark_email_read : Icons.error_outline,
                  color: isSuccess ? Colors.green.shade700 : Colors.red.shade700,
                ),
              ),
              title: Text(c.titolo, style: const TextStyle(fontWeight: FontWeight.bold)),
              subtitle: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const SizedBox(height: 4),
                  Text(
                    '${c.tipoAssembleaDisplay} • Assemblea del ${c.dataAssembleaItaliana} • Inviata il ${c.dataInvioItaliana} da ${c.inviatoDaUsername}',
                  ),
                  Text(
                    'Destinatari BCC: ${c.destinatariCount} soci • Allegati: ${c.allegatiSalvati.length} • Message-ID: ${c.messageId}',
                    style: TextStyle(fontSize: 12, color: Colors.grey.shade700),
                  ),
                  if (!isSuccess && c.erroreDettaglio.isNotEmpty)
                    Text(
                      'Errore: ${c.erroreDettaglio}',
                      style: TextStyle(fontSize: 12, color: Colors.red.shade800),
                    ),
                ],
              ),
              trailing: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  IconButton(
                    tooltip: 'Reinvia convocazione',
                    icon: const Icon(Icons.replay, color: Color(0xFF8B2529)),
                    onPressed: () => _reinviaConvocazione(c),
                  ),
                  const Icon(Icons.chevron_right),
                ],
              ),
              onTap: () => _showStoricoDetailDialog(c),
            ),
          );
        },
      ),
    );
  }
}
