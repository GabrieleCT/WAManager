import 'package:flutter/material.dart';
import '../models/models.dart';
import '../services/api_service.dart';

typedef AggiungiJollySubmitCallback = Future<Map<String, dynamic>> Function(
  Allievo allievo,
  String testo,
  bool inviaWhatsapp,
);

typedef AggiungiJollyMultiSubmitCallback = Future<Map<String, dynamic>> Function(
  List<Allievo> allievi,
  String testo,
  bool inviaWhatsapp,
);

class AggiungiJollyDialog extends StatefulWidget {
  final Lezione lezione;
  final List<Presenza> presenze;
  final List<Scuola> scuole;
  final String infoBilanciamento;
  final List<Allievo>? initialAllievi;
  final String? initialJollyTemplate;
  final AggiungiJollySubmitCallback? onSubmit;
  final AggiungiJollyMultiSubmitCallback? onMultiSubmit;

  const AggiungiJollyDialog({
    super.key,
    required this.lezione,
    required this.presenze,
    required this.scuole,
    required this.infoBilanciamento,
    this.initialAllievi,
    this.initialJollyTemplate,
    this.onSubmit,
    this.onMultiSubmit,
  });

  @override
  State<AggiungiJollyDialog> createState() => _AggiungiJollyDialogState();
}

class _AggiungiJollyDialogState extends State<AggiungiJollyDialog> {
  static const String _fallbackTemplate =
      'Ciao {nickname}! Abbiamo bisogno del tuo aiuto come Jolly per la lezione delle {orario}. Fammi sapere se sei disponibile! 💃🕺';

  final ApiService _api = ApiService();
  final TextEditingController _searchController = TextEditingController();
  final TextEditingController _messageController = TextEditingController();

  bool _loading = true;
  bool _submitting = false;
  bool _inviaWhatsapp = true;
  bool _aggiungiComePresente = false;
  String? _errorMsg;

  List<Allievo> _allievi = [];
  String _jollyTemplate = _fallbackTemplate;
  String _searchQuery = '';
  String _selectedRuolo = 'tutti';
  String? _selectedScuolaId;

  final Set<String> _selectedAllievoIds = <String>{};
  final Map<String, Allievo> _selectedAllievi = <String, Allievo>{};

  String _applyLessonPlaceholders(String text) {
    final orario = widget.lezione.orarioEffettivo;
    return text
        .replaceAll('{orario}', orario)
        .replaceAll('<orario>', orario)
        .replaceAll('{ora}', orario)
        .replaceAll('<ora>', orario)
        .replaceAll('{corso}', widget.lezione.corsoDescrizione)
        .replaceAll('<corso>', widget.lezione.corsoDescrizione);
  }

  @override
  void initState() {
    super.initState();
    if (widget.initialAllievi != null) {
      _allievi = List<Allievo>.from(widget.initialAllievi!)
        ..sort((a, b) => a.sortName.compareTo(b.sortName));
      final rawTmpl = (widget.initialJollyTemplate?.trim().isNotEmpty ?? false)
          ? widget.initialJollyTemplate!.trim()
          : _fallbackTemplate;
      _jollyTemplate = _applyLessonPlaceholders(rawTmpl);
      _messageController.text = _jollyTemplate;
      _loading = false;
    } else {
      _loadData();
    }
  }

  @override
  void dispose() {
    _searchController.dispose();
    _messageController.dispose();
    super.dispose();
  }

  Future<void> _loadData() async {
    try {
      final results = await Future.wait([
        _api.getAllievi(isProspect: false),
        _api.getDaemonConfig(),
      ]);
      if (!mounted) return;
      final allievi = (results[0] as List<Allievo>)
        ..sort((a, b) => a.sortName.compareTo(b.sortName));
      final cfg = results[1] as SondaggioMattutinoConfig?;
      final rawTmpl = (cfg != null && cfg.jollyTesto.trim().isNotEmpty)
          ? cfg.jollyTesto.trim()
          : _fallbackTemplate;
      final tmpl = _applyLessonPlaceholders(rawTmpl);

      setState(() {
        _allievi = allievi;
        _jollyTemplate = tmpl;
        _messageController.text = tmpl;
        _loading = false;
      });
    } catch (err) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _errorMsg = 'Errore nel caricamento: $err';
      });
    }
  }

  String _buildPreviewFor(Allievo allievo, {String? customText}) {
    final nick = allievo.nickname.trim().isNotEmpty
        ? allievo.nickname.trim()
        : allievo.nome.trim();
    final base = customText ?? _jollyTemplate;
    return _applyLessonPlaceholders(base)
        .replaceAll('{nickname}', nick)
        .replaceAll('<nickname>', nick)
        .replaceAll('<nome_allievo>', nick)
        .replaceAll('{nome_allievo}', nick)
        .replaceAll('{allievo}', nick)
        .replaceAll('{nome}', nick)
        .replaceAll('<nome>', nick);
  }

  bool _hasValidPhone(Allievo a) {
    final tel = a.telefono.trim();
    return tel.isNotEmpty && tel.toUpperCase() != 'TBD';
  }

  int get _selectedWithPhoneCount =>
      _selectedAllievi.values.where(_hasValidPhone).length;

  List<Allievo> get _filteredAllievi {
    final q = _searchQuery.trim().toLowerCase();
    return _allievi.where((a) {
      if (_selectedRuolo != 'tutti' &&
          a.ruolo.toLowerCase() != _selectedRuolo) {
        return false;
      }
      if (_selectedScuolaId != null && a.scuolaId != _selectedScuolaId) {
        return false;
      }
      if (q.isNotEmpty) {
        final full1 = '${a.nome} ${a.cognome}'.toLowerCase();
        final full2 = '${a.cognome} ${a.nome}'.toLowerCase();
        final nick = a.nickname.toLowerCase();
        if (!full1.contains(q) && !full2.contains(q) && !nick.contains(q)) {
          return false;
        }
      }
      return true;
    }).toList();
  }

  void _syncMessageForSelection() {
    if (_selectedAllievi.length == 1) {
      final single = _selectedAllievi.values.first;
      final nick = single.nickname.trim().isNotEmpty
          ? single.nickname.trim()
          : single.nome.trim();
      if (_messageController.text.contains('{nickname}')) {
        _messageController.text =
            _messageController.text.replaceAll('{nickname}', nick);
      } else if (!_messageController.text.contains(nick)) {
        _messageController.text = _buildPreviewFor(single);
      }
    } else if (_selectedAllievi.length > 1) {
      // In selezione multipla il testo da inviare deve contenere il segnaposto {nickname}
      // per consentire al backend di personalizzare il messaggio per ciascun allievo.
      final first = _selectedAllievi.values.first;
      final firstNick = first.nickname.trim().isNotEmpty
          ? first.nickname.trim()
          : first.nome.trim();
      final firstNome = first.nome.trim();
      if (firstNick.isNotEmpty && _messageController.text.contains(firstNick)) {
        _messageController.text =
            _messageController.text.replaceAll(firstNick, '{nickname}');
      } else if (firstNome.isNotEmpty &&
          _messageController.text.contains(firstNome)) {
        _messageController.text =
            _messageController.text.replaceAll(firstNome, '{nickname}');
      } else if (!_messageController.text.contains('{nickname}') &&
          !_messageController.text.contains('<nickname>')) {
        _messageController.text = _jollyTemplate;
      }
    } else {
      if (!_messageController.text.contains('{nickname}') &&
          !_messageController.text.contains('<nickname>')) {
        _messageController.text = _jollyTemplate;
      }
    }
  }

  void _toggleAllievo(Allievo allievo) {
    setState(() {
      if (_selectedAllievoIds.contains(allievo.id)) {
        _selectedAllievoIds.remove(allievo.id);
        _selectedAllievi.remove(allievo.id);
      } else {
        _selectedAllievoIds.add(allievo.id);
        _selectedAllievi[allievo.id] = allievo;
      }
      _syncMessageForSelection();
    });
  }

  void _selectAllFiltered(List<Allievo> filtered) {
    setState(() {
      for (final a in filtered) {
        _selectedAllievoIds.add(a.id);
        _selectedAllievi[a.id] = a;
      }
      _syncMessageForSelection();
    });
  }

  void _clearSelection() {
    setState(() {
      _selectedAllievoIds.clear();
      _selectedAllievi.clear();
      _syncMessageForSelection();
    });
  }

  Future<void> _submit({bool? forceInviaWhatsapp}) async {
    if (_selectedAllievi.isEmpty) return;

    final hasAnyPhone = _selectedWithPhoneCount > 0;
    final shouldSendWa = (forceInviaWhatsapp ?? _inviaWhatsapp) && hasAnyPhone;
    var msg = _messageController.text.trim();

    if (shouldSendWa && msg.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Inserisci il testo del messaggio WhatsApp.'),
          backgroundColor: Colors.orange,
        ),
      );
      return;
    }

    // Se ci sono più destinatari e il messaggio contiene ancora il nome del primo allievo anziché {nickname},
    // ripristiniamo {nickname} prima di inviare al backend per garantire la corretta personalizzazione.
    if (_selectedAllievi.length > 1) {
      final first = _selectedAllievi.values.first;
      final firstNick = first.nickname.trim().isNotEmpty
          ? first.nickname.trim()
          : first.nome.trim();
      final firstNome = first.nome.trim();
      if (!msg.contains('{nickname}') && !msg.contains('<nickname>')) {
        if (firstNick.isNotEmpty && msg.contains(firstNick)) {
          msg = msg.replaceAll(firstNick, '{nickname}');
        } else if (firstNome.isNotEmpty && msg.contains(firstNome)) {
          msg = msg.replaceAll(firstNome, '{nickname}');
        }
      }
    }

    setState(() {
      _submitting = true;
      if (forceInviaWhatsapp != null) {
        _inviaWhatsapp = forceInviaWhatsapp;
      }
    });
    final res = widget.onMultiSubmit != null
        ? await widget.onMultiSubmit!(
            _selectedAllievi.values.toList(),
            msg,
            shouldSendWa,
          )
        : (widget.onSubmit != null
            ? await widget.onSubmit!(
                _selectedAllievi.values.first,
                msg,
                shouldSendWa,
              )
            : await _api.aggiungiJollyLezione(
                widget.lezione.id,
                allievoIds: _selectedAllievoIds.toList(),
                testo: msg,
                inviaWhatsapp: shouldSendWa,
                aggiungiComePresente: _aggiungiComePresente,
              ));

    if (!mounted) return;
    Navigator.pop(context, res);
  }

  @override
  Widget build(BuildContext context) {
    final filtered = _filteredAllievi;
    final selectedCount = _selectedAllievi.length;
    final withPhoneCount = _selectedWithPhoneCount;
    final withoutPhoneCount = selectedCount - withPhoneCount;

    final isMobile = MediaQuery.of(context).size.width < 600;

    return AlertDialog(
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
      insetPadding: EdgeInsets.symmetric(
        horizontal: isMobile ? 12 : 40,
        vertical: isMobile ? 16 : 24,
      ),
      actionsOverflowButtonSpacing: 8,
      actionsPadding: EdgeInsets.symmetric(
        horizontal: isMobile ? 12 : 16,
        vertical: 8,
      ),
      title: Row(
        children: [
          const Icon(Icons.star, color: Colors.amber),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              selectedCount > 1
                  ? 'Aggiungi Jolly alla Lezione ($selectedCount selezionati)'
                  : 'Aggiungi Jolly alla Lezione',
            ),
          ),
        ],
      ),
      content: SizedBox(
        width: isMobile ? double.maxFinite : 600,
        child: _loading
            ? const Padding(
                padding: EdgeInsets.all(24.0),
                child: Center(child: CircularProgressIndicator()),
              )
            : _errorMsg != null
                ? Text(_errorMsg!, style: const TextStyle(color: Colors.red))
                : SingleChildScrollView(
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Container(
                          padding: const EdgeInsets.all(10),
                          decoration: BoxDecoration(
                            color: Colors.amber.shade50,
                            borderRadius: BorderRadius.circular(8),
                            border: Border.all(color: Colors.amber.shade300),
                          ),
                          child: Row(
                            children: [
                              Icon(Icons.lightbulb_outline,
                                  size: 20, color: Colors.amber.shade900),
                              const SizedBox(width: 8),
                              Expanded(
                                child: Text(
                                  widget.infoBilanciamento,
                                  style: TextStyle(
                                    fontSize: 12,
                                    fontWeight: FontWeight.w600,
                                    color: Colors.amber.shade900,
                                  ),
                                ),
                              ),
                            ],
                          ),
                        ),
                        const SizedBox(height: 10),

                        // Selettore Rapido Modalità: WhatsApp vs Solo in Attesa (visibile subito su Mobile)
                        Container(
                          decoration: BoxDecoration(
                            color: Colors.grey.shade100,
                            borderRadius: BorderRadius.circular(10),
                            border: Border.all(color: Colors.grey.shade300),
                          ),
                          child: Row(
                            children: [
                              Expanded(
                                child: InkWell(
                                  onTap: () => setState(() => _inviaWhatsapp = true),
                                  borderRadius: const BorderRadius.horizontal(left: Radius.circular(9)),
                                  child: Container(
                                    padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 4),
                                    decoration: BoxDecoration(
                                      color: _inviaWhatsapp ? Colors.green.shade700 : Colors.transparent,
                                      borderRadius: const BorderRadius.horizontal(left: Radius.circular(9)),
                                    ),
                                    child: Row(
                                      mainAxisAlignment: MainAxisAlignment.center,
                                      children: [
                                        Icon(
                                          Icons.chat,
                                          size: 15,
                                          color: _inviaWhatsapp ? Colors.white : Colors.grey.shade700,
                                        ),
                                        const SizedBox(width: 6),
                                        Flexible(
                                          child: Text(
                                            'Invia WhatsApp',
                                            style: TextStyle(
                                              fontSize: 12,
                                              fontWeight: FontWeight.bold,
                                              color: _inviaWhatsapp ? Colors.white : Colors.grey.shade800,
                                            ),
                                            overflow: TextOverflow.ellipsis,
                                          ),
                                        ),
                                      ],
                                    ),
                                  ),
                                ),
                              ),
                              Expanded(
                                child: InkWell(
                                  onTap: () => setState(() => _inviaWhatsapp = false),
                                  borderRadius: const BorderRadius.horizontal(right: Radius.circular(9)),
                                  child: Container(
                                    padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 4),
                                    decoration: BoxDecoration(
                                      color: !_inviaWhatsapp ? Colors.amber.shade800 : Colors.transparent,
                                      borderRadius: const BorderRadius.horizontal(right: Radius.circular(9)),
                                    ),
                                    child: Row(
                                      mainAxisAlignment: MainAxisAlignment.center,
                                      children: [
                                        Icon(
                                          Icons.person_add,
                                          size: 15,
                                          color: !_inviaWhatsapp ? Colors.white : Colors.grey.shade700,
                                        ),
                                        const SizedBox(width: 6),
                                        Flexible(
                                          child: Text(
                                            'Solo in Attesa (senza WA)',
                                            style: TextStyle(
                                              fontSize: 12,
                                              fontWeight: FontWeight.bold,
                                              color: !_inviaWhatsapp ? Colors.white : Colors.grey.shade800,
                                            ),
                                            overflow: TextOverflow.ellipsis,
                                          ),
                                        ),
                                      ],
                                    ),
                                  ),
                                ),
                              ),
                            ],
                          ),
                        ),
                        const SizedBox(height: 10),
                        TextField(
                          controller: _searchController,
                          decoration: InputDecoration(
                            labelText: 'Cerca allievo per nome o cognome',
                            hintText: 'Es. Mario Rossi...',
                            prefixIcon: const Icon(Icons.search),
                            isDense: true,
                            border: OutlineInputBorder(
                                borderRadius: BorderRadius.circular(8)),
                            suffixIcon: _searchQuery.isNotEmpty
                                ? IconButton(
                                    icon: const Icon(Icons.clear, size: 18),
                                    onPressed: () {
                                      _searchController.clear();
                                      setState(() => _searchQuery = '');
                                    },
                                  )
                                : null,
                          ),
                          onChanged: (v) => setState(() => _searchQuery = v),
                        ),
                        const SizedBox(height: 10),
                        Row(
                          children: [
                            Expanded(
                              child: DropdownButtonFormField<String>(
                                value: _selectedRuolo,
                                isExpanded: true,
                                decoration: InputDecoration(
                                  labelText: 'Ruolo',
                                  isDense: true,
                                  contentPadding: const EdgeInsets.symmetric(
                                      horizontal: 12, vertical: 10),
                                  border: OutlineInputBorder(
                                      borderRadius: BorderRadius.circular(8)),
                                ),
                                items: const [
                                  DropdownMenuItem(
                                      value: 'tutti',
                                      child: Text('Tutti i ruoli')),
                                  DropdownMenuItem(
                                      value: 'leader', child: Text('Leader')),
                                  DropdownMenuItem(
                                      value: 'follower',
                                      child: Text('Follower')),
                                  DropdownMenuItem(
                                      value: 'both',
                                      child: Text('Entrambi (Both)')),
                                ],
                                onChanged: (v) =>
                                    setState(() => _selectedRuolo = v ?? 'tutti'),
                              ),
                            ),
                            const SizedBox(width: 10),
                            Expanded(
                              child: DropdownButtonFormField<String?>(
                                value: _selectedScuolaId,
                                isExpanded: true,
                                decoration: InputDecoration(
                                  labelText: 'Scuola',
                                  isDense: true,
                                  contentPadding: const EdgeInsets.symmetric(
                                      horizontal: 12, vertical: 10),
                                  border: OutlineInputBorder(
                                      borderRadius: BorderRadius.circular(8)),
                                ),
                                items: [
                                  const DropdownMenuItem<String?>(
                                      value: null,
                                      child: Text('Tutte le scuole')),
                                  ...widget.scuole.map(
                                    (s) => DropdownMenuItem<String?>(
                                      value: s.id,
                                      child: Text(s.nome,
                                          overflow: TextOverflow.ellipsis),
                                    ),
                                  ),
                                ],
                                onChanged: (v) =>
                                    setState(() => _selectedScuolaId = v),
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 12),
                        Row(
                          mainAxisAlignment: MainAxisAlignment.spaceBetween,
                          children: [
                            Expanded(
                              child: Text(
                                'Seleziona allievi (${filtered.length} filtrati, $selectedCount selezionati):',
                                style: const TextStyle(
                                    fontSize: 12, fontWeight: FontWeight.w600),
                                overflow: TextOverflow.ellipsis,
                              ),
                            ),
                            Wrap(
                              spacing: 4,
                              children: [
                                if (filtered.isNotEmpty &&
                                    selectedCount < filtered.length)
                                  InkWell(
                                    onTap: () => _selectAllFiltered(filtered),
                                    child: Padding(
                                      padding: const EdgeInsets.symmetric(
                                          horizontal: 6, vertical: 2),
                                      child: Text(
                                        'Seleziona tutti',
                                        style: TextStyle(
                                          fontSize: 11,
                                          fontWeight: FontWeight.bold,
                                          color: Theme.of(context).primaryColor,
                                        ),
                                      ),
                                    ),
                                  ),
                                if (selectedCount > 0)
                                  InkWell(
                                    onTap: _clearSelection,
                                    child: const Padding(
                                      padding: EdgeInsets.symmetric(
                                          horizontal: 6, vertical: 2),
                                      child: Text(
                                        'Deseleziona',
                                        style: TextStyle(
                                          fontSize: 11,
                                          fontWeight: FontWeight.bold,
                                          color: Colors.redAccent,
                                        ),
                                      ),
                                    ),
                                  ),
                              ],
                            ),
                          ],
                        ),
                        const SizedBox(height: 6),
                        Container(
                          height: isMobile ? 140 : 190,
                          decoration: BoxDecoration(
                            border: Border.all(color: Colors.grey.shade300),
                            borderRadius: BorderRadius.circular(8),
                          ),
                          child: filtered.isEmpty
                              ? const Center(
                                  child: Text(
                                    'Nessun allievo trovato con i filtri selezionati.',
                                    style: TextStyle(
                                        fontSize: 12, color: Colors.grey),
                                  ),
                                )
                              : ListView.separated(
                                  itemCount: filtered.length,
                                  separatorBuilder: (_, __) =>
                                      const Divider(height: 1),
                                  itemBuilder: (_, idx) {
                                    final a = filtered[idx];
                                    final isSelected =
                                        _selectedAllievoIds.contains(a.id);
                                    final existing = widget.presenze
                                        .where((p) => p.allievoId == a.id)
                                        .firstOrNull;
                                    final giaPresente =
                                        existing?.presente == true;
                                    final giaInLista = existing != null;
                                    final hasPhone = _hasValidPhone(a);

                                    return ListTile(
                                      dense: true,
                                      selected: isSelected,
                                      selectedTileColor: Colors.amber.shade50,
                                      leading: Icon(
                                        isSelected
                                            ? Icons.check_box
                                            : Icons.check_box_outline_blank,
                                        color: isSelected
                                            ? Colors.amber.shade800
                                            : Colors.grey,
                                        size: 22,
                                      ),
                                      title: Row(
                                        children: [
                                          Expanded(
                                            child: Text(
                                              a.nomeCompleto,
                                              style: TextStyle(
                                                fontWeight: isSelected
                                                    ? FontWeight.bold
                                                    : FontWeight.w500,
                                                color: giaPresente
                                                    ? Colors.grey
                                                    : Colors.black87,
                                              ),
                                            ),
                                          ),
                                          if (!hasPhone)
                                            Container(
                                              padding:
                                                  const EdgeInsets.symmetric(
                                                      horizontal: 6, vertical: 2),
                                              decoration: BoxDecoration(
                                                color: Colors.orange.shade100,
                                                borderRadius:
                                                    BorderRadius.circular(4),
                                              ),
                                              child: Text(
                                                'No tel',
                                                style: TextStyle(
                                                  fontSize: 10,
                                                  color: Colors.orange.shade900,
                                                  fontWeight: FontWeight.w600,
                                                ),
                                              ),
                                            ),
                                        ],
                                      ),
                                      subtitle: Text(
                                        [
                                          a.ruoloDisplay.isNotEmpty
                                              ? a.ruoloDisplay
                                              : a.ruolo.toUpperCase(),
                                          if (a.scuolaNome != null &&
                                              a.scuolaNome!.isNotEmpty)
                                            a.scuolaNome!,
                                          if (hasPhone) a.telefono,
                                          if (giaPresente)
                                            'Già presente'
                                          else if (giaInLista)
                                            'Già in elenco',
                                        ].join(' • '),
                                        style: const TextStyle(fontSize: 11),
                                      ),
                                      onTap: () => _toggleAllievo(a),
                                    );
                                  },
                                ),
                        ),
                        if (selectedCount > 0) ...[
                          const SizedBox(height: 14),
                          const Divider(),
                          const SizedBox(height: 6),

                          // Opzione: aggiungere direttamente come presente
                          Material(
                            color: _aggiungiComePresente
                                ? Colors.teal.shade50
                                : Colors.grey.shade50,
                            shape: RoundedRectangleBorder(
                              borderRadius: BorderRadius.circular(8),
                              side: BorderSide(
                                color: _aggiungiComePresente
                                    ? Colors.teal.shade300
                                    : Colors.grey.shade300,
                              ),
                            ),
                            child: Padding(
                              padding: const EdgeInsets.symmetric(
                                  horizontal: 10, vertical: 4),
                              child: CheckboxListTile(
                                value: _aggiungiComePresente,
                                onChanged: (val) => setState(() =>
                                    _aggiungiComePresente = val ?? false),
                                dense: true,
                                contentPadding: EdgeInsets.zero,
                                controlAffinity: ListTileControlAffinity.leading,
                                title: Row(
                                  children: [
                                    Icon(
                                      _aggiungiComePresente
                                          ? Icons.check_circle
                                          : Icons.check_circle_outline,
                                      size: 18,
                                      color: _aggiungiComePresente
                                          ? Colors.teal.shade700
                                          : Colors.grey,
                                    ),
                                    const SizedBox(width: 8),
                                    const Expanded(
                                      child: Text(
                                        'Aggiungi come presente',
                                        style: TextStyle(
                                          fontSize: 12,
                                          fontWeight: FontWeight.bold,
                                        ),
                                      ),
                                    ),
                                  ],
                                ),
                                subtitle: Text(
                                  _aggiungiComePresente
                                      ? 'Il Jolly verrà inserito direttamente come PRESENTE alla lezione.'
                                      : 'Il Jolly verrà inserito tra le presenze in attesa di risposta.',
                                  style: TextStyle(
                                    fontSize: 11,
                                    color: _aggiungiComePresente
                                        ? Colors.teal.shade900
                                        : Colors.blueGrey.shade800,
                                  ),
                                ),
                              ),
                            ),
                          ),
                          const SizedBox(height: 8),

                          // Opzione: inviare o non inviare WhatsApp
                          Material(
                            color: _inviaWhatsapp
                                ? Colors.green.shade50
                                : Colors.blueGrey.shade50,
                            shape: RoundedRectangleBorder(
                              borderRadius: BorderRadius.circular(8),
                              side: BorderSide(
                                color: _inviaWhatsapp
                                    ? Colors.green.shade300
                                    : Colors.blueGrey.shade200,
                              ),
                            ),
                            child: Padding(
                              padding: const EdgeInsets.symmetric(
                                  horizontal: 10, vertical: 4),
                              child: CheckboxListTile(
                                value: _inviaWhatsapp,
                                onChanged: (val) =>
                                    setState(() => _inviaWhatsapp = val ?? true),
                                dense: true,
                                contentPadding: EdgeInsets.zero,
                                controlAffinity: ListTileControlAffinity.leading,
                                title: Row(
                                  children: [
                                    Icon(
                                      _inviaWhatsapp
                                          ? Icons.chat
                                          : Icons.chat_bubble_outline,
                                      size: 18,
                                      color: _inviaWhatsapp
                                          ? const Color(0xFF25D366)
                                          : Colors.grey,
                                    ),
                                    const SizedBox(width: 8),
                                    const Expanded(
                                      child: Text(
                                        'Invia messaggio di richiesta disponibilità via WhatsApp',
                                        style: TextStyle(
                                          fontSize: 12,
                                          fontWeight: FontWeight.bold,
                                        ),
                                      ),
                                    ),
                                  ],
                                ),
                                subtitle: Text(
                                  _inviaWhatsapp
                                      ? 'I Jolly verranno inseriti tra le presenze in attesa e riceveranno il messaggio WhatsApp.'
                                      : 'I Jolly verranno inseriti tra le presenze in attesa di risposta SENZA inviare messaggi WhatsApp.',
                                  style: TextStyle(
                                    fontSize: 11,
                                    color: _inviaWhatsapp
                                        ? Colors.green.shade900
                                        : Colors.blueGrey.shade800,
                                  ),
                                ),
                              ),
                            ),
                          ),

                          const SizedBox(height: 10),

                          if (_inviaWhatsapp) ...[
                            if (withPhoneCount == 0)
                              Container(
                                padding: const EdgeInsets.all(8),
                                decoration: BoxDecoration(
                                  color: Colors.orange.shade50,
                                  borderRadius: BorderRadius.circular(6),
                                  border:
                                      Border.all(color: Colors.orange.shade300),
                                ),
                                child: Row(
                                  children: [
                                    Icon(Icons.warning_amber_rounded,
                                        size: 18,
                                        color: Colors.orange.shade800),
                                    const SizedBox(width: 8),
                                    Expanded(
                                      child: Text(
                                        'Nessun allievo selezionato ha un numero di telefono registrato: verranno aggiunti senza invio WhatsApp.',
                                        style: TextStyle(
                                          fontSize: 11,
                                          color: Colors.orange.shade900,
                                          fontWeight: FontWeight.w500,
                                        ),
                                      ),
                                    ),
                                  ],
                                ),
                              )
                            else ...[
                              Row(
                                children: [
                                  const Icon(Icons.edit_note,
                                      size: 18, color: Color(0xFF25D366)),
                                  const SizedBox(width: 6),
                                  Expanded(
                                    child: Text(
                                      selectedCount == 1
                                          ? 'Testo messaggio per ${_selectedAllievi.values.first.nomeCompleto}:'
                                          : 'Testo messaggio WhatsApp ($withPhoneCount destinatari con numero valido):',
                                      style: const TextStyle(
                                        fontSize: 12,
                                        fontWeight: FontWeight.w600,
                                        color: Colors.black87,
                                      ),
                                    ),
                                  ),
                                ],
                              ),
                              const SizedBox(height: 6),
                              TextField(
                                controller: _messageController,
                                maxLines: 3,
                                decoration: InputDecoration(
                                  labelText: 'Testo messaggio (modificabile)',
                                  hintText: 'Usa {nickname} per il nome e {orario} per l\'ora...',
                                  border: OutlineInputBorder(
                                      borderRadius: BorderRadius.circular(8)),
                                  filled: true,
                                  fillColor: Colors.grey.shade50,
                                  helperText: selectedCount > 1
                                      ? 'I segnaposti {nickname} e {orario} verranno sostituiti automaticamente per ogni singolo allievo.'
                                      : 'I segnaposti {nickname} e {orario} vengono popolati automaticamente per la lezione.',
                                  helperStyle: const TextStyle(fontSize: 10),
                                ),
                              ),
                              const SizedBox(height: 6),
                              Wrap(
                                spacing: 6,
                                runSpacing: 4,
                                crossAxisAlignment: WrapCrossAlignment.center,
                                children: [
                                  const Text('Tag disponibili:',
                                      style: TextStyle(
                                          fontSize: 10, color: Colors.grey)),
                                  ActionChip(
                                    avatar: const Icon(Icons.add, size: 12),
                                    label: const Text('{nickname}',
                                        style: TextStyle(fontSize: 11)),
                                    visualDensity: VisualDensity.compact,
                                    onPressed: () {
                                      final text = _messageController.text;
                                      final sel = _messageController.selection;
                                      if (sel.isValid && sel.start >= 0) {
                                        final newText = text.replaceRange(
                                            sel.start, sel.end, '{nickname}');
                                        _messageController.value =
                                            TextEditingValue(
                                          text: newText,
                                          selection: TextSelection.collapsed(
                                              offset: sel.start + 10),
                                        );
                                      } else {
                                        _messageController.text +=
                                            ' {nickname}';
                                      }
                                      setState(() {});
                                    },
                                  ),
                                  ActionChip(
                                    avatar: const Icon(Icons.add, size: 12),
                                    label: const Text('{orario}',
                                        style: TextStyle(fontSize: 11)),
                                    visualDensity: VisualDensity.compact,
                                    onPressed: () {
                                      final text = _messageController.text;
                                      final sel = _messageController.selection;
                                      if (sel.isValid && sel.start >= 0) {
                                        final newText = text.replaceRange(
                                            sel.start, sel.end, '{orario}');
                                        _messageController.value =
                                            TextEditingValue(
                                          text: newText,
                                          selection: TextSelection.collapsed(
                                              offset: sel.start + 8),
                                        );
                                      } else {
                                        _messageController.text += ' {orario}';
                                      }
                                      setState(() {});
                                    },
                                  ),
                                ],
                              ),
                              if (selectedCount > 1) ...[
                                const SizedBox(height: 8),
                                Container(
                                  width: double.infinity,
                                  padding: const EdgeInsets.symmetric(
                                      horizontal: 10, vertical: 8),
                                  decoration: BoxDecoration(
                                    color: const Color(0xFFDCF8C6)
                                        .withOpacity(0.5),
                                    borderRadius: BorderRadius.circular(8),
                                    border: Border.all(
                                        color: Colors.green.shade300),
                                  ),
                                  child: Column(
                                    crossAxisAlignment:
                                        CrossAxisAlignment.start,
                                    children: [
                                      Row(
                                        children: [
                                          const Icon(Icons.preview,
                                              size: 14,
                                              color: Color(0xFF128C7E)),
                                          const SizedBox(width: 4),
                                          Expanded(
                                            child: Text(
                                              'Anteprima per ${_selectedAllievi.values.first.nomeCompleto} (+ altri ${selectedCount - 1} allievi con rispettivo nome):',
                                              style: TextStyle(
                                                fontSize: 10,
                                                fontWeight: FontWeight.bold,
                                                color: Colors.green.shade900,
                                              ),
                                            ),
                                          ),
                                        ],
                                      ),
                                      const SizedBox(height: 4),
                                      Text(
                                        _buildPreviewFor(
                                          _selectedAllievi.values.first,
                                          customText: _messageController.text,
                                        ),
                                        style: const TextStyle(
                                          fontSize: 11,
                                          color: Colors.black87,
                                        ),
                                      ),
                                    ],
                                  ),
                                ),
                              ],
                              if (withoutPhoneCount > 0)
                                Padding(
                                  padding: const EdgeInsets.only(top: 4),
                                  child: Text(
                                    'Nota: $withoutPhoneCount allievi senza telefono verranno aggiunti senza messaggio WhatsApp.',
                                    style: TextStyle(
                                        fontSize: 10,
                                        color: Colors.orange.shade800),
                                  ),
                                ),
                            ],
                          ] else ...[
                            Container(
                              padding: const EdgeInsets.all(10),
                              decoration: BoxDecoration(
                                color: Colors.blue.shade50,
                                borderRadius: BorderRadius.circular(8),
                                border: Border.all(color: Colors.blue.shade200),
                              ),
                              child: Row(
                                children: [
                                  Icon(Icons.info_outline,
                                      size: 20, color: Colors.blue.shade800),
                                  const SizedBox(width: 8),
                                  Expanded(
                                    child: Text(
                                      _aggiungiComePresente
                                          ? (selectedCount == 1
                                              ? '${_selectedAllievi.values.first.nomeCompleto} verrà inserito tra le presenze come Jolly PRESENTE.'
                                              : '$selectedCount allievi selezionati verranno inseriti tra le presenze come Jolly PRESENTI.')
                                          : (selectedCount == 1
                                              ? '${_selectedAllievi.values.first.nomeCompleto} verrà inserito tra le presenze come Jolly "In attesa di risposta".'
                                              : '$selectedCount allievi selezionati verranno inseriti tra le presenze come Jolly "In attesa di risposta".'),
                                      style: TextStyle(
                                        fontSize: 12,
                                        fontWeight: FontWeight.w500,
                                        color: Colors.blue.shade900,
                                      ),
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ],
                        ],
                      ],
                    ),
                  ),
      ),
      actions: [
        TextButton(
          onPressed: _submitting ? null : () => Navigator.pop(context),
          child: const Text('Annulla'),
        ),
        // Pulsante 1: Aggiungi in Attesa / come Presente (senza WhatsApp)
        OutlinedButton.icon(
          style: OutlinedButton.styleFrom(
            foregroundColor: _aggiungiComePresente
                ? Colors.teal.shade800
                : Colors.amber.shade900,
            side: BorderSide(
              color: _aggiungiComePresente
                  ? Colors.teal.shade600
                  : Colors.amber.shade700,
            ),
            padding: EdgeInsets.symmetric(horizontal: isMobile ? 8 : 12, vertical: 8),
          ),
          icon: Icon(
            _aggiungiComePresente ? Icons.check_circle_outline : Icons.person_add,
            size: 16,
          ),
          label: Text(
            _submitting && !_inviaWhatsapp
                ? 'Salvataggio...'
                : (_aggiungiComePresente
                    ? (selectedCount > 1
                        ? 'Aggiungi ($selectedCount) come Presenti'
                        : 'Aggiungi come Presente')
                    : (selectedCount > 1
                        ? 'Aggiungi ($selectedCount) in Attesa'
                        : 'Aggiungi in Attesa')),
            style: const TextStyle(fontSize: 12),
          ),
          onPressed: (_submitting || _loading || selectedCount == 0)
              ? null
              : () => _submit(forceInviaWhatsapp: false),
        ),
        // Pulsante 2: Aggiungi e Invia WhatsApp
        ElevatedButton.icon(
          style: ElevatedButton.styleFrom(
            backgroundColor: (_inviaWhatsapp && withPhoneCount > 0)
                ? Colors.green.shade700
                : Colors.grey.shade500,
            foregroundColor: Colors.white,
            padding: EdgeInsets.symmetric(horizontal: isMobile ? 8 : 12, vertical: 8),
          ),
          icon: _submitting && _inviaWhatsapp
              ? const SizedBox(
                  width: 14,
                  height: 14,
                  child: CircularProgressIndicator(color: Colors.white, strokeWidth: 2),
                )
              : const Icon(Icons.send, size: 16),
          label: Text(
            _submitting && _inviaWhatsapp
                ? 'Invio in corso...'
                : (selectedCount > 1
                    ? 'Aggiungi ($selectedCount) e Invia WhatsApp'
                    : 'Aggiungi e Invia WhatsApp'),
            style: const TextStyle(fontSize: 12),
          ),
          onPressed: (_submitting || _loading || selectedCount == 0 || withPhoneCount == 0)
              ? null
              : () => _submit(forceInviaWhatsapp: true),
        ),
      ],
    );
  }
}
