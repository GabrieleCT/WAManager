import 'package:flutter/material.dart';
import '../services/api_service.dart';

class SmtpSettingsScreen extends StatefulWidget {
  final bool embedded;
  const SmtpSettingsScreen({super.key, this.embedded = false});

  @override
  State<SmtpSettingsScreen> createState() => _SmtpSettingsScreenState();
}

class _SmtpSettingsScreenState extends State<SmtpSettingsScreen> {
  final ApiService _api = ApiService();
  final _formKey = GlobalKey<FormState>();

  final _hostCtl = TextEditingController();
  final _portCtl = TextEditingController(text: '587');
  final _usernameCtl = TextEditingController();
  final _passwordCtl = TextEditingController();
  final _techToCtl = TextEditingController();

  bool _loading = true;
  bool _saving = false;
  bool _useTls = true;
  bool _useSsl = false;
  bool _passwordConfigured = false;

  @override
  void initState() {
    super.initState();
    _loadConfig();
  }

  @override
  void dispose() {
    _hostCtl.dispose();
    _portCtl.dispose();
    _usernameCtl.dispose();
    _passwordCtl.dispose();
    _techToCtl.dispose();
    super.dispose();
  }

  Future<void> _loadConfig() async {
    setState(() => _loading = true);
    try {
      final cfg = await _api.getConvocazioneSmtpConfig();
      if (!mounted) return;
      setState(() {
        _hostCtl.text = (cfg['smtp_host'] ?? '').toString();
        _portCtl.text = (cfg['smtp_port'] ?? 587).toString();
        _usernameCtl.text = (cfg['smtp_username'] ?? '').toString();
        _techToCtl.text = (cfg['email_tecnica_destinatario'] ?? '').toString();
        _useTls = cfg['smtp_use_tls'] != false;
        _useSsl = cfg['smtp_use_ssl'] == true;
        _passwordConfigured = cfg['smtp_password_configured'] == true;
        _loading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() => _loading = false);
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Errore caricamento configurazione SMTP: $e'), backgroundColor: Colors.red),
      );
    }
  }

  Future<void> _saveConfig() async {
    if (!_formKey.currentState!.validate()) return;
    setState(() => _saving = true);
    try {
      final res = await _api.saveConvocazioneSmtpConfig({
        'smtp_host': _hostCtl.text.trim(),
        'smtp_port': int.tryParse(_portCtl.text.trim()) ?? 587,
        'smtp_username': _usernameCtl.text.trim(),
        if (_passwordCtl.text.trim().isNotEmpty) 'smtp_password': _passwordCtl.text,
        'smtp_use_tls': _useTls,
        'smtp_use_ssl': _useSsl,
        'email_tecnica_destinatario': _techToCtl.text.trim(),
      });
      if (!mounted) return;
      setState(() {
        _saving = false;
        _passwordConfigured = res['smtp_password_configured'] == true || _passwordConfigured;
        _passwordCtl.clear();
      });
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(res['message']?.toString() ?? 'Configurazione SMTP salvata con successo!'),
          backgroundColor: Colors.green,
        ),
      );
    } catch (e) {
      if (!mounted) return;
      setState(() => _saving = false);
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Errore salvataggio SMTP: $e'), backgroundColor: Colors.red),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final body = _loading
        ? const Center(child: CircularProgressIndicator())
        : Form(
            key: _formKey,
            child: ListView(
              padding: const EdgeInsets.all(20),
              children: [
                Center(
                  child: ConstrainedBox(
                    constraints: const BoxConstraints(maxWidth: 720),
                    child: Card(
                      child: Padding(
                        padding: const EdgeInsets.all(20),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Row(
                              children: [
                                Icon(
                                  Icons.mark_email_read_outlined,
                                  color: Theme.of(context).primaryColor,
                                  size: 28,
                                ),
                                const SizedBox(width: 10),
                                const Expanded(
                                  child: Column(
                                    crossAxisAlignment: CrossAxisAlignment.start,
                                    children: [
                                      Text(
                                        'Configurazione Server Email (SMTP)',
                                        style: TextStyle(fontSize: 18, fontWeight: FontWeight.bold),
                                      ),
                                      SizedBox(height: 2),
                                      Text(
                                        'Utilizzato per l\'invio delle convocazioni assembleari ai soci e per le comunicazioni email ufficiali dell\'ASD.',
                                        style: TextStyle(fontSize: 12.5, color: Colors.grey),
                                      ),
                                    ],
                                  ),
                                ),
                              ],
                            ),
                            const Divider(height: 24),
                            Row(
                              children: [
                                Expanded(
                                  flex: 2,
                                  child: TextFormField(
                                    controller: _hostCtl,
                                    decoration: const InputDecoration(
                                      labelText: 'Server SMTP *',
                                      hintText: 'Es. smtp.gmail.com oppure smtps.aruba.it',
                                      border: OutlineInputBorder(),
                                    ),
                                    validator: (v) => (v == null || v.trim().isEmpty) ? 'Campo obbligatorio' : null,
                                  ),
                                ),
                                const SizedBox(width: 12),
                                Expanded(
                                  child: TextFormField(
                                    controller: _portCtl,
                                    keyboardType: TextInputType.number,
                                    decoration: const InputDecoration(
                                      labelText: 'Porta *',
                                      hintText: '587 o 465',
                                      border: OutlineInputBorder(),
                                    ),
                                    validator: (v) {
                                      final p = int.tryParse((v ?? '').trim());
                                      if (p == null || p <= 0) return 'Porta non valida';
                                      return null;
                                    },
                                  ),
                                ),
                              ],
                            ),
                            const SizedBox(height: 14),
                            TextFormField(
                              controller: _usernameCtl,
                              decoration: const InputDecoration(
                                labelText: 'Username / Email account SMTP',
                                border: OutlineInputBorder(),
                              ),
                            ),
                            const SizedBox(height: 14),
                            TextFormField(
                              controller: _passwordCtl,
                              obscureText: true,
                              decoration: InputDecoration(
                                labelText: _passwordConfigured
                                    ? 'Password / App Password SMTP (configurata — lascia vuoto per mantenere)'
                                    : 'Password / App Password SMTP',
                                border: const OutlineInputBorder(),
                              ),
                            ),
                            const SizedBox(height: 14),
                            TextFormField(
                              controller: _techToCtl,
                              decoration: const InputDecoration(
                                labelText: 'Email tecnica predefinita per campo "A" (opzionale)',
                                helperText:
                                    'Usata nelle convocazioni per proteggere la privacy dei soci (tutti i soci vanno in CCN/BCC). Se vuota, usa il mittente.',
                                border: OutlineInputBorder(),
                              ),
                            ),
                            const SizedBox(height: 12),
                            SwitchListTile(
                              contentPadding: EdgeInsets.zero,
                              title: const Text('Usa STARTTLS (consigliato su porta 587)'),
                              value: _useTls,
                              onChanged: (v) => setState(() {
                                _useTls = v;
                                if (v) _useSsl = false;
                              }),
                            ),
                            SwitchListTile(
                              contentPadding: EdgeInsets.zero,
                              title: const Text('Usa SSL/TLS implicito (porta 465)'),
                              value: _useSsl,
                              onChanged: (v) => setState(() {
                                _useSsl = v;
                                if (v) _useTls = false;
                              }),
                            ),
                            const SizedBox(height: 16),
                            Align(
                              alignment: Alignment.centerRight,
                              child: ElevatedButton.icon(
                                onPressed: _saving ? null : _saveConfig,
                                style: ElevatedButton.styleFrom(
                                  backgroundColor: Theme.of(context).primaryColor,
                                  foregroundColor: Colors.white,
                                  padding: const EdgeInsets.symmetric(horizontal: 22, vertical: 14),
                                ),
                                icon: _saving
                                    ? const SizedBox(
                                        width: 18,
                                        height: 18,
                                        child: CircularProgressIndicator(color: Colors.white, strokeWidth: 2),
                                      )
                                    : const Icon(Icons.save),
                                label: Text(_saving ? 'Salvataggio...' : 'Salva Configurazione SMTP'),
                              ),
                            ),
                          ],
                        ),
                      ),
                    ),
                  ),
                ),
              ],
            ),
          );

    if (widget.embedded) return body;
    return Scaffold(
      appBar: AppBar(title: const Text('Impostazioni Email / SMTP')),
      body: body,
    );
  }
}
