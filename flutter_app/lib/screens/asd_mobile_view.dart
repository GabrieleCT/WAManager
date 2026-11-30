import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../models/models.dart';
import '../services/api_service.dart';
import '../utils/share_text_helper.dart';

class AsdMobileInfoView extends StatefulWidget {
  const AsdMobileInfoView({super.key});

  @override
  State<AsdMobileInfoView> createState() => _AsdMobileInfoViewState();
}

class _AsdMobileInfoViewState extends State<AsdMobileInfoView> {
  final ApiService _api = ApiService();
  bool _loading = true;
  String? _error;
  ConfigurazioneASD? _asd;

  @override
  void initState() {
    super.initState();
    _loadData();
  }

  Future<void> _loadData() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final asd = await _api.getConfigurazioneASD();
      if (!mounted) return;
      setState(() {
        _asd = asd;
        _loading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = 'Errore nel caricamento dati ASD: $e';
        _loading = false;
      });
    }
  }

  String _buildShareText(ConfigurazioneASD asd) {
    final lines = <String>[];
    final nome = asd.nome.trim();
    if (nome.isNotEmpty) {
      lines.add(nome);
      lines.add('');
    }
    void addField(String label, String value) {
      final v = value.trim();
      if (v.isNotEmpty) {
        lines.add('$label: $v');
      }
    }

    addField('Codice Fiscale', asd.codiceFiscale);
    addField('Partita IVA', asd.partitaIva);
    addField('Codice Affiliazione', asd.codiceAffiliazione);
    addField('Sede Legale', asd.sedeLegale);
    addField('Sede Operativa', asd.sedeOperativa);
    addField('IBAN', asd.iban);
    addField('Telefono', asd.telefono);
    addField('Email', asd.email);
    addField('PEC', asd.pec);
    addField('Sito Web', asd.sitoWeb);

    return lines.join('\n').trim();
  }

  Future<void> _shareAsdData() async {
    final asd = _asd;
    if (asd == null) return;
    final text = _buildShareText(asd);
    if (text.isEmpty) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Nessun dato ASD disponibile da condividere.')),
      );
      return;
    }

    final title = asd.nome.trim().isNotEmpty ? asd.nome.trim() : 'Dati Associazione (ASD)';
    final shared = await shareText(title: title, text: text);
    if (!shared) {
      await Clipboard.setData(ClipboardData(text: text));
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Dati dell\'associazione copiati negli appunti!'),
          backgroundColor: Colors.green,
        ),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    if (_loading) {
      return const Center(
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            CircularProgressIndicator(),
            SizedBox(height: 16),
            Text('Caricamento dati associazione...'),
          ],
        ),
      );
    }

    if (_error != null) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              Icon(Icons.error_outline, size: 48, color: Colors.red.shade400),
              const SizedBox(height: 12),
              Text(_error!, textAlign: TextAlign.center),
              const SizedBox(height: 16),
              ElevatedButton.icon(
                onPressed: _loadData,
                icon: const Icon(Icons.refresh),
                label: const Text('Riprova'),
              ),
            ],
          ),
        ),
      );
    }

    final asd = _asd;
    if (asd == null || _buildShareText(asd).isEmpty) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              Icon(Icons.corporate_fare_outlined, size: 56, color: Colors.grey.shade400),
              const SizedBox(height: 12),
              const Text(
                'Nessun dato dell\'associazione configurato.',
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w600),
              ),
              const SizedBox(height: 6),
              Text(
                'Configura i dati ASD dalla versione desktop.',
                textAlign: TextAlign.center,
                style: TextStyle(color: Colors.grey.shade600),
              ),
            ],
          ),
        ),
      );
    }

    return RefreshIndicator(
      onRefresh: _loadData,
      child: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          Card(
            elevation: 2,
            shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
            child: Padding(
              padding: const EdgeInsets.all(18),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Container(
                        padding: const EdgeInsets.all(10),
                        decoration: BoxDecoration(
                          color: const Color(0xFF8B2529).withValues(alpha: 0.1),
                          borderRadius: BorderRadius.circular(12),
                        ),
                        child: const Icon(
                          Icons.corporate_fare_rounded,
                          color: Color(0xFF8B2529),
                          size: 28,
                        ),
                      ),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Text(
                          asd.nome.trim().isNotEmpty ? asd.nome.trim() : 'Associazione Sportiva Dilettantistica',
                          style: const TextStyle(
                            fontSize: 18,
                            fontWeight: FontWeight.bold,
                            color: Color(0xFF8B2529),
                          ),
                        ),
                      ),
                    ],
                  ),
                  const Divider(height: 24),
                  _buildInfoRow(Icons.badge_outlined, 'Codice Fiscale', asd.codiceFiscale),
                  _buildInfoRow(Icons.receipt_outlined, 'Partita IVA', asd.partitaIva),
                  _buildInfoRow(Icons.verified_outlined, 'Codice Affiliazione', asd.codiceAffiliazione),
                  _buildInfoRow(Icons.location_on_outlined, 'Sede Legale', asd.sedeLegale),
                  _buildInfoRow(Icons.storefront_outlined, 'Sede Operativa', asd.sedeOperativa),
                  _buildInfoRow(Icons.account_balance_outlined, 'IBAN', asd.iban),
                  _buildInfoRow(Icons.phone_outlined, 'Telefono', asd.telefono),
                  _buildInfoRow(Icons.email_outlined, 'Email', asd.email),
                  _buildInfoRow(Icons.mark_email_read_outlined, 'PEC', asd.pec),
                  _buildInfoRow(Icons.language_outlined, 'Sito Web', asd.sitoWeb),
                ],
              ),
            ),
          ),
          const SizedBox(height: 16),
          SizedBox(
            width: double.infinity,
            height: 50,
            child: ElevatedButton.icon(
              onPressed: _shareAsdData,
              style: ElevatedButton.styleFrom(
                backgroundColor: const Color(0xFF8B2529),
                foregroundColor: Colors.white,
                shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                elevation: 2,
              ),
              icon: const Icon(Icons.share_rounded),
              label: const Text(
                'Condividi dati ASD',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
              ),
            ),
          ),
          const SizedBox(height: 24),
        ],
      ),
    );
  }

  Widget _buildInfoRow(IconData icon, String label, String value) {
    final trimmed = value.trim();
    if (trimmed.isEmpty) return const SizedBox.shrink();

    return Padding(
      padding: const EdgeInsets.only(bottom: 12),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(icon, size: 20, color: Colors.grey.shade600),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  label,
                  style: TextStyle(
                    fontSize: 12,
                    fontWeight: FontWeight.w600,
                    color: Colors.grey.shade600,
                  ),
                ),
                const SizedBox(height: 2),
                SelectableText(
                  trimmed,
                  style: const TextStyle(
                    fontSize: 15,
                    fontWeight: FontWeight.w500,
                    color: Colors.black87,
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}
