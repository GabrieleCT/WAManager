from rest_framework import serializers
from .models import (
    GoogleContactsSyncLog,
    Scuola, Corso, Argomento, Allievo, Jolly, Lezione,
    Presenza, Pagamento, MessageTemplate, MessageLog, Match, RecurringSchedule,
    SondaggioMattutinoConfig, GeminiLog, DocumentTemplate,
    ContatoreRicevute, Ricevuta, GoogleDriveConfig, GoogleContactsConfig, MovimentoPrimaNota, CategoriaBilancio,
    ConfigurazioneASD, MembroDirettivo, Socio, CategoriaSocio, MotivoCessazione, OrigineSocio,
    ConvocazioneAssemblea, ConvocazioneAllegato
)
from .wa_client import resolve_group_link


def normalize_and_resolve_whatsapp_group(value: str) -> str:
    """
    Se l'utente fornisce un link di invito (es. https://chat.whatsapp.com/...)
    o un codice d'invito WhatsApp, interroga il Gateway per risalire al JID reale
    del gruppo (es. 120363... @g.us) prima del salvataggio.
    """
    val = (value or '').strip()
    if not val:
        return ''

    # Rimuovi query parameter se presenti (es. ?mode=...)
    if '?' in val:
        val = val.split('?')[0].trim()

    # Se è già un JID reale numerico (es. 120363421055382619@g.us o con trattino -)
    clean_val = val.replace('@g.us', '').strip()
    is_real_jid = (clean_val.startswith('120363') and clean_val.isdigit()) or ('-' in clean_val and not clean_val.startswith('http'))
    if is_real_jid:
        return val if val.endswith('@g.us') else f"{clean_val}@g.us"

    # Altrimenti risali al gruppo tramite link o codice d'invito
    res = resolve_group_link(val)
    if res.get('success') and res.get('groupId'):
        return res['groupId']

    err_msg = res.get('error') or "Impossibile risalire al gruppo WhatsApp dal link d'invito fornito. Verifica che sia valido e attivo."
    raise serializers.ValidationError(err_msg)


def get_trimestre_corrente_corso(corso):
    """
    Determina il codice trimestre in corso ('T1', 'T2', 'T3') per un corso,
    coerentemente con la logica della UI:
    - Se ci sono lezioni: il primo trimestre la cui ultima lezione non è ancora passata;
      se tutti sono conclusi, il trimestre successivo.
    - Altrimenti in base al mese corrente (Set-Dic -> T1, Gen-Mar -> T2, Apr-Giu -> T3).
    """
    import datetime
    import re
    from django.utils import timezone

    today = timezone.localdate()
    lezioni = list(corso.lezioni.all().order_by('data', 'id'))

    if lezioni:
        by_trimestre = {}
        for l in lezioni:
            titolo_lower = (l.titolo or '').lower()
            trim_num = None
            m = re.search(r'(\d+)\s*[°ª°]?\s*trimestre', l.titolo or '', re.IGNORECASE)
            if m:
                trim_num = int(m.group(1))
            elif 'primo trimestre' in titolo_lower:
                trim_num = 1
            elif 'secondo trimestre' in titolo_lower:
                trim_num = 2
            elif 'terzo trimestre' in titolo_lower:
                trim_num = 3
            elif l.data.month in (9, 10, 11, 12):
                trim_num = 1
            elif l.data.month in (1, 2, 3):
                trim_num = 2
            else:
                trim_num = 3

            key = f'T{min(max(trim_num, 1), 3)}'
            by_trimestre.setdefault(key, []).append(l)

        last_concluded = None
        for key in sorted(by_trimestre.keys()):
            last_date = by_trimestre[key][-1].data
            if today > last_date:
                last_concluded = key
            else:
                return key

        if last_concluded == 'T1':
            return 'T2'
        return 'T3'

    if today.month in (9, 10, 11, 12):
        return 'T1'
    if today.month in (1, 2, 3):
        return 'T2'
    if today.month in (4, 5, 6):
        return 'T3'
    return 'T1'


class ScuolaSerializer(serializers.ModelSerializer):
    corsi_count = serializers.IntegerField(source='corsi.count', read_only=True)
    allievi_count = serializers.SerializerMethodField()
    prospects_count = serializers.SerializerMethodField()
    paganti_count = serializers.SerializerMethodField()

    class Meta:
        model = Scuola
        fields = [
            'id', 'nome', 'sede', 'gruppo_whatsapp', 'corsi_count',
            'allievi_count', 'prospects_count', 'paganti_count'
        ]

    def get_allievi_count(self, obj):
        return Allievo.objects.filter(corso__scuola=obj, is_prospect=False).count()

    def get_prospects_count(self, obj):
        return Allievo.objects.filter(corso__scuola=obj, is_prospect=True).count()

    def get_paganti_count(self, obj):
        paganti_ids = set()
        for c in obj.corsi.all():
            trim = get_trimestre_corrente_corso(c)
            paganti_ids.update(
                Pagamento.objects.filter(corso=c, trimestre=trim).values_list('allievo_id', flat=True)
            )
        return len(paganti_ids)

    def validate_gruppo_whatsapp(self, value):
        return normalize_and_resolve_whatsapp_group(value)



class CorsoSerializer(serializers.ModelSerializer):
    scuola_nome = serializers.CharField(source='scuola.nome', read_only=True)
    scuola_sede = serializers.CharField(source='scuola.sede', read_only=True)
    livello_display = serializers.CharField(source='get_livello_display', read_only=True)
    giorno_settimana_display = serializers.CharField(source='get_giorno_settimana_display', read_only=True)
    allievi_count = serializers.SerializerMethodField()
    prospects_count = serializers.SerializerMethodField()
    paganti_count = serializers.SerializerMethodField()
    leaders_count = serializers.SerializerMethodField()
    followers_count = serializers.SerializerMethodField()
    jolly_necessari = serializers.SerializerMethodField()
    lezioni_fatte = serializers.SerializerMethodField()

    class Meta:
        model = Corso
        fields = [
            'id', 'scuola', 'scuola_nome', 'scuola_sede', 'livello',
            'livello_display', 'giorno_settimana', 'giorno_settimana_display',
            'orario', 'anno_accademico', 'gruppo_whatsapp',
            'allievi_count', 'prospects_count', 'paganti_count',
            'leaders_count', 'followers_count', 'jolly_necessari', 'lezioni_fatte'
        ]

    def get_allievi_count(self, obj):
        return obj.allievi.filter(is_prospect=False).count()

    def get_prospects_count(self, obj):
        return obj.allievi.filter(is_prospect=True).count()

    def get_paganti_count(self, obj):
        trim = get_trimestre_corrente_corso(obj)
        return Pagamento.objects.filter(corso=obj, trimestre=trim).values('allievo').distinct().count()

    def get_leaders_count(self, obj):
        return obj.allievi.filter(ruolo='leader').count()

    def get_followers_count(self, obj):
        return obj.allievi.filter(ruolo='follower').count()

    def get_jolly_necessari(self, obj):
        leaders = self.get_leaders_count(obj)
        followers = self.get_followers_count(obj)
        return abs(leaders - followers)

    def get_lezioni_fatte(self, obj):
        from datetime import date
        today = date.today()
        return obj.lezioni.filter(data__lte=today).count()

    def to_internal_value(self, data):
        if isinstance(data, dict) and 'giorno_settimana' in data and data['giorno_settimana']:
            val = str(data['giorno_settimana']).strip().upper()
            mapping = {
                'LUNEDÌ': 'LUNEDI',
                'LUNEDI': 'LUNEDI',
                'MARTEDÌ': 'MARTEDI',
                'MARTEDI': 'MARTEDI',
                'MERCOLEDÌ': 'MERCOLEDI',
                'MERCOLEDI': 'MERCOLEDI',
                'GIOVEDÌ': 'GIOVEDI',
                'GIOVEDI': 'GIOVEDI',
                'VENERDÌ': 'VENERDI',
                'VENERDI': 'VENERDI',
                'SABATO': 'SABATO',
                'DOMENICA': 'DOMENICA',
            }
            data = data.copy()
            data['giorno_settimana'] = mapping.get(val, val)
        return super().to_internal_value(data)

    def validate_gruppo_whatsapp(self, value):
        return normalize_and_resolve_whatsapp_group(value)



class ArgomentoSerializer(serializers.ModelSerializer):
    livello_display = serializers.CharField(source='get_livello_display', read_only=True)

    class Meta:
        model = Argomento
        fields = ['id', 'titolo', 'descrizione', 'livello', 'livello_display', 'ordine']


class AllievoSerializer(serializers.ModelSerializer):
    corso_descrizione = serializers.SerializerMethodField()
    scuola_id = serializers.UUIDField(source='corso.scuola.id', read_only=True)
    scuola_nome = serializers.CharField(source='corso.scuola.nome', read_only=True)
    ruolo_display = serializers.CharField(source='get_ruolo_display', read_only=True)
    livello_display = serializers.CharField(source='get_livello_display', read_only=True)
    recensione_display = serializers.CharField(source='get_recensione_display', read_only=True)
    partner_nome = serializers.CharField(source='partner.nome', read_only=True)
    partner_cognome = serializers.CharField(source='partner.cognome', read_only=True)
    corso_gruppo_whatsapp = serializers.CharField(source='corso.gruppo_whatsapp', read_only=True)
    corso_has_whatsapp = serializers.SerializerMethodField()
    nickname = serializers.CharField(required=False, allow_blank=True, default='')
    telefono = serializers.CharField(required=False, allow_blank=True, default='')
    email = serializers.EmailField(required=False, allow_blank=True, default='')
    data_nascita = serializers.DateField(required=False, allow_null=True)
    comune_nascita = serializers.CharField(required=False, allow_blank=True, default='')
    provincia_nascita = serializers.CharField(required=False, allow_blank=True, default='')
    codice_fiscale = serializers.CharField(required=False, allow_blank=True, default='')
    indirizzo_residenza = serializers.CharField(required=False, allow_blank=True, default='')
    comune_residenza = serializers.CharField(required=False, allow_blank=True, default='')
    provincia_residenza = serializers.CharField(required=False, allow_blank=True, default='')
    numero_tessera_acsi = serializers.CharField(required=False, allow_blank=True, default='')
    numero_tessera = serializers.CharField(source='numero_tessera_acsi', required=False, allow_blank=True)
    tessera_associativa = serializers.CharField(required=False, allow_blank=True, default='')
    data_ammissione = serializers.DateField(required=False, allow_null=True)
    scadenza_certificato_medico = serializers.DateField(required=False, allow_null=True)
    stato_tessera = serializers.CharField(read_only=True)

    class Meta:
        model = Allievo
        fields = [
            'id', 'nome', 'cognome', 'nickname', 'ruolo', 'ruolo_display',
            'telefono', 'corso', 'corso_descrizione', 'scuola_id', 'scuola_nome',
            'recensione', 'recensione_display', 'livello', 'livello_display',
            'is_active', 'is_prospect', 'note', 'partner', 'partner_nome', 'partner_cognome',
            'in_gruppo_scuola_whatsapp', 'in_gruppo_corso_whatsapp',
            'corso_gruppo_whatsapp', 'corso_has_whatsapp',
            'email', 'data_nascita', 'comune_nascita', 'provincia_nascita', 'codice_fiscale',
            'indirizzo_residenza', 'comune_residenza', 'provincia_residenza',
            'numero_tessera_acsi', 'numero_tessera', 'tessera_associativa', 'data_ammissione',
            'scadenza_certificato_medico', 'tesserato_altra_asd', 'stato_tessera', 'google_contact_id',
            'created_at', 'updated_at'
        ]

    def to_internal_value(self, data):
        if isinstance(data, dict):
            data = data.copy()
            if 'nickname' in data and data['nickname'] is None:
                data['nickname'] = ''
            if 'telefono' in data and data['telefono'] is None:
                data['telefono'] = ''
            if 'email' in data:
                if data['email'] is None:
                    data['email'] = ''
                else:
                    data['email'] = str(data['email']).replace(' ', '').strip().lower()
            if data.get('data_nascita') == '':
                data['data_nascita'] = None
            if 'comune_nascita' in data and data['comune_nascita'] is None:
                data['comune_nascita'] = ''
            if 'provincia_nascita' in data and data['provincia_nascita'] is None:
                data['provincia_nascita'] = ''
            if 'codice_fiscale' in data:
                if data['codice_fiscale'] is None:
                    data['codice_fiscale'] = ''
                else:
                    data['codice_fiscale'] = str(data['codice_fiscale']).strip().upper()
            if 'indirizzo_residenza' in data and data['indirizzo_residenza'] is None:
                data['indirizzo_residenza'] = ''
            if 'comune_residenza' in data and data['comune_residenza'] is None:
                data['comune_residenza'] = ''
            if 'provincia_residenza' in data and data['provincia_residenza'] is None:
                data['provincia_residenza'] = ''
            if 'numero_tessera_acsi' in data:
                if data['numero_tessera_acsi'] is None:
                    data['numero_tessera_acsi'] = ''
            elif 'numero_tessera' in data:
                data['numero_tessera_acsi'] = data['numero_tessera'] or ''
            if 'tessera_associativa' in data:
                if data['tessera_associativa'] is None:
                    data['tessera_associativa'] = ''
                else:
                    data['tessera_associativa'] = str(data['tessera_associativa']).strip()
            if data.get('tesserato_altra_asd') in [True, 'true', 'True', 1, '1']:
                data['tesserato_altra_asd'] = True
                data['numero_tessera_acsi'] = ''
                data['numero_tessera'] = ''
            if data.get('data_ammissione') == '':
                data['data_ammissione'] = None
            if data.get('scadenza_certificato_medico') == '':
                data['scadenza_certificato_medico'] = None
        return super().to_internal_value(data)

    def validate_tessera_associativa(self, value):
        val = (value or '').strip()
        if not val:
            return ''
        qs = Allievo.objects.filter(tessera_associativa__iexact=val)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            altro = qs.first()
            raise serializers.ValidationError(
                f"Il numero di tessera associativa '{val}' è già assegnato a {altro.nome} {altro.cognome}."
            )
        return val

    def create(self, validated_data):
        if not validated_data.get('is_prospect') and not validated_data.get('tessera_associativa'):
            validated_data['tessera_associativa'] = Allievo.get_next_tessera_associativa()
        return super().create(validated_data)

    def get_corso_descrizione(self, obj):
        if obj.corso:
            return f"{obj.corso.scuola.nome} - {obj.corso.get_livello_display()} ({obj.corso.orario.strftime('%H:%M')})"
        return None

    def get_corso_has_whatsapp(self, obj):
        return bool(obj.corso and obj.corso.gruppo_whatsapp and obj.corso.gruppo_whatsapp.strip())



class JollySerializer(serializers.ModelSerializer):
    allievo_nome = serializers.CharField(source='allievo.__str__', read_only=True)
    allievo_telefono = serializers.CharField(source='allievo.telefono', read_only=True)
    allievo_ruolo = serializers.CharField(source='allievo.ruolo', read_only=True)
    allievo_ruolo_display = serializers.CharField(source='allievo.get_ruolo_display', read_only=True)
    allievo_livello = serializers.CharField(source='allievo.livello', read_only=True)
    nickname = serializers.SerializerMethodField()

    def get_nickname(self, obj):
        if obj.allievo:
            nick = (obj.allievo.nickname or '').strip()
            if nick:
                return nick
            return (obj.allievo.nome or '').strip()
        return ''

    class Meta:
        model = Jolly
        fields = [
            'id', 'allievo', 'nickname', 'allievo_nome', 'allievo_telefono',
            'allievo_ruolo', 'allievo_ruolo_display', 'allievo_livello', 'priorita'
        ]


class LezioneSerializer(serializers.ModelSerializer):
    corso_descrizione = serializers.SerializerMethodField()
    corso_orario = serializers.SerializerMethodField()
    scuola_id = serializers.UUIDField(source='corso.scuola.id', read_only=True)
    scuola_nome = serializers.CharField(source='corso.scuola.nome', read_only=True)
    argomento_titolo = serializers.CharField(source='argomento.titolo', read_only=True)
    presenze_totali = serializers.IntegerField(source='presenze.count', read_only=True)
    presenti_count = serializers.SerializerMethodField()
    presenti_leader = serializers.SerializerMethodField()
    presenti_follower = serializers.SerializerMethodField()

    class Meta:
        model = Lezione
        fields = [
            'id', 'corso', 'corso_descrizione', 'corso_orario', 'scuola_id', 'scuola_nome',
            'data', 'titolo', 'argomento', 'argomento_titolo',
            'presenze_totali', 'presenti_count', 'presenti_leader', 'presenti_follower'
        ]

    def to_internal_value(self, data):
        if isinstance(data, dict):
            data = data.copy()
            if data.get('argomento') == '':
                data['argomento'] = None
        return super().to_internal_value(data)

    def get_corso_descrizione(self, obj):
        return str(obj.corso)

    def get_corso_orario(self, obj):
        if obj.corso and obj.corso.orario:
            if hasattr(obj.corso.orario, 'strftime'):
                return obj.corso.orario.strftime('%H:%M')
            return str(obj.corso.orario)[:5]
        return ""

    def get_presenti_count(self, obj):
        return obj.presenze.filter(presente=True).count()

    def get_presenti_leader(self, obj):
        return obj.presenze.filter(presente=True, allievo__ruolo='leader').count()

    def get_presenti_follower(self, obj):
        return obj.presenze.filter(presente=True, allievo__ruolo='follower').count()


class PresenzaSerializer(serializers.ModelSerializer):
    allievo_nome = serializers.SerializerMethodField()
    allievo_nome_solo = serializers.CharField(source='allievo.nome', read_only=True)
    allievo_cognome = serializers.CharField(source='allievo.cognome', read_only=True)
    allievo_nickname = serializers.CharField(source='allievo.nickname', read_only=True)
    allievo_ruolo = serializers.CharField(source='allievo.ruolo', read_only=True)
    allievo_telefono = serializers.CharField(source='allievo.telefono', read_only=True)
    allievo_is_prospect = serializers.BooleanField(source='allievo.is_prospect', read_only=True)
    allievo_partner_id = serializers.UUIDField(source='allievo.partner.id', read_only=True)
    allievo_partner_nome = serializers.SerializerMethodField()
    is_jolly = serializers.SerializerMethodField()

    def get_allievo_nome(self, obj):
        if obj.allievo:
            return f"{obj.allievo.nome} {obj.allievo.cognome}".strip()
        return ""

    def get_allievo_partner_nome(self, obj):
        if obj.allievo and obj.allievo.partner:
            return f"{obj.allievo.partner.nome} {obj.allievo.partner.cognome}".strip()
        return None

    def get_is_jolly(self, obj):
        return bool(getattr(obj, 'is_jolly', False))

    lezione_data = serializers.DateField(source='lezione.data', read_only=True)

    class Meta:
        model = Presenza
        fields = [
            'id', 'lezione', 'lezione_data', 'allievo',
            'allievo_nome', 'allievo_nome_solo', 'allievo_cognome', 'allievo_nickname',
            'allievo_ruolo', 'allievo_telefono', 'allievo_is_prospect',
            'allievo_partner_id', 'allievo_partner_nome',
            'is_jolly', 'presente', 'fonte', 'sollecito_inviato', 'sollecito_inviato_at', 'timestamp'
        ]


class PagamentoSerializer(serializers.ModelSerializer):
    allievo_nome = serializers.CharField(source='allievo.__str__', read_only=True)
    allievo_nome_solo = serializers.CharField(source='allievo.nome', read_only=True)
    allievo_cognome = serializers.CharField(source='allievo.cognome', read_only=True)
    corso_descrizione = serializers.CharField(source='corso.__str__', read_only=True)
    scuola_id = serializers.UUIDField(source='corso.scuola.id', read_only=True)
    scuola_nome = serializers.CharField(source='corso.scuola.nome', read_only=True)
    trimestre_display = serializers.CharField(source='get_trimestre_display', read_only=True)
    has_ricevuta = serializers.SerializerMethodField()
    ricevuta_id = serializers.SerializerMethodField()
    ricevuta_numero = serializers.SerializerMethodField()

    class Meta:
        model = Pagamento
        fields = [
            'id', 'allievo', 'allievo_nome', 'allievo_nome_solo', 'allievo_cognome',
            'corso', 'corso_descrizione',
            'scuola_id', 'scuola_nome', 'importo', 'trimestre',
            'trimestre_display', 'data_pagamento', 'causale', 'note',
            'has_ricevuta', 'ricevuta_id', 'ricevuta_numero'
        ]

    def get_has_ricevuta(self, obj):
        # Utilizza la cache prefetched se disponibile
        if hasattr(obj, '_prefetched_objects_cache') and 'ricevute' in obj._prefetched_objects_cache:
            return len(obj.ricevute.all()) > 0
        return obj.ricevute.exists()

    def get_ricevuta_id(self, obj):
        if hasattr(obj, '_prefetched_objects_cache') and 'ricevute' in obj._prefetched_objects_cache:
            r = next(iter(obj.ricevute.all()), None)
        else:
            r = obj.ricevute.first()
        return str(r.id) if r else None

    def get_ricevuta_numero(self, obj):
        if hasattr(obj, '_prefetched_objects_cache') and 'ricevute' in obj._prefetched_objects_cache:
            r = next(iter(obj.ricevute.all()), None)
        else:
            r = obj.ricevute.first()
        return r.numero_display if r else None


class MessageTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = MessageTemplate
        fields = ['id', 'name', 'body']


class MessageLogSerializer(serializers.ModelSerializer):
    template_name = serializers.CharField(source='template.name', read_only=True)
    lezione_data = serializers.DateField(source='lezione.data', read_only=True)

    class Meta:
        model = MessageLog
        fields = [
            'id', 'lezione', 'lezione_data', 'template', 'template_name',
            'status', 'rendered_text', 'error_message', 'timestamp'
        ]


class MatchSerializer(serializers.ModelSerializer):
    leader_nome = serializers.CharField(source='leader.__str__', read_only=True)
    follower_nome = serializers.CharField(source='follower.__str__', read_only=True)

    class Meta:
        model = Match
        fields = [
            'id', 'lezione', 'leader', 'leader_nome',
            'follower', 'follower_nome', 'is_rotation'
        ]


class RecurringScheduleSerializer(serializers.ModelSerializer):
    corso_descrizione = serializers.CharField(source='corso.__str__', read_only=True)

    class Meta:
        model = RecurringSchedule
        fields = [
            'id', 'corso', 'corso_descrizione', 'days_of_week', 'time',
            'start_date', 'end_date', 'rsvp_days_before', 'rsvp_time',
            'match_days_before', 'match_time', 'rsvp_mode',
            'gemini_api_key', 'debug_mode',
            'gemini_monitoring_active', 'gemini_time_start', 'gemini_time_end',
            'gemini_only_course_days', 'gemini_custom_days'
        ]


class SondaggioMattutinoConfigSerializer(serializers.ModelSerializer):
    corso_nome = serializers.CharField(source='corso.__str__', read_only=True)
    scuola_nome = serializers.CharField(source='corso.scuola.nome', read_only=True)

    class Meta:
        model = SondaggioMattutinoConfig
        fields = [
            'id', 'corso', 'corso_nome', 'scuola_nome',
            'orario', 'giorni_settimana', 'testo',
            'is_poll', 'poll_opzione_1', 'poll_opzione_2',
            'ore_ascolto_risposte', 'is_active',
            'sollecito_attivo', 'sollecito_orario', 'sollecito_ore_attesa', 'sollecito_testo',
            'jolly_testo', 'modulo_tesseramento_testo', 'ricevuta_testo', 'istruzioni_pagamento_testo',
            'created_at', 'updated_at'
        ]

class GeminiLogSerializer(serializers.ModelSerializer):
    allievo_nome = serializers.SerializerMethodField()
    lezione_descrizione = serializers.CharField(source='lezione.__str__', read_only=True)
    corso_nome = serializers.SerializerMethodField()
    partner_nome = serializers.SerializerMethodField()
    presenze_segnate = serializers.SerializerMethodField()
    timestamp_display = serializers.SerializerMethodField()

    class Meta:
        model = GeminiLog
        fields = [
            'id', 'timestamp', 'timestamp_display', 'allievo', 'allievo_nome', 'corso', 'corso_nome',
            'gruppo_whatsapp', 'mittente', 'lezione', 'lezione_descrizione',
            'testo_originale', 'chiamata_ai', 'risposta_ai', 'esito_interpretato',
            'azione_presenze', 'partner_coinvolto', 'partner_nome', 'presenze_segnate'
        ]

    def get_timestamp_display(self, obj):
        if not obj.timestamp:
            return '-'
        from django.utils import timezone
        local_dt = timezone.localtime(obj.timestamp)
        return local_dt.strftime('%d/%m/%Y %H:%M:%S')

    def get_allievo_nome(self, obj):
        if obj.allievo:
            return f"{obj.allievo.nome} {obj.allievo.cognome}"
        if obj.mittente:
            return obj.mittente
        return "Mittente non registrato"

    def get_corso_nome(self, obj):
        c = obj.corso or (obj.lezione.corso if obj.lezione else None)
        if c:
            orario_str = c.orario.strftime('%H:%M') if c.orario else ''
            return f"{c.scuola.nome} {c.get_livello_display()} {orario_str}".strip()
        return obj.gruppo_whatsapp or ""

    def get_partner_nome(self, obj):
        if obj.partner_coinvolto:
            return f"{obj.partner_coinvolto.nome} {obj.partner_coinvolto.cognome}"
        if obj.allievo and obj.allievo.partner:
            return f"{obj.allievo.partner.nome} {obj.allievo.partner.cognome}"
        return ""

    def get_presenze_segnate(self, obj):
        esito = (obj.esito_interpretato or '').upper()
        if not obj.allievo:
            return "Nessuna (allievo non censito)"
        allievo_str = f"{obj.allievo.nome} {obj.allievo.cognome}"
        partner_str = ""
        if obj.partner_coinvolto:
            partner_str = f"{obj.partner_coinvolto.nome} {obj.partner_coinvolto.cognome}"
        elif obj.allievo.partner:
            partner_str = f"{obj.allievo.partner.nome} {obj.allievo.partner.cognome}"
            
        if "PRESENTE_COPPIA" in esito:
            return f"{allievo_str} & {partner_str}" if partner_str else f"{allievo_str} (partner non associato)"
        elif "PRESENTE_SINGOLO" in esito:
            return allievo_str
        elif "ASSENTE_COPPIA" in esito:
            return f"Assenti: {allievo_str} & {partner_str}" if partner_str else f"Assente: {allievo_str}"
        elif "ASSENTE_SINGOLO" in esito:
            return f"Assente: {allievo_str}"
        else:
            return "Nessuna"


class DocumentTemplateSerializer(serializers.ModelSerializer):
    filename = serializers.ReadOnlyField()
    file_size = serializers.ReadOnlyField()
    file_url = serializers.SerializerMethodField()

    class Meta:
        model = DocumentTemplate
        fields = [
            'id', 'chiave', 'nome', 'descrizione',
            'filename', 'file_size', 'file_url', 'updated_at'
        ]

    def get_file_url(self, obj):
        if obj.file and obj.file.name:
            return f"/api/document-templates/{obj.chiave}/file/"
        return None


class ContatoreRicevuteSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContatoreRicevute
        fields = ['id', 'anno', 'ultimo_numero', 'updated_at']


class RicevutaSerializer(serializers.ModelSerializer):
    numero = serializers.IntegerField(required=False, default=0)
    anno = serializers.IntegerField(required=False, default=0)
    numero_display = serializers.CharField(read_only=True)
    in_bilancio = serializers.BooleanField(read_only=True)
    allievo_nome = serializers.SerializerMethodField()
    allievo_telefono = serializers.SerializerMethodField()
    allievo_nickname = serializers.SerializerMethodField()

    class Meta:
        model = Ricevuta
        fields = [
            'id', 'numero', 'anno', 'data', 'intestatario',
            'causale', 'importo', 'note', 'allievo', 'allievo_nome',
            'allievo_telefono', 'allievo_nickname', 'pagamento', 'movimento_cassa',
            'in_bilancio', 'inviata_whatsapp', 'data_invio_whatsapp',
            'caricata_drive', 'data_caricamento_drive', 'drive_file_id',
            'numero_display', 'created_at', 'updated_at'
        ]
        validators = []

    def get_allievo_nome(self, obj):
        if obj.allievo:
            return f"{obj.allievo.nome} {obj.allievo.cognome}"
        return ''

    def get_allievo_telefono(self, obj):
        if obj.allievo and obj.allievo.telefono:
            return obj.allievo.telefono
        if obj.pagamento and obj.pagamento.allievo and obj.pagamento.allievo.telefono:
            return obj.pagamento.allievo.telefono
        if obj.intestatario:
            parts = obj.intestatario.strip().split()
            if len(parts) >= 2:
                allievo = Allievo.objects.filter(nome__iexact=parts[0], cognome__iexact=' '.join(parts[1:])).first()
                if allievo and allievo.telefono:
                    return allievo.telefono
        return ''

    def get_allievo_nickname(self, obj):
        if obj.allievo:
            nick = (obj.allievo.nickname or obj.allievo.nome or '').strip()
            if nick:
                return nick
        if obj.pagamento and obj.pagamento.allievo:
            nick = (obj.pagamento.allievo.nickname or obj.pagamento.allievo.nome or '').strip()
            if nick:
                return nick
        if obj.intestatario:
            parts = obj.intestatario.strip().split()
            if len(parts) >= 2:
                allievo = Allievo.objects.filter(nome__iexact=parts[0], cognome__iexact=' '.join(parts[1:])).first()
                if allievo:
                    return (allievo.nickname or allievo.nome or '').strip()
            elif len(parts) == 1:
                allievo = Allievo.objects.filter(nome__iexact=parts[0]).first()
                if allievo:
                    return (allievo.nickname or allievo.nome or '').strip()
            return parts[0] if parts else ''
        return ''

    def validate(self, attrs):
        numero = attrs.get('numero')
        anno = attrs.get('anno')
        instance = getattr(self, 'instance', None)
        target_anno = anno or (instance.anno if instance else None)
        target_numero = numero or (instance.numero if instance else None)

        if target_anno and target_numero and target_numero > 0:
            qs = Ricevuta.objects.filter(anno=target_anno, numero=target_numero)
            if instance:
                qs = qs.exclude(pk=instance.pk)
            if qs.exists():
                raise serializers.ValidationError(
                    {'numero': f"Esiste già una ricevuta N. {target_numero} per l'anno {target_anno}."}
                )
        return attrs


    def create(self, validated_data):
        from django.utils import timezone
        from django.db.models import Max

        data_emissione = validated_data.get('data') or timezone.now().date()
        anno = validated_data.get('anno')
        if not anno or anno <= 0:
            anno = data_emissione.year

        numero = validated_data.get('numero')
        if not numero or numero <= 0:
            contatore, _ = ContatoreRicevute.objects.get_or_create(
                anno=anno,
                defaults={'ultimo_numero': 0}
            )
            numero = contatore.ultimo_numero + 1
            while Ricevuta.objects.filter(anno=anno, numero=numero).exists():
                numero += 1
            contatore.ultimo_numero = numero
            contatore.save()
        else:
            contatore, _ = ContatoreRicevute.objects.get_or_create(
                anno=anno,
                defaults={'ultimo_numero': 0}
            )
            if numero > contatore.ultimo_numero:
                contatore.ultimo_numero = numero
                contatore.save()

        validated_data['anno'] = anno
        validated_data['numero'] = numero
        return super().create(validated_data)


class GoogleContactsConfigSerializer(serializers.ModelSerializer):
    is_connected = serializers.ReadOnlyField()
    has_client_secret = serializers.SerializerMethodField()

    def get_has_client_secret(self, obj):
        return bool(obj.client_secret)

    class Meta:
        model = GoogleContactsConfig
        fields = [
            'id', 'client_id', 'has_client_secret', 'is_connected',
            'user_email', 'user_name', 'sync_group_name', 'is_active',
            'last_sync_at', 'last_sync_status', 'last_sync_summary', 'last_test_status', 'last_test_message',
            'created_at', 'updated_at'
        ]


class GoogleDriveConfigSerializer(serializers.ModelSerializer):
    filename = serializers.ReadOnlyField()
    file_size = serializers.ReadOnlyField()
    is_configured = serializers.ReadOnlyField()
    is_sa_configured = serializers.ReadOnlyField()
    is_oauth_connected = serializers.ReadOnlyField()
    has_oauth_client_secret = serializers.SerializerMethodField()

    def get_has_oauth_client_secret(self, obj):
        return bool(obj.oauth_client_secret)

    class Meta:
        model = GoogleDriveConfig
        fields = [
            'id', 'auth_type', 'is_configured', 'is_sa_configured', 'is_oauth_connected',
            'oauth_client_id', 'oauth_user_email', 'oauth_user_name',
            'has_oauth_client_secret',
            'filename', 'file_size',
            'client_email', 'project_id', 'private_key_id',
            'folder_id', 'folder_ricevute_id', 'folder_ricevute_nome',
            'folder_tessere_id', 'folder_tessere_nome',
            'folder_verbali_id', 'folder_verbali_nome',
            'folder_verbali_direttivo_id', 'folder_verbali_direttivo_nome',
            'folder_libro_soci_id', 'folder_libro_soci_nome',
            'folder_certificati_id', 'folder_certificati_nome',
            'is_active', 'last_tested_at',
            'last_test_status', 'last_test_message',
            'created_at', 'updated_at'
        ]


class MovimentoPrimaNotaSerializer(serializers.ModelSerializer):
    tipo_display = serializers.CharField(source='get_tipo_display', read_only=True)

    class Meta:
        model = MovimentoPrimaNota
        fields = [
            'id', 'numero_progressivo', 'data', 'descrizione', 'categoria',
            'tipo', 'tipo_display', 'importo', 'note',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['id', 'numero_progressivo', 'created_at', 'updated_at']


class CategoriaBilancioSerializer(serializers.ModelSerializer):
    tipo_display = serializers.CharField(source='get_tipo_display', read_only=True)
    movimenti_count = serializers.SerializerMethodField()

    class Meta:
        model = CategoriaBilancio
        fields = [
            'id', 'nome', 'tipo', 'tipo_display', 'descrizione',
            'colore', 'ordine', 'movimenti_count',
            'created_at', 'updated_at'
        ]

    def get_movimenti_count(self, obj):
        return MovimentoPrimaNota.objects.filter(categoria=obj.nome, tipo=obj.tipo).count()


class ConfigurazioneASDSerializer(serializers.ModelSerializer):
    class Meta:
        model = ConfigurazioneASD
        fields = [
            'id', 'nome', 'codice_fiscale', 'partita_iva',
            'sede_legale', 'sede_operativa', 'telefono',
            'email', 'pec', 'sito_web', 'codice_affiliazione', 'iban',
            'created_at', 'updated_at'
        ]


class MembroDirettivoSerializer(serializers.ModelSerializer):
    ruolo_display = serializers.CharField(source='get_ruolo_display', read_only=True)
    nome_completo = serializers.CharField(read_only=True)
    has_firma = serializers.BooleanField(read_only=True)
    firma_url = serializers.CharField(read_only=True)

    class Meta:
        model = MembroDirettivo
        fields = [
            'id', 'ruolo', 'ruolo_display', 'nome', 'cognome',
            'nome_completo', 'codice_fiscale', 'data_nascita',
            'luogo_nascita', 'telefono', 'email', 'firma_url',
            'has_firma', 'ordine', 'created_at', 'updated_at'
        ]








class GoogleContactsSyncLogSerializer(serializers.ModelSerializer):
    timestamp_display = serializers.SerializerMethodField()

    class Meta:
        model = GoogleContactsSyncLog
        fields = [
            'id', 'timestamp', 'timestamp_display', 'status', 'action',
            'details', 'items_created', 'items_updated', 'items_deleted', 'errors_count'
        ]

    def get_timestamp_display(self, obj):
        return obj.timestamp.strftime('%d/%m/%Y %H:%M') if obj.timestamp else ''


class SocioSerializer(serializers.ModelSerializer):
    quota_associativa = serializers.DecimalField(
        max_digits=8, decimal_places=2, required=False, allow_null=True
    )
    categoria_display = serializers.CharField(source='get_categoria_display', read_only=True)
    motivo_cessazione_display = serializers.CharField(source='get_motivo_cessazione_display', read_only=True)
    origine_display = serializers.CharField(source='get_origine_display', read_only=True)
    allievo_nome_completo = serializers.SerializerMethodField()

    class Meta:
        model = Socio
        fields = [
            'id', 'numero_tessera', 'numero_tessera_acsi', 'cognome', 'nome',
            'data_nascita', 'luogo_nascita', 'codice_fiscale', 'indirizzo_residenza',
            'telefono', 'email', 'data_iscrizione', 'categoria', 'categoria_display',
            'quota_associativa', 'attivo', 'data_cessazione', 'motivo_cessazione',
            'motivo_cessazione_display', 'origine', 'origine_display', 'allievo',
            'allievo_nome_completo', 'created_at', 'updated_at'
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not (data.get('numero_tessera_acsi') or '').strip() and instance.allievo and instance.allievo.numero_tessera_acsi:
            data['numero_tessera_acsi'] = instance.allievo.numero_tessera_acsi.strip()
        return data

    def get_allievo_nome_completo(self, obj):
        if obj.allievo:
            return f"{obj.allievo.cognome} {obj.allievo.nome}"
        return None

    def validate(self, attrs):
        # Normalizzazioni
        if 'codice_fiscale' in attrs and attrs['codice_fiscale']:
            attrs['codice_fiscale'] = attrs['codice_fiscale'].strip().upper()
        if 'email' in attrs and attrs['email']:
            attrs['email'] = attrs['email'].strip().lower()
        if 'numero_tessera' in attrs and attrs['numero_tessera']:
            attrs['numero_tessera'] = attrs['numero_tessera'].strip()
        if 'quota_associativa' in attrs:
            if attrs['quota_associativa'] is None:
                from decimal import Decimal
                attrs['quota_associativa'] = Decimal('0.00')
        return attrs


class ConvocazioneAllegatoSerializer(serializers.ModelSerializer):
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = ConvocazioneAllegato
        fields = ['id', 'nome_originale', 'content_type', 'dimensione', 'sha256', 'download_url', 'created_at']

    def get_download_url(self, obj):
        return f"/api/convocazioni-assemblea/allegato/{obj.id}/"


class ConvocazioneAssembleaSerializer(serializers.ModelSerializer):
    tipo_assemblea_display = serializers.CharField(source='get_tipo_assemblea_display', read_only=True)
    stato_invio_display = serializers.CharField(source='get_stato_invio_display', read_only=True)
    data_assemblea_italiana = serializers.SerializerMethodField()
    data_invio_italiana = serializers.SerializerMethodField()
    allegati_salvati = ConvocazioneAllegatoSerializer(source='allegati', many=True, read_only=True)

    class Meta:
        model = ConvocazioneAssemblea
        fields = [
            'id', 'titolo', 'tipo_assemblea', 'tipo_assemblea_display',
            'data_assemblea', 'data_assemblea_italiana',
            'ora_prima_convocazione', 'ora_seconda_convocazione',
            'luogo', 'indirizzo_completo', 'ordine_del_giorno', 'note_aggiuntive',
            'email_mittente', 'nome_mittente', 'email_destinatario_to',
            'oggetto_email', 'corpo_email',
            'destinatari_json', 'destinatari_count', 'soci_senza_email_json',
            'allegati_json', 'allegati_salvati',
            'message_id', 'stato_invio', 'stato_invio_display', 'errore_dettaglio',
            'inviato_da', 'inviato_da_username', 'data_invio', 'data_invio_italiana',
            'convocazione_originale',
        ]
        read_only_fields = fields

    def get_data_assemblea_italiana(self, obj):
        return obj.data_assemblea.strftime('%d/%m/%Y') if obj.data_assemblea else ''

    def get_data_invio_italiana(self, obj):
        if not obj.data_invio:
            return ''
        from django.utils import timezone
        local_dt = timezone.localtime(obj.data_invio)
        return local_dt.strftime('%d/%m/%Y %H:%M:%S')


