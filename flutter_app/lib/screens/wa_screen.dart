import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import '../services/api_service.dart';

class WhatsAppScreen extends StatefulWidget {
  final bool embedded;
  const WhatsAppScreen({super.key, this.embedded = false});

  @override
  State<WhatsAppScreen> createState() => _WhatsAppScreenState();
}

class _WhatsAppScreenState extends State<WhatsAppScreen> {
  String _status = 'Inizializzazione...';
  String? _qrData;
  String? _lastDisconnectReason;
  bool _resetting = false;
  Timer? _timer;

  @override
  void initState() {
    super.initState();
    _fetchStatus();
    _timer = Timer.periodic(const Duration(seconds: 3), (_) => _fetchStatus());
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  Future<void> _fetchStatus() async {
    try {
      final api = ApiService();
      final url = Uri.parse('${api.baseUrl}/api/wa-status/');
      final res = await http.get(url, headers: api.getHeaders());
      if (res.statusCode == 200) {
        final data = jsonDecode(res.body);
        if (mounted) {
          setState(() {
            _status = data['status'] ?? 'Sconosciuto';
            _qrData = data['qr'];
            _lastDisconnectReason = data['lastDisconnectReason']?.toString();
          });
        }
      } else {
        if (mounted) setState(() => _status = 'Errore API (Codice ${res.statusCode})');
      }
    } catch (e) {
      if (mounted) setState(() => _status = 'Gateway offline o irraggiungibile: $e');
    }
  }

  Future<void> _logoutWA() async {
    setState(() => _resetting = true);
    try {
      final api = ApiService();
      await http.post(Uri.parse('${api.baseUrl}/api/wa-logout/'), headers: api.getHeaders());
      await _fetchStatus();
    } catch (e) {
       // ignora
    } finally {
      if (mounted) setState(() => _resetting = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final content = Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.symmetric(vertical: 24),
        child: Card(
          elevation: 4,
          margin: const EdgeInsets.all(24),
          child: Padding(
            padding: const EdgeInsets.all(32.0),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                const Icon(Icons.chat, size: 64, color: Colors.green),
                const SizedBox(height: 16),
                Text('Stato: $_status', style: const TextStyle(fontSize: 24, fontWeight: FontWeight.bold), textAlign: TextAlign.center),
                const SizedBox(height: 32),
                if (_status == 'QR' && _qrData != null && _qrData!.startsWith('data:image'))
                  Image.memory(
                    base64Decode(_qrData!.split(',').last),
                    width: 250,
                    height: 250,
                  ),
                if (_status == 'CONNECTED')
                  const Icon(Icons.check_circle, color: Colors.green, size: 100),
                if (_status == 'CONNECTED') ...[
                  const SizedBox(height: 32),
                  ElevatedButton.icon(
                    style: ElevatedButton.styleFrom(backgroundColor: Colors.red, foregroundColor: Colors.white),
                    onPressed: _resetting ? null : _logoutWA,
                    icon: const Icon(Icons.logout),
                    label: const Text('Disconnetti Dispositivo'),
                  )
                ],
                if (_status == 'DISCONNECTED') ...[
                  if (_lastDisconnectReason != null && _lastDisconnectReason!.isNotEmpty) ...[
                    Text(
                      'Motivo: $_lastDisconnectReason',
                      style: TextStyle(fontSize: 13, color: Colors.grey.shade700),
                      textAlign: TextAlign.center,
                    ),
                    const SizedBox(height: 16),
                  ],
                  ElevatedButton.icon(
                    style: ElevatedButton.styleFrom(
                      backgroundColor: Colors.green.shade700,
                      foregroundColor: Colors.white,
                      padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 12),
                    ),
                    onPressed: _resetting ? null : _logoutWA,
                    icon: _resetting
                        ? const SizedBox(
                            width: 18,
                            height: 18,
                            child: CircularProgressIndicator(color: Colors.white, strokeWidth: 2),
                          )
                        : const Icon(Icons.qr_code_2),
                    label: Text(_resetting ? 'Rigenerazione in corso...' : 'Rigenera QR / Riconnetti'),
                  ),
                ]
              ],
            ),
          ),
        ),
      ),
    );

    if (widget.embedded) {
      return content;
    }

    return Scaffold(
      appBar: AppBar(title: const Text('Stato WhatsApp Gateway')),
      body: content,
    );
  }
}
