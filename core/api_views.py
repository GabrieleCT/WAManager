from rest_framework import viewsets, status, permissions
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.response import Response
from rest_framework.authtoken.models import Token
from django.contrib.auth import authenticate
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import SearchFilter, OrderingFilter

import os
import re
import datetime
import logging
from django.utils import timezone
from django.db import transaction
from django.db.models.functions import Length

logger = logging.getLogger(__name__)

from django.http import HttpResponse, FileResponse, Http404
from .pdf_template_service import genera_pdf_ricevuta_da_template, genera_pdf_modulo_tesseramento

from .models import (
    Scuola, Corso, Argomento, Allievo, Jolly, Lezione, rinumera_lezioni_corso,
    Presenza, Pagamento, MessageTemplate, MessageLog, Match, RecurringSchedule,
    SondaggioMattutinoConfig, GeminiLog, DocumentTemplate,
    ContatoreRicevute, Ricevuta, GoogleDriveConfig, GoogleContactsConfig, MovimentoPrimaNota, CategoriaBilancio,
    ConfigurazioneASD, MembroDirettivo, Socio, CategoriaSocio, MotivoCessazione, OrigineSocio,
    ConvocazioneAssemblea, ConvocazioneAllegato, TipoAssemblea, StatoInvioConvocazione
)
from .serializers import (
    ScuolaSerializer, CorsoSerializer, ArgomentoSerializer,
    AllievoSerializer, JollySerializer, LezioneSerializer,
    PresenzaSerializer, PagamentoSerializer, MessageTemplateSerializer,
    MessageLogSerializer, MatchSerializer, RecurringScheduleSerializer,
    SondaggioMattutinoConfigSerializer, GeminiLogSerializer, DocumentTemplateSerializer,
    ContatoreRicevuteSerializer, RicevutaSerializer, GoogleDriveConfigSerializer, GoogleContactsConfigSerializer,
    MovimentoPrimaNotaSerializer, CategoriaBilancioSerializer,
    ConfigurazioneASDSerializer, MembroDirettivoSerializer, SocioSerializer,
    ConvocazioneAssembleaSerializer
)
from .services import generate_matches
from .wa_client import send_whatsapp_message, get_whatsapp_status, get_group_participants, add_group_participant, resolve_group_link
from .tasks import (
    invia_sondaggio_manuale_corsi, invia_sondaggio_mattutino_giornaliero,
    invia_messaggio_sollecito, invia_sollecito_giornaliero
)



# ─── 2.1 Autenticazione Token per Client Flutter ────────────────

@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def api_login(request):
    """
    Endpoint login per client Flutter.
    Riceve username e password, restituisce il token di autenticazione.
    """
    username = request.data.get('username')
    password = request.data.get('password')

    if not username or not password:
        return Response(
            {'error': 'Username e password sono obbligatori.'},
            status=status.HTTP_400_BAD_REQUEST
        )

    user = authenticate(username=username, password=password)
    if not user:
        return Response(
            {'error': 'Credenziali non valide.'},
            status=status.HTTP_401_UNAUTHORIZED
        )

    token, _ = Token.objects.get_or_create(user=user)
    return Response({
        'token': token.key,
        'user': {
            'id': user.id,
            'username': user.username,
            'email': user.email,
            'is_superuser': user.is_superuser
        }
    })


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def api_logout(request):
    """Invalida il token dell'utente corrente."""
    try:
        request.user.auth_token.delete()
    except Exception:
        pass
    return Response({'message': 'Logout effettuato con successo.'})


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def api_current_user(request):
    """Restituisce le informazioni dell'utente autenticato."""
    user = request.user
    return Response({
        'id': user.id,
        'username': user.username,
        'email': user.email,
        'is_superuser': user.is_superuser
    })


# ─── 2.3 ViewSets ───────────────────────────────────────────────

class ScuolaViewSet(viewsets.ModelViewSet):
    queryset = Scuola.objects.all()
    serializer_class = ScuolaSerializer
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ['nome', 'sede']
    ordering_fields = ['nome']

    @action(detail=True, methods=['get'], url_path='check-whatsapp')
    def check_whatsapp(self, request, pk=None):
        scuola = self.get_object()
        if not scuola.gruppo_whatsapp:
            return Response({'error': 'Nessun gruppo WhatsApp associato a questa scuola.'}, status=400)
            
        from .wa_client import get_group_participants
        wa_data = get_group_participants(scuola.gruppo_whatsapp)
        
        if not wa_data.get('success'):
            return Response({'error': f"Errore gateway WhatsApp: {wa_data.get('error', 'Sconosciuto')}"}, status=500)
            
        participants = wa_data.get('participants', [])
        
        wa_phones = []
        for p in participants:
            # Nuova API WhatsApp Node.js restituisce `phone` separato da `id` se `id` è in formato @lid
            phone = p.get('phone')
            if phone:
                wa_phones.append(phone)
            else:
                jid = p.get('id', '')
                if '@' in jid and not jid.endswith('@lid'):
                    num = jid.split('@')[0]
                    wa_phones.append(num)
                
        allievi = Allievo.objects.filter(is_active=True)
        db_phones_raw = list(allievi.values_list('telefono', flat=True))
        
        db_phones_set = set()
        for tel in db_phones_raw:
            if not tel: continue
            clean = ''.join(c for c in tel if c.isdigit())
            db_phones_set.add(clean)
            if not clean.startswith('39'):
                db_phones_set.add('39' + clean)
                
        unregistered = []
        for num in wa_phones:
            if num not in db_phones_set:
                unregistered.append(num)
                
        return Response({
            'total_participants': len(participants),
            'unregistered_count': len(unregistered),
            'unregistered_numbers': unregistered
        })


class CorsoViewSet(viewsets.ModelViewSet):
    queryset = Corso.objects.select_related('scuola').all()
    serializer_class = CorsoSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['scuola', 'livello', 'anno_accademico']
    search_fields = ['scuola__nome', 'anno_accademico']
    ordering_fields = ['scuola__nome', 'livello', 'orario']


class ArgomentoViewSet(viewsets.ModelViewSet):
    queryset = Argomento.objects.all().order_by('ordine', 'titolo')
    serializer_class = ArgomentoSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['livello']
    search_fields = ['titolo', 'descrizione']
    ordering_fields = ['ordine', 'titolo', 'livello']
    ordering = ['ordine', 'titolo']

    @action(detail=False, methods=['post'])
    def reorder(self, request):
        """
        Aggiorna l'ordinamento degli argomenti tramite drag & drop.
        Accetta {'ids': ['id1', 'id2', ...]} oppure {'items': [{'id': 'id1', 'ordine': 0}, ...]}
        """
        ids = request.data.get('ids')
        items = request.data.get('items')

        with transaction.atomic():
            if isinstance(ids, list):
                for index, item_id in enumerate(ids):
                    Argomento.objects.filter(id=item_id).update(ordine=index)
            elif isinstance(items, list):
                for item in items:
                    item_id = item.get('id')
                    ordine = item.get('ordine', 0)
                    if item_id:
                        Argomento.objects.filter(id=item_id).update(ordine=ordine)
            else:
                return Response({'error': 'Parametro ids o items mancante o non valido'}, status=status.HTTP_400_BAD_REQUEST)

        updated = Argomento.objects.all().order_by('ordine', 'titolo')
        serializer = self.get_serializer(updated, many=True)
        return Response(serializer.data)


class AllievoViewSet(viewsets.ModelViewSet):
    queryset = Allievo.objects.select_related('corso', 'corso__scuola').all()
    serializer_class = AllievoSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = {
        'corso': ['exact', 'isnull'],
        'corso__scuola': ['exact'],
        'is_prospect': ['exact'],
        'ruolo': ['exact'],
        'livello': ['exact'],
        'recensione': ['exact'],
        'is_active': ['exact']
    }
    search_fields = ['nome', 'cognome', 'nickname', 'telefono', 'note', 'numero_tessera_acsi', 'tessera_associativa', 'email', 'codice_fiscale', 'comune_nascita', 'comune_residenza', 'indirizzo_residenza']
    ordering_fields = ['cognome', 'nome', 'livello', 'ruolo']

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        allievo = serializer.save()
        google_sync = None
        try:
            from .google_contacts_service import sync_allievo_to_google_contacts
            google_sync = sync_allievo_to_google_contacts(allievo)
        except Exception as e:
            google_sync = {'success': False, 'error': str(e)}

        data = serializer.data
        if google_sync:
            data['google_sync'] = google_sync
        headers = self.get_success_headers(data)
        return Response(data, status=status.HTTP_201_CREATED, headers=headers)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        allievo = serializer.save()
        google_sync = None
        try:
            from .google_contacts_service import sync_allievo_to_google_contacts
            google_sync = sync_allievo_to_google_contacts(allievo)
        except Exception as e:
            google_sync = {'success': False, 'error': str(e)}

        data = serializer.data
        if google_sync:
            data['google_sync'] = google_sync
        return Response(data)

    def perform_destroy(self, instance):
        # Il signal pre_delete (allievo_pre_delete_cleanup) gestisce automaticamente
        # la rimozione dai gruppi WhatsApp, l'eliminazione della chat e la rimozione da Google Contacts
        instance.delete()

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        self.perform_destroy(instance)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'], url_path='sync-google-contacts')
    def sync_google_contacts(self, request, pk=None):
        """Sincronizza manualmente il singolo allievo/prospect in Google Contacts."""
        allievo = self.get_object()
        from .google_contacts_service import sync_allievo_to_google_contacts
        clean_potenziale = request.data.get('clean_potenziale', not allievo.is_prospect)
        res = sync_allievo_to_google_contacts(allievo, clean_potenziale=clean_potenziale)
        return Response(res)

    @action(detail=True, methods=['post'], url_path='cleanup-step')
    def cleanup_step(self, request, pk=None):
        """
        Esegue un singolo step di pulizia/eliminazione per l'allievo/prospect:
        - google_contacts: elimina da Google Contacts
        - whatsapp_groups: rimuove dai gruppi WhatsApp (solo per corsisti, non per prospect)
        - whatsapp_chat: elimina la chat individuale WhatsApp se presente
        - delete_database: elimina definitivamente dal database
        """
        allievo = self.get_object()
        step = request.data.get('step')

        if step == 'google_contacts':
            try:
                from .google_contacts_service import delete_google_contact_for_allievo
                res = delete_google_contact_for_allievo(allievo)
                if res.get('success') and getattr(allievo, 'google_contact_id', None):
                    allievo.google_contact_id = None
                    allievo.save(update_fields=['google_contact_id'])
                return Response(res)
            except Exception as e:
                return Response({'success': False, 'error': str(e)})

        elif step == 'whatsapp_groups':
            if allievo.is_prospect:
                return Response({'success': True, 'skipped': True, 'message': 'Non applicabile per i prospect.'})
            phone = (getattr(allievo, 'telefono', '') or '').strip()
            if not phone:
                return Response({'success': True, 'skipped': True, 'message': 'Nessun numero di telefono disponibile.'})
            group_ids = []
            if getattr(allievo, 'corso', None):
                if getattr(allievo.corso, 'gruppo_whatsapp', None):
                    group_ids.append(allievo.corso.gruppo_whatsapp)
                if getattr(allievo.corso, 'scuola', None) and getattr(allievo.corso.scuola, 'gruppo_whatsapp', None):
                    group_ids.append(allievo.corso.scuola.gruppo_whatsapp)
            try:
                from .wa_client import cleanup_whatsapp_contact
                res = cleanup_whatsapp_contact(
                    phone=phone,
                    group_ids=group_ids,
                    remove_from_all_groups=True,
                    delete_chat=False
                )
                if res.get('skipped'):
                    msg = res.get('warning') or res.get('message') or 'WhatsApp non connesso.'
                    return Response({'success': True, 'skipped': True, 'message': msg})
                elif res.get('failedGroups'):
                    failed = res.get('failedGroups', [])
                    err_detail = res.get('error') or '; '.join(str(f.get('error', '')) for f in failed)
                    return Response({'success': False, 'error': err_detail, 'removed': res.get('removedFromGroups', []), 'failed': failed})
                elif res.get('success'):
                    removed = res.get('removedFromGroups', [])
                    if removed:
                        msg = f"Rimosso da {len(removed)} gruppo/i WhatsApp."
                    else:
                        msg = "Non presente in alcun gruppo WhatsApp."
                    return Response({'success': True, 'message': msg, 'removed': removed})
                else:
                    return Response({'success': False, 'error': res.get('error', 'Errore durante la rimozione dai gruppi WhatsApp.')})
            except Exception as e:
                return Response({'success': False, 'error': str(e)})

        elif step == 'whatsapp_chat':
            phone = (getattr(allievo, 'telefono', '') or '').strip()
            if not phone:
                return Response({'success': True, 'skipped': True, 'message': 'Nessun numero di telefono disponibile.'})
            try:
                from .wa_client import delete_whatsapp_chat
                res = delete_whatsapp_chat(phone)
                if res.get('skipped'):
                    msg = res.get('warning') or res.get('message') or 'WhatsApp non connesso.'
                    return Response({'success': True, 'skipped': True, 'message': msg})
                elif res.get('success'):
                    return Response({'success': True, 'message': res.get('message', 'Chat WhatsApp eliminata.')})
                else:
                    err = res.get('error', 'Errore eliminazione chat WhatsApp.')
                    return Response({'success': False, 'error': err})
            except Exception as e:
                return Response({'success': False, 'error': str(e)})

        elif step == 'delete_database':
            try:
                if getattr(allievo, 'partner', None):
                    other = allievo.partner
                    other.partner = None
                    other.save(update_fields=['partner'])
                    allievo.partner = None
                Allievo.objects.filter(partner=allievo).update(partner=None)

                allievo._skip_pre_delete_cleanup = True
                allievo.delete()
                return Response({'success': True, 'message': 'Eliminato definitivamente dal database.'})
            except Exception as e:
                return Response({'success': False, 'error': str(e)})

        return Response({'success': False, 'error': f'Step sconosciuto: {step}'}, status=status.HTTP_400_BAD_REQUEST)

    def get_queryset(self):
        qs = super().get_queryset()
        stato_tessera = self.request.query_params.get('stato_tessera')
        if stato_tessera:
            from django.db.models import Q
            st = stato_tessera.lower().strip()
            has_num = (~Q(numero_tessera_acsi='') & Q(numero_tessera_acsi__isnull=False)) | (~Q(tessera_associativa='') & Q(tessera_associativa__isnull=False))
            if 'estern' in st:
                qs = qs.filter(tesserato_altra_asd=True)
            elif 'ok' in st:
                qs = qs.filter(
                    Q(tesserato_altra_asd=True) | has_num
                )
            elif 'scadut' in st:
                qs = qs.none()
            elif 'non' in st or 'tesserato' in st:
                qs = qs.filter(tesserato_altra_asd=False).filter(
                    (Q(numero_tessera_acsi='') | Q(numero_tessera_acsi__isnull=True)) &
                    (Q(tessera_associativa='') | Q(tessera_associativa__isnull=True))
                )

        certificato_medico = self.request.query_params.get('certificato_medico')
        if certificato_medico:
            from django.utils import timezone
            cm = certificato_medico.lower().strip()
            today = timezone.localdate()
            if cm in ('senza', 'assente', 'nessuno', 'none', 'vuoto'):
                qs = qs.filter(scadenza_certificato_medico__isnull=True)
            elif cm in ('presente', 'con'):
                qs = qs.filter(scadenza_certificato_medico__isnull=False)
            elif cm in ('valido', 'valida'):
                qs = qs.filter(scadenza_certificato_medico__gte=today)
            elif cm in ('scaduto', 'scaduta'):
                qs = qs.filter(scadenza_certificato_medico__lt=today)
        return qs

    @action(detail=False, methods=['get'], url_path='next-tessera-associativa')
    def next_tessera_associativa(self, request):
        """Restituisce il prossimo numero progressivo per la tessera associativa e per la tessera ACSI."""
        return Response({
            'next_tessera_associativa': Allievo.get_next_tessera_associativa(),
            'next_numero_tessera_acsi': Allievo.get_next_numero_tessera_acsi(),
        })

    @action(detail=False, methods=['get'])
    def prospects(self, request):
        """Restituisce solo i prospect (non ancora iscritti a un corso)."""
        prospects = self.queryset.filter(is_prospect=True)
        serializer = self.get_serializer(prospects, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'], url_path='convert-status')
    def convert_status(self, request, pk=None):
        """Step 1: Aggiornamento status da prospect ad allievo effettivo."""
        try:
            allievo = self.get_object()
            corso_id = request.data.get('corso_id')
            if not corso_id:
                return Response({'success': False, 'error': 'corso_id obbligatorio per la conversione.'}, status=status.HTTP_400_BAD_REQUEST)

            corso = Corso.objects.filter(id=corso_id).first()
            if not corso:
                return Response({'success': False, 'error': 'Corso non trovato.'}, status=status.HTTP_404_NOT_FOUND)

            allievo.corso = corso
            allievo.livello = corso.livello
            allievo.is_prospect = False
            has_preexisting_socio = (
                bool(allievo.tessera_associativa)
                and allievo.soci.filter(created_at__lt=allievo.created_at).exists()
            )
            if not has_preexisting_socio:
                allievo.tessera_associativa = ''
            allievo.numero_tessera_acsi = ''

            if allievo.note and re.search(r'\bpotenzial[ei]\b', allievo.note, flags=re.IGNORECASE):
                from .google_contacts_service import remove_potenziale_from_note
                allievo.note = remove_potenziale_from_note(allievo.note)

            allievo.save()
            return Response({
                'success': True,
                'message': f"Status aggiornato: {allievo.nome} {allievo.cognome} è ora allievo effettivo del corso {corso.nome}.",
                'allievo': self.get_serializer(allievo).data
            })
        except Exception as e:
            return Response({'success': False, 'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['post'], url_path='add-to-whatsapp-groups')
    def add_to_whatsapp_groups(self, request, pk=None):
        """Step 2: Inserimento nei gruppi WhatsApp di corso e scuola."""
        allievo = self.get_object()
        if not allievo.telefono or allievo.telefono.strip().upper() == 'TBD':
            return Response({
                'success': True,
                'warning': True,
                'message': "Nessun numero di telefono WhatsApp registrato: inserimento nei gruppi saltato."
            })

        status_info = get_whatsapp_status()
        if status_info.get('status') != 'CONNECTED':
            return Response({
                'success': True,
                'warning': True,
                'message': f"Client WhatsApp non connesso ({status_info.get('status')}): inserimento nei gruppi saltato."
            })

        corso = allievo.corso
        scuola = corso.scuola if corso else None
        details = []

        if corso and corso.gruppo_whatsapp:
            try:
                res_corso = add_group_participant(corso.gruppo_whatsapp, allievo.telefono)
                if res_corso.get('success'):
                    allievo.in_gruppo_corso_whatsapp = True
                    allievo.save(update_fields=['in_gruppo_corso_whatsapp'])
                    details.append("Aggiunto al gruppo Corso")
                else:
                    err = res_corso.get('error', 'richiesta inviata')
                    details.append(f"Corso: {err}")
            except Exception as e:
                details.append(f"Corso: {e}")
        else:
            details.append("Corso: nessun gruppo WhatsApp associato")

        if scuola and scuola.gruppo_whatsapp:
            if corso and scuola.gruppo_whatsapp == corso.gruppo_whatsapp:
                if allievo.in_gruppo_corso_whatsapp:
                    allievo.in_gruppo_scuola_whatsapp = True
                    allievo.save(update_fields=['in_gruppo_scuola_whatsapp'])
                details.append("Scuola: coincide con il corso")
            else:
                import time
                time.sleep(2.0)  # Pausa precauzionale per evitare il rate-limit (rate-overlimit) di WhatsApp
                try:
                    res_scuola = add_group_participant(scuola.gruppo_whatsapp, allievo.telefono)
                    # Se incappa in rate-overlimit, attendi 2.5s e ritenta una volta
                    if not res_scuola.get('success') and 'rate' in str(res_scuola.get('error', '')).lower():
                        time.sleep(2.5)
                        res_scuola = add_group_participant(scuola.gruppo_whatsapp, allievo.telefono)

                    if res_scuola.get('success'):
                        allievo.in_gruppo_scuola_whatsapp = True
                        allievo.save(update_fields=['in_gruppo_scuola_whatsapp'])
                        details.append("Aggiunto al gruppo Scuola")
                    else:
                        err = res_scuola.get('error', 'richiesta inviata')
                        details.append(f"Scuola: {err}")
                except Exception as e:
                    details.append(f"Scuola: {e}")
        else:
            details.append("Scuola: nessun gruppo WhatsApp associato")

        return Response({
            'success': True,
            'message': " • ".join(details),
            'details': details
        })

    @action(detail=True, methods=['post'])
    def convert_to_student(self, request, pk=None):
        """Converte un prospect in allievo effettivo assegnandogli un corso."""
        allievo = self.get_object()
        corso_id = request.data.get('corso_id')
        if not corso_id:
            return Response({'error': 'corso_id obbligatorio per la conversione.'}, status=status.HTTP_400_BAD_REQUEST)

        corso = Corso.objects.filter(id=corso_id).first()
        if not corso:
            return Response({'error': 'Corso non trovato.'}, status=status.HTTP_404_NOT_FOUND)

        allievo.corso = corso
        allievo.livello = corso.livello
        allievo.is_prospect = False
        has_preexisting_socio = (
            bool(allievo.tessera_associativa)
            and allievo.soci.filter(created_at__lt=allievo.created_at).exists()
        )
        if not has_preexisting_socio:
            allievo.tessera_associativa = ''
        allievo.numero_tessera_acsi = ''

        # Pulisce la parola "potenziale" dalle note locali se presente
        if allievo.note and re.search(r'\bpotenzial[ei]\b', allievo.note, flags=re.IGNORECASE):
            from .google_contacts_service import remove_potenziale_from_note
            allievo.note = remove_potenziale_from_note(allievo.note)

        allievo.save()

        # Inserimento automatico nei gruppi WhatsApp (Corso e Scuola)
        whatsapp_results = []
        if allievo.telefono and allievo.telefono.strip().upper() != 'TBD':
            # 1. Gruppo WhatsApp del Corso
            if corso.gruppo_whatsapp:
                try:
                    res_corso = add_group_participant(corso.gruppo_whatsapp, allievo.telefono)
                    if res_corso.get('success'):
                        allievo.in_gruppo_corso_whatsapp = True
                        allievo.save(update_fields=['in_gruppo_corso_whatsapp'])
                    whatsapp_results.append({
                        'gruppo': 'corso',
                        'gruppo_id': corso.gruppo_whatsapp,
                        'success': res_corso.get('success', False),
                        'result': res_corso
                    })
                except Exception as e:
                    whatsapp_results.append({
                        'gruppo': 'corso',
                        'gruppo_id': corso.gruppo_whatsapp,
                        'success': False,
                        'error': str(e)
                    })

            # 2. Gruppo WhatsApp della Scuola
            scuola = getattr(corso, 'scuola', None)
            if scuola and scuola.gruppo_whatsapp:
                if scuola.gruppo_whatsapp != corso.gruppo_whatsapp:
                    try:
                        res_scuola = add_group_participant(scuola.gruppo_whatsapp, allievo.telefono)
                        if res_scuola.get('success'):
                            allievo.in_gruppo_scuola_whatsapp = True
                            allievo.save(update_fields=['in_gruppo_scuola_whatsapp'])
                        whatsapp_results.append({
                            'gruppo': 'scuola',
                            'gruppo_id': scuola.gruppo_whatsapp,
                            'success': res_scuola.get('success', False),
                            'result': res_scuola
                        })
                    except Exception as e:
                        whatsapp_results.append({
                            'gruppo': 'scuola',
                            'gruppo_id': scuola.gruppo_whatsapp,
                            'success': False,
                            'error': str(e)
                        })
                else:
                    if allievo.in_gruppo_corso_whatsapp:
                        allievo.in_gruppo_scuola_whatsapp = True
                        allievo.save(update_fields=['in_gruppo_scuola_whatsapp'])

        # Sincronizzazione Google Contacts con pulizia del campo note (rimozione 'potenziale')
        google_sync = None
        try:
            from .google_contacts_service import sync_allievo_to_google_contacts
            google_sync = sync_allievo_to_google_contacts(allievo, clean_potenziale=True)
        except Exception as e:
            google_sync = {'success': False, 'error': str(e)}

        data = self.get_serializer(allievo).data
        if google_sync:
            data['google_sync'] = google_sync
        if whatsapp_results:
            data['whatsapp_sync'] = whatsapp_results
        return Response(data)

    @action(detail=True, methods=['post'])
    def set_partner(self, request, pk=None):
        """Imposta o rimuove il partner per un allievo in modo simmetrico."""
        allievo = self.get_object()
        partner_id = request.data.get('partner_id')
        
        # Se c'è già un partner, scollega la vecchia simmetria
        if allievo.partner:
            old_partner = allievo.partner
            old_partner.partner = None
            old_partner.save(update_fields=['partner'])
        # Rimuovi l'allievo dai vecchi partner che lo puntano (per sicurezza)
        Allievo.objects.filter(partner=allievo).update(partner=None)
        
        if partner_id:
            new_partner = Allievo.objects.filter(id=partner_id).first()
            if not new_partner:
                return Response({'error': 'Partner non trovato.'}, status=status.HTTP_404_NOT_FOUND)
            
            # Se il nuovo partner aveva già un partner, scollegalo
            if new_partner.partner:
                old_of_new = new_partner.partner
                old_of_new.partner = None
                old_of_new.save(update_fields=['partner'])
            Allievo.objects.filter(partner=new_partner).update(partner=None)
            
            # Crea la nuova simmetria
            allievo.partner = new_partner
            allievo.save(update_fields=['partner'])
            new_partner.partner = allievo
            new_partner.save(update_fields=['partner'])
            
            return Response(self.get_serializer(allievo).data)
        else:
            # Rimuove il partner
            allievo.partner = None
            allievo.save(update_fields=['partner'])
            return Response(self.get_serializer(allievo).data)

    @action(detail=False, methods=['post'], url_path='sync-whatsapp')
    def sync_whatsapp(self, request):
        return self._do_sync_whatsapp(request)

    @action(detail=False, methods=['post'], url_path='sync-whatsapp-scuola')
    def sync_whatsapp_scuola(self, request):
        return self._do_sync_whatsapp(request)

    def _do_sync_whatsapp(self, request):
        """
        Verifica per TUTTI gli allievi presenti a sistema se fanno parte del gruppo WhatsApp
        della scuola E del gruppo WhatsApp del corso, interrogando il Gateway WhatsApp
        e aggiorna sia in_gruppo_scuola_whatsapp che in_gruppo_corso_whatsapp nel database.
        """
        import re

        # 1. Controlla lo stato del gateway WhatsApp
        status_info = get_whatsapp_status()
        current_status = status_info.get('status')
        if current_status != 'CONNECTED':
            return Response({
                'error': f"Client WhatsApp non connesso (Stato attuale: {current_status}). "
                         "Accedi alla sezione WhatsApp per scansionare il QR code o connettere il client."
            }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        # 2. Scuole con gruppo WhatsApp impostato
        scuole = Scuola.objects.exclude(gruppo_whatsapp__isnull=True).exclude(gruppo_whatsapp__exact='')
        # Corsi con gruppo WhatsApp impostato
        corsi = Corso.objects.exclude(gruppo_whatsapp__isnull=True).exclude(gruppo_whatsapp__exact='')

        if not scuole.exists() and not corsi.exists():
            return Response({
                'error': "Nessuna scuola né corso ha un gruppo WhatsApp configurato a sistema."
            }, status=status.HTTP_400_BAD_REQUEST)

        def get_phone_keys(ph):
            if not ph:
                return set()
            d = re.sub(r'\D', '', str(ph))
            if not d:
                return set()
            keys = {d}
            if len(d) >= 9:
                keys.add(d[-9:])
            if len(d) >= 10:
                keys.add(d[-10:])
            if d.startswith('39') and len(d) > 2:
                keys.add(d[2:])
            elif len(d) == 10 and d.startswith('3'):
                keys.add('39' + d)
            return keys

        warnings = []

        # Recupera partecipanti per ogni scuola
        scuola_participants_map = {} # str(scuola.id) -> set of phone keys
        for s in scuole:
            group_jid = s.gruppo_whatsapp.strip()
            res = get_group_participants(group_jid)
            if res.get('success'):
                resolved = res.get('resolvedJid')
                if resolved and resolved != s.gruppo_whatsapp:
                    s.gruppo_whatsapp = resolved
                    s.save(update_fields=['gruppo_whatsapp'])

                participants = res.get('participants', [])
                group_keys = set()
                for p in participants:
                    p_phone = p.get('phone', '')
                    group_keys.update(get_phone_keys(p_phone))
                scuola_participants_map[str(s.id)] = group_keys
            else:
                warnings.append(f"Scuola '{s.nome}': {res.get('error', 'Errore sconosciuto')}")

        # Recupera partecipanti per ogni corso
        corso_participants_map = {} # str(corso.id) -> set of phone keys
        for c in corsi:
            group_jid = c.gruppo_whatsapp.strip()
            res = get_group_participants(group_jid)
            if res.get('success'):
                resolved = res.get('resolvedJid')
                if resolved and resolved != c.gruppo_whatsapp:
                    c.gruppo_whatsapp = resolved
                    c.save(update_fields=['gruppo_whatsapp'])

                participants = res.get('participants', [])
                group_keys = set()
                for p in participants:
                    p_phone = p.get('phone', '')
                    group_keys.update(get_phone_keys(p_phone))
                corso_participants_map[str(c.id)] = group_keys
            else:
                warnings.append(f"Corso '{c}': {res.get('error', 'Errore sconosciuto')}")

        # 3. Aggiorna TUTTI gli allievi presenti nel sistema (senza filtri)
        allievi = list(Allievo.objects.select_related('corso', 'corso__scuola').all())
        in_scuola_count = 0
        in_corso_count = 0
        to_update = []

        for a in allievi:
            # Controllo gruppo scuola
            new_scuola_val = False
            if a.corso and a.corso.scuola:
                scuola_id_str = str(a.corso.scuola.id)
                scuola_keys = scuola_participants_map.get(scuola_id_str)
                if scuola_keys:
                    student_keys = get_phone_keys(a.telefono)
                    if student_keys.intersection(scuola_keys):
                        new_scuola_val = True

            # Controllo gruppo corso
            new_corso_val = False
            if a.corso:
                corso_id_str = str(a.corso.id)
                corso_keys = corso_participants_map.get(corso_id_str)
                if corso_keys:
                    student_keys = get_phone_keys(a.telefono)
                    if student_keys.intersection(corso_keys):
                        new_corso_val = True

            a.in_gruppo_scuola_whatsapp = new_scuola_val
            a.in_gruppo_corso_whatsapp = new_corso_val
            to_update.append(a)

            if new_scuola_val:
                in_scuola_count += 1
            if new_corso_val:
                in_corso_count += 1

        if to_update:
            Allievo.objects.bulk_update(to_update, ['in_gruppo_scuola_whatsapp', 'in_gruppo_corso_whatsapp'])

        return Response({
            'success': True,
            'message': f"Controllo completato con successo su {len(allievi)} allievi.",
            'total_allievi': len(allievi),
            'in_gruppo_scuola': in_scuola_count,
            'non_in_gruppo_scuola': len(allievi) - in_scuola_count,
            'in_gruppo_corso': in_corso_count,
            'non_in_gruppo_corso': len(allievi) - in_corso_count,
            'scuole_verificate': len(scuola_participants_map),
            'corsi_verificati': len(corso_participants_map),
            'warnings': warnings
        })

    @action(detail=True, methods=['post'], url_path='add-to-whatsapp-scuola')
    def add_to_whatsapp_scuola(self, request, pk=None):
        """
        Aggiunge il singolo allievo al gruppo WhatsApp della scuola associata al suo corso.
        """
        allievo = self.get_object()

        if not allievo.telefono or allievo.telefono.strip().upper() == 'TBD':
            return Response(
                {'error': f"L'allievo {allievo.nome} {allievo.cognome} non ha un numero di telefono valido registrato."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not allievo.corso or not allievo.corso.scuola:
            return Response(
                {'error': f"L'allievo {allievo.nome} {allievo.cognome} non è assegnato a un corso con scuola associata."},
                status=status.HTTP_400_BAD_REQUEST
            )

        scuola = allievo.corso.scuola
        if not scuola.gruppo_whatsapp:
            return Response(
                {'error': f"La scuola '{scuola.nome}' non ha un gruppo WhatsApp configurato."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # 1. Controlla lo stato del gateway WhatsApp
        status_info = get_whatsapp_status()
        if status_info.get('status') != 'CONNECTED':
            return Response({
                'error': f"Client WhatsApp non connesso (Stato attuale: {status_info.get('status')}). "
                         "Accedi alla sezione WhatsApp per verificare la connessione."
            }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        # 2. Richiedi aggiunta al gruppo tramite Gateway
        res = add_group_participant(scuola.gruppo_whatsapp, allievo.telefono)
        if res.get('success'):
            allievo.in_gruppo_scuola_whatsapp = True
            allievo.save(update_fields=['in_gruppo_scuola_whatsapp'])
            return Response({
                'success': True,
                'message': res.get('message', f"{allievo.nome} {allievo.cognome} aggiunto al gruppo '{scuola.nome}'!"),
                'allievo': self.get_serializer(allievo).data
            })
        else:
            return Response({
                'success': False,
                'error': res.get('error', "Impossibile aggiungere l'allievo al gruppo."),
                'invite_link': res.get('inviteLink')
            }, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='add-to-whatsapp-corso')
    def add_to_whatsapp_corso(self, request, pk=None):
        """
        Aggiunge il singolo allievo al gruppo WhatsApp del corso a cui è iscritto.
        """
        allievo = self.get_object()

        if not allievo.telefono or allievo.telefono.strip().upper() == 'TBD':
            return Response(
                {'error': f"L'allievo {allievo.nome} {allievo.cognome} non ha un numero di telefono valido registrato."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not allievo.corso:
            return Response(
                {'error': f"L'allievo {allievo.nome} {allievo.cognome} non è assegnato ad alcun corso."},
                status=status.HTTP_400_BAD_REQUEST
            )

        corso = allievo.corso
        if not corso.gruppo_whatsapp:
            return Response(
                {'error': f"Il corso '{corso}' non ha un gruppo WhatsApp configurato."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # 1. Controlla lo stato del gateway WhatsApp
        status_info = get_whatsapp_status()
        if status_info.get('status') != 'CONNECTED':
            return Response({
                'error': f"Client WhatsApp non connesso (Stato attuale: {status_info.get('status')}). "
                         "Accedi alla sezione WhatsApp per verificare la connessione."
            }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        # 2. Richiedi aggiunta al gruppo tramite Gateway
        res = add_group_participant(corso.gruppo_whatsapp, allievo.telefono)
        if res.get('success'):
            allievo.in_gruppo_corso_whatsapp = True
            allievo.save(update_fields=['in_gruppo_corso_whatsapp'])
            return Response({
                'success': True,
                'message': res.get('message', f"{allievo.nome} {allievo.cognome} aggiunto al gruppo del corso!"),
                'allievo': self.get_serializer(allievo).data
            })
        else:
            return Response({
                'success': False,
                'error': res.get('error', "Impossibile aggiungere l'allievo al gruppo del corso."),
                'invite_link': res.get('inviteLink')
            }, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='invia-sollecito')
    def invia_sollecito(self, request, pk=None):
        """
        Invia un messaggio di sollecito risposta WhatsApp al singolo allievo o prospect.
        Utilizza il template configurato oppure il testo personalizzato passato nel body.
        """
        allievo = self.get_object()
        telefono = (allievo.telefono or '').strip()
        if not telefono:
            return Response(
                {'success': False, 'error': f"Nessun numero di telefono registrato per {allievo.nome} {allievo.cognome}."},
                status=status.HTTP_400_BAD_REQUEST
            )

        testo = request.data.get('testo', '').strip()
        nick = (getattr(allievo, 'nickname', '') or '').strip() or (allievo.nome or '').strip()
        if not testo:
            cfg = SondaggioMattutinoConfig.objects.filter(corso__isnull=True).first()
            tmpl = cfg.sollecito_testo if (cfg and cfg.sollecito_testo) else "Ciao {nickname}, ci sei stasera al corso?"
            testo = tmpl
        testo = testo.replace('{nickname}', nick)\
                     .replace('<nickname>', nick)\
                     .replace('<nome_allievo>', nick)\
                     .replace('{nome_allievo}', nick)\
                     .replace('{allievo}', nick)\
                     .replace('{nome}', nick)\
                     .replace('<nome>', nick)

        res = send_whatsapp_message(
            to=telefono,
            message=testo,
            is_group=False
        )
        is_ok = bool(res.get('success'))
        return Response({
            'success': is_ok,
            'allievo_id': str(allievo.id),
            'allievo_nome': f"{allievo.nome} {allievo.cognome}",
            'telefono': telefono,
            'messaggio': testo,
            'error': res.get('error')
        })

    @action(detail=True, methods=['get'], url_path='modulo-tesseramento-pdf')
    def modulo_tesseramento_pdf(self, request, pk=None):
        """
        Ritorna il file PDF del modulo di tesseramento per l'allievo specificato.
        """
        import io
        allievo = self.get_object()
        pdf_bytes = genera_pdf_modulo_tesseramento(allievo=allievo)
        if not pdf_bytes:
            raise Http404("Impossibile generare il modulo di tesseramento.")

        safe_name = "".join(c for c in f"{allievo.cognome}_{allievo.nome}" if c.isalnum() or c in (' ', '_', '-')).strip().replace(' ', '_')
        filename = f"Modulo_Tesseramento_{safe_name}.pdf"
        return FileResponse(io.BytesIO(pdf_bytes), content_type='application/pdf', filename=filename)

    @action(detail=True, methods=['post'], url_path='send-modulo-tesseramento')
    def send_modulo_tesseramento(self, request, pk=None):
        """
        Invia il modulo di tesseramento via WhatsApp all'allievo specificato.
        Input:
          - telefono: str (opzionale, default: allievo.telefono)
          - messaggio: str (opzionale)
        """
        allievo = self.get_object()
        telefono = request.data.get('telefono') or allievo.telefono
        if not telefono or str(telefono).strip().upper() == 'TBD':
            label = "Il prospect" if allievo.is_prospect else "L'allievo"
            return Response(
                {'success': False, 'error': f"{label} {allievo.nome} {allievo.cognome} non ha un numero di telefono WhatsApp valido associato."},
                status=status.HTTP_400_BAD_REQUEST
            )

        messaggio = request.data.get('messaggio')
        if not messaggio or not str(messaggio).strip():
            cfg = SondaggioMattutinoConfig.objects.filter(corso__isnull=True).first()
            tmpl = cfg.modulo_tesseramento_testo if (cfg and cfg.modulo_tesseramento_testo and cfg.modulo_tesseramento_testo.strip()) else (
                "Gentile {nickname}, in allegato ti inviamo il modulo per la richiesta o il rinnovo "
                "del tesseramento all'ASD TantoTango da compilare e firmare. A presto!"
            )
            nick = (allievo.nickname or allievo.nome or '').strip()
            messaggio = tmpl.replace('{nickname}', nick)\
                            .replace('<nickname>', nick)\
                            .replace('{nome}', allievo.nome or '')\
                            .replace('{cognome}', allievo.cognome or '')\
                            .replace('{nome_completo}', f"{allievo.nome} {allievo.cognome}".strip())

        try:
            pdf_bytes = genera_pdf_modulo_tesseramento(allievo=allievo)
            if not pdf_bytes:
                return Response({'success': False, 'error': 'Impossibile generare il PDF del modulo.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

            from .wa_client import send_whatsapp_document
            safe_name = "".join(c for c in f"{allievo.cognome}_{allievo.nome}" if c.isalnum() or c in (' ', '_', '-')).strip().replace(' ', '_')
            filename = f"Modulo_Tesseramento_{safe_name}.pdf"

            res = send_whatsapp_document(
                to=telefono,
                file_bytes=pdf_bytes,
                filename=filename,
                caption=messaggio
            )

            if res.get('success'):
                return Response({
                    'success': True,
                    'message': f"Modulo di tesseramento inviato con successo via WhatsApp a {telefono}!"
                })
            else:
                return Response({
                    'success': False,
                    'error': res.get('error', 'Errore gateway WhatsApp')
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        except Exception as e:
            return Response({'success': False, 'error': f"Errore invio WhatsApp: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)





    @action(detail=True, methods=['post'], url_path='send-istruzioni-pagamento')
    def send_istruzioni_pagamento(self, request, pk=None):
        """
        Invia il messaggio con le istruzioni di pagamento via WhatsApp all'allievo specificato.
        Input:
          - telefono: str (opzionale, default: allievo.telefono)
          - messaggio: str (opzionale)
        """
        allievo = self.get_object()
        telefono = request.data.get('telefono') or allievo.telefono
        if not telefono or str(telefono).strip().upper() == 'TBD':
            label = "Il prospect" if allievo.is_prospect else "L'allievo"
            return Response(
                {'success': False, 'error': f"{label} {allievo.nome} {allievo.cognome} non ha un numero di telefono WhatsApp valido associato."},
                status=status.HTTP_400_BAD_REQUEST
            )

        messaggio = request.data.get('messaggio')
        if not messaggio or not str(messaggio).strip():
            cfg = SondaggioMattutinoConfig.objects.filter(corso__isnull=True).first()
            asd = ConfigurazioneASD.objects.first()
            iban = (asd.iban if asd and asd.iban else '').strip()
            nome_asd = (asd.nome if asd and asd.nome else 'TantoTango').strip()
            tmpl = cfg.istruzioni_pagamento_testo if (cfg and cfg.istruzioni_pagamento_testo and cfg.istruzioni_pagamento_testo.strip()) else (
                "Ciao {nickname}, per effettuare il pagamento della quota a favore di {nome_asd}, puoi effettuare un bonifico alle seguenti coordinate bancarie:\n\nIBAN: {iban}\nIntestato a: {nome_asd}\nCausale: Quota corso {nickname}\n\nGrazie e a presto! 💃🕺"
            )
            nick = (allievo.nickname or allievo.nome or '').strip()
            messaggio = tmpl.replace('{iban}', iban)\
                            .replace('{nome_asd}', nome_asd)\
                            .replace('{nickname}', nick)\
                            .replace('<nickname>', nick)\
                            .replace('{nome}', allievo.nome or '')\
                            .replace('{cognome}', allievo.cognome or '')\
                            .replace('{nome_completo}', f"{allievo.nome} {allievo.cognome}".strip())

        try:
            from .wa_client import send_whatsapp_message
            res = send_whatsapp_message(
                to=telefono,
                message=messaggio,
                is_group=False
            )
            if res.get('success'):
                return Response({
                    'success': True,
                    'message': f"Istruzioni di pagamento inviate con successo via WhatsApp a {telefono}!"
                })
            else:
                return Response({
                    'success': False,
                    'error': res.get('error', 'Errore gateway WhatsApp')
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            return Response({'success': False, 'error': f"Errore invio WhatsApp: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['get'], url_path='whatsapp-media')
    def get_whatsapp_media(self, request, pk=None):
        """
        Restituisce i file multimediali e documenti ricevuti via WhatsApp dall'allievo/prospect.
        """
        allievo = self.get_object()
        phone = (allievo.telefono or '').strip()
        from .wa_client import get_whatsapp_contact_media
        media_res = get_whatsapp_contact_media(phone)
        return Response({
            'success': True,
            'allievo_id': allievo.id,
            'allievo_nome': f"{allievo.nome} {allievo.cognome}".strip(),
            'telefono': phone,
            'files': media_res.get('files', [])
        })

    @action(detail=True, methods=['post'], url_path='analizza-certificato-medico')
    def analizza_certificato_medico(self, request, pk=None):
        """
        Analizza in locale con OCR e Regex il file o i file del certificato medico forniti
        (da upload multipart o da WhatsApp) ed estrae la data di scadenza (e rilascio).
        Esecuzione 100% on-premise per la massima tutela della privacy (nessun dato inviato a terzi).
        """
        allievo = self.get_object()

        # 1. Raccoglie tutti i file candidati: multipart e/o WhatsApp
        candidate_files = []

        for uploaded in request.FILES.getlist('files'):
            b = uploaded.read()
            if b:
                mime = uploaded.content_type or 'application/octet-stream'
                if b'%PDF' in b[:1024]:
                    mime = 'application/pdf'
                candidate_files.append((b, mime, uploaded.name))

        wa_files_raw = request.data.get('whatsapp_files')
        if wa_files_raw:
            if isinstance(wa_files_raw, str):
                try:
                    import json
                    wa_filenames = json.loads(wa_files_raw)
                except Exception:
                    wa_filenames = [f.strip() for f in wa_files_raw.split(',') if f.strip()]
            elif isinstance(wa_files_raw, list):
                wa_filenames = wa_files_raw
            else:
                wa_filenames = []

            if wa_filenames:
                from .wa_client import fetch_whatsapp_media_file
                phone = (allievo.telefono or '').strip()
                for wa_name in wa_filenames:
                    b = fetch_whatsapp_media_file(phone, wa_name)
                    if not b:
                        continue
                    ext = wa_name.split('.')[-1].lower() if '.' in wa_name else ''
                    if ext == 'pdf' or b'%PDF' in b[:1024]:
                        mime = 'application/pdf'
                    elif ext in ('jpg', 'jpeg') or b.startswith(b'\xff\xd8\xff'):
                        mime = 'image/jpeg'
                    elif ext == 'png' or b.startswith(b'\x89PNG'):
                        mime = 'image/png'
                    elif ext == 'webp':
                        mime = 'image/webp'
                    else:
                        mime = 'application/octet-stream'
                    candidate_files.append((b, mime, wa_name))

        if not candidate_files:
            return Response({
                'success': False,
                'found': False,
                'error': 'Nessun file fornito per l\'analisi del certificato medico.'
            }, status=status.HTTP_400_BAD_REQUEST)

        from .gemini_service import analizza_certificato_medico_ai
        allievo_label = f"{allievo.nome} {allievo.cognome}".strip()
        last_analysis = None
        for f_bytes, f_mime, f_name in candidate_files:
            analysis = analizza_certificato_medico_ai(
                file_bytes=f_bytes,
                mime_type=f_mime or 'application/octet-stream',
                filename=f_name,
                allievo_nome=allievo_label
            )
            last_analysis = analysis
            if analysis and analysis.get('found'):
                return Response(analysis)

        return Response(last_analysis or {
            'success': True,
            'found': False,
            'data_scadenza': None,
            'data_scadenza_italiana': None,
            'source': 'ocr_locale',
            'message': 'Nessuna data di scadenza o rilascio identificata tramite OCR locale.'
        })

    @action(detail=True, methods=['post'], url_path='import-documento-drive')
    def import_documento_drive(self, request, pk=None):
        """
        Carica su Google Drive uno o più documenti/immagini dell'allievo (da WhatsApp o upload manuale),
        con eventuale unione in un unico file PDF.
        """
        import io
        import json
        from PIL import Image
        import pypdf
        from googleapiclient.http import MediaIoBaseUpload

        allievo = self.get_object()
        tipo_documento = request.data.get('tipo_documento', 'tesseramento')
        convert_to_pdf = str(request.data.get('convert_to_pdf', 'true')).lower() in ('1', 'true', 'yes')
        custom_filename = (request.data.get('filename') or '').strip()

        # Determina la cartella Google Drive corretta
        config = GoogleDriveConfig.objects.first()
        if not config or not config.is_configured:
            return Response({
                'success': False,
                'error': 'Google Drive non configurato. Vai in Impostazioni > Google Drive per collegare il tuo account.'
            }, status=status.HTTP_400_BAD_REQUEST)

        if tipo_documento == 'certificati':
            target_folder_id = config.folder_certificati_id or config.folder_id
            folder_label = config.folder_certificati_nome or 'Cartella Certificati Medici'
            tipo_label = 'Certificato Medico'
        else:
            target_folder_id = config.folder_tessere_id or config.folder_id
            folder_label = config.folder_tessere_nome or 'Cartella Moduli Tesseramento'
            tipo_label = 'Modulo di Tesseramento'

        if not target_folder_id:
            return Response({
                'success': False,
                'error': f"Nessuna cartella di destinazione configurata su Google Drive per '{tipo_label}'. Impostala in Impostazioni > Google Drive."
            }, status=status.HTTP_400_BAD_REQUEST)

        # Raccoglie i file: da upload multipart o referenze ai file WhatsApp
        files_data = [] # List of tuples: (filename, bytes, mimetype)

        # 1. File caricati direttamente via multipart
        for uploaded in request.FILES.getlist('files'):
            files_data.append((uploaded.name, uploaded.read(), uploaded.content_type or 'application/octet-stream'))

        # 2. File WhatsApp selezionati per nome
        wa_files_raw = request.data.get('whatsapp_files')
        if wa_files_raw:
            if isinstance(wa_files_raw, str):
                try:
                    wa_filenames = json.loads(wa_files_raw)
                except Exception:
                    wa_filenames = [f.strip() for f in wa_files_raw.split(',') if f.strip()]
            elif isinstance(wa_files_raw, list):
                wa_filenames = wa_files_raw
            else:
                wa_filenames = []

            from .wa_client import fetch_whatsapp_media_file
            phone = (allievo.telefono or '').strip()
            for fname in wa_filenames:
                b = fetch_whatsapp_media_file(phone, fname)
                if b:
                    files_data.append((fname, b, 'application/octet-stream'))

        if not files_data:
            return Response({
                'success': False,
                'error': 'Nessun file selezionato per il caricamento.'
            }, status=status.HTTP_400_BAD_REQUEST)

        # Genera il nome base pulito (default Nome_Cognome)
        clean_nome = "".join(c for c in (allievo.nome or '') if c.isalnum() or c in (' ', '_', '-')).strip().replace(' ', '_')
        clean_cognome = "".join(c for c in (allievo.cognome or '') if c.isalnum() or c in (' ', '_', '-')).strip().replace(' ', '_')
        default_base_name = f"{clean_nome}_{clean_cognome}".strip('_') or 'Documento'

        try:
            drive_service = get_google_drive_service(config)
            uploaded_results = []

            if convert_to_pdf:
                # Se convert_to_pdf è True, unisci tutti i file/immagini in un unico PDF
                writer = pypdf.PdfWriter()
                for fname, fbytes, fmimetype in files_data:
                    is_pdf_file = (
                        b'%PDF' in fbytes[:1024]
                        or (fname or '').lower().endswith('.pdf')
                        or fmimetype == 'application/pdf'
                    )
                    if is_pdf_file:
                        pdf_start = fbytes.find(b'%PDF')
                        clean_pdf_bytes = fbytes[pdf_start:] if pdf_start > 0 else fbytes
                        added = False
                        try:
                            reader = pypdf.PdfReader(io.BytesIO(clean_pdf_bytes))
                            if reader.is_encrypted:
                                reader.decrypt('')
                            for page in reader.pages:
                                writer.add_page(page)
                            added = True
                        except Exception as e_pypdf:
                            logger.warning(f"pypdf non riuscito su {fname}, provo fallback pymupdf: {e_pypdf}")
                            try:
                                import pymupdf
                                doc = pymupdf.open(stream=clean_pdf_bytes, filetype="pdf")
                                if doc.needs_pass:
                                    doc.authenticate("")
                                repaired_buf = doc.tobytes()
                                reader = pypdf.PdfReader(io.BytesIO(repaired_buf))
                                for page in reader.pages:
                                    writer.add_page(page)
                                added = True
                            except Exception as e_mupdf:
                                logger.warning(f"Impossibile leggere PDF {fname} nemmeno con pymupdf: {e_mupdf}")
                        if not added:
                            logger.warning(f"PDF {fname} saltato durante la creazione del documento unificato.")
                    else:
                        # Tratta come immagine (JPEG, PNG, WebP, etc.)
                        try:
                            img = Image.open(io.BytesIO(fbytes)).convert('RGB')
                            img_pdf_buf = io.BytesIO()
                            img.save(img_pdf_buf, format='PDF')
                            reader = pypdf.PdfReader(io.BytesIO(img_pdf_buf.getvalue()))
                            for page in reader.pages:
                                writer.add_page(page)
                        except Exception as e_img:
                            logger.warning(f"Impossibile convertire file {fname} in immagine PDF: {e_img}")

                if len(writer.pages) == 0:
                    return Response({
                        'success': False,
                        'error': 'Impossibile leggere i file selezionati per creare il PDF (verifica che il PDF non sia protetto da password o corrotto).'
                    }, status=status.HTTP_400_BAD_REQUEST)

                final_pdf_buf = io.BytesIO()
                writer.write(final_pdf_buf)
                final_pdf_bytes = final_pdf_buf.getvalue()

                if not final_pdf_bytes:
                    return Response({
                        'success': False,
                        'error': 'Impossibile generare il PDF unificato dai file forniti.'
                    }, status=status.HTTP_400_BAD_REQUEST)

                final_filename = custom_filename or f"{default_base_name}.pdf"
                if not final_filename.lower().endswith('.pdf'):
                    final_filename += '.pdf'

                file_metadata = {
                    'name': final_filename,
                    'parents': [target_folder_id],
                    'description': f"{tipo_label} per {allievo.nome} {allievo.cognome}"
                }
                media = MediaIoBaseUpload(io.BytesIO(final_pdf_bytes), mimetype='application/pdf', resumable=True)
                uploaded = drive_service.files().create(
                    body=file_metadata,
                    media_body=media,
                    fields='id, name, webViewLink',
                    supportsAllDrives=True
                ).execute()

                uploaded_results.append({
                    'id': uploaded.get('id'),
                    'name': uploaded.get('name'),
                    'webViewLink': uploaded.get('webViewLink')
                })
            else:
                # Carica i file singolarmente
                for idx, (fname, fbytes, fmimetype) in enumerate(files_data):
                    ext = ''
                    if '.' in fname:
                        ext = '.' + fname.split('.')[-1]
                    elif fbytes.startswith(b'%PDF'):
                        ext = '.pdf'
                    elif fbytes.startswith(b'\xff\xd8\xff'):
                        ext = '.jpg'
                    elif fbytes.startswith(b'\x89PNG'):
                        ext = '.png'

                    if custom_filename:
                        base = custom_filename
                        if ext and not base.lower().endswith(ext.lower()):
                            out_name = f"{base}_{idx+1}{ext}" if len(files_data) > 1 else f"{base}{ext}"
                        else:
                            out_name = f"{base}_{idx+1}" if len(files_data) > 1 else base
                    else:
                        out_name = f"{default_base_name}_{idx+1}{ext}" if len(files_data) > 1 else f"{default_base_name}{ext}"

                    mtype = 'application/pdf' if ext == '.pdf' else ('image/jpeg' if ext in ('.jpg', '.jpeg') else (fmimetype or 'application/octet-stream'))
                    file_metadata = {
                        'name': out_name,
                        'parents': [target_folder_id],
                        'description': f"{tipo_label} per {allievo.nome} {allievo.cognome}"
                    }
                    media = MediaIoBaseUpload(io.BytesIO(fbytes), mimetype=mtype, resumable=True)
                    uploaded = drive_service.files().create(
                        body=file_metadata,
                        media_body=media,
                        fields='id, name, webViewLink',
                        supportsAllDrives=True
                    ).execute()
                    uploaded_results.append({
                        'id': uploaded.get('id'),
                        'name': uploaded.get('name'),
                        'webViewLink': uploaded.get('webViewLink')
                    })

            # Se è stato specificato o aggiornato il certificato medico con una data di scadenza
            scadenza_certificato = request.data.get('scadenza_certificato_medico')
            if scadenza_certificato and tipo_documento == 'certificati':
                try:
                    import datetime
                    parsed_date = None
                    scad_str = str(scadenza_certificato).strip()
                    for fmt in ('%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y', '%Y-%m-%d'):
                        try:
                            parsed_date = datetime.datetime.strptime(scad_str, fmt).date()
                            break
                        except ValueError:
                            pass
                    if parsed_date:
                        allievo.scadenza_certificato_medico = parsed_date
                        allievo.save(update_fields=['scadenza_certificato_medico'])
                    else:
                        logger.warning(f"Impossibile parsare la data scadenza: {scad_str}")
                except Exception as e:
                    logger.error(f"Errore salvataggio scadenza certificato medico: {e}")

            # Se è un certificato medico e il nuovo upload è andato a buon fine, elimina eventuali certificati precedenti dello stesso allievo
            deleted_old_count = 0
            if tipo_documento == 'certificati' and uploaded_results:
                try:
                    new_ids = {u.get('id') for u in uploaded_results if u.get('id')}
                    new_names_lower = {(u.get('name') or '').lower() for u in uploaded_results if u.get('name')}
                    res_list = drive_service.files().list(
                        q=f"'{target_folder_id}' in parents and trashed = false",
                        spaces='drive',
                        fields='files(id, name, description)',
                        supportsAllDrives=True,
                        includeItemsFromAllDrives=True,
                        pageSize=1000,
                    ).execute()
                    all_in_folder = res_list.get('files', [])

                    full_name_lower = f"{allievo.nome} {allievo.cognome}".strip().lower()
                    rev_name_lower = f"{allievo.cognome} {allievo.nome}".strip().lower()
                    base_lower = default_base_name.lower()
                    rev_base_lower = f"{clean_cognome}_{clean_nome}".strip('_').lower()

                    def _matches_prefix(fname_l, prefix):
                        if not prefix:
                            return False
                        if fname_l == prefix:
                            return True
                        if fname_l.startswith(prefix):
                            return fname_l[len(prefix)] in ('.', '_', '-', ' ')
                        return False

                    for old_f in all_in_folder:
                        old_id = old_f.get('id')
                        if not old_id or old_id in new_ids:
                            continue
                        fname_l = (old_f.get('name') or '').strip().lower()
                        fdesc_l = (old_f.get('description') or '').strip().lower()
                        matches_name = (
                            fname_l in new_names_lower
                            or _matches_prefix(fname_l, base_lower)
                            or _matches_prefix(fname_l, rev_base_lower)
                        )
                        matches_desc = (
                            (full_name_lower and (fdesc_l.endswith(f"per {full_name_lower}") or f"per {full_name_lower} " in fdesc_l))
                            or (rev_name_lower and (fdesc_l.endswith(f"per {rev_name_lower}") or f"per {rev_name_lower} " in fdesc_l))
                        )
                        if matches_name or matches_desc:
                            try:
                                drive_service.files().delete(fileId=old_id, supportsAllDrives=True).execute()
                                deleted_old_count += 1
                                logger.info(f"Vecchio certificato medico eliminato da Drive: {old_f.get('name')} (id: {old_id})")
                            except Exception as del_err:
                                logger.warning(f"Impossibile eliminare il vecchio certificato Drive {old_id}: {del_err}")
                except Exception as list_err:
                    logger.warning(f"Impossibile verificare vecchi certificati su Drive: {list_err}")

            return Response({
                'success': True,
                'message': f"Documento caricato con successo su Google Drive nella cartella '{folder_label}'!",
                'uploaded_files': uploaded_results,
                'deleted_old_files': deleted_old_count,
                'folder_nome': folder_label,
                'tipo_documento': tipo_documento
            })
        except Exception as e:
            logger.error(f"Errore caricamento su Google Drive: {e}")
            return Response({'success': False, 'error': f"Errore caricamento su Google Drive: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)



class JollyViewSet(viewsets.ModelViewSet):
    queryset = Jolly.objects.select_related('allievo').order_by('priorita')
    serializer_class = JollySerializer
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_fields = ['priorita', 'allievo__ruolo', 'allievo__livello']
    ordering_fields = ['priorita']

    @action(detail=False, methods=['post'], url_path='send-message')
    def send_message(self, request):
        """
        API dedicata POST /api/jolly/send-message/
        Input:
          - testo: str (obbligatorio)
          - lezione_ids: list (opzionale, ID lezioni per cui servono i jolly)
          - jolly_ids: list (opzionale, ID specifici jolly da contattare)
          - num_jolly: int (opzionale, quanti jolly contattare in ordine di priorità)
        """
        return send_jolly_message(request)



class LezioneViewSet(viewsets.ModelViewSet):
    queryset = Lezione.objects.select_related('corso', 'corso__scuola', 'argomento').order_by('data', 'corso__orario')
    serializer_class = LezioneSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['corso', 'corso__scuola', 'data', 'argomento']
    search_fields = ['corso__scuola__nome', 'argomento__titolo']
    ordering_fields = ['data', 'corso__orario']

    @action(detail=True, methods=['get'])
    def presenze(self, request, pk=None):
        """Restituisce le presenze per la lezione selezionata, auto-inizializzando gli allievi mancanti."""
        lezione = self.get_object()
        
        # Auto-inizializzazione
        allievi = Allievo.objects.filter(corso=lezione.corso, is_active=True)
        for allievo in allievi:
            Presenza.objects.get_or_create(
                lezione=lezione,
                allievo=allievo,
                defaults={'presente': None, 'fonte': 'manuale'}
            )
            
        presenze = Presenza.objects.filter(lezione=lezione).select_related('allievo')
        serializer = PresenzaSerializer(presenze, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def init_presenze(self, request, pk=None):
        """Inizializza le presenze per tutti gli allievi."""
        lezione = self.get_object()
        allievi = Allievo.objects.filter(corso=lezione.corso, is_active=True)
        created_count = 0
        for allievo in allievi:
            _, created = Presenza.objects.get_or_create(
                lezione=lezione,
                allievo=allievo,
                defaults={'presente': None, 'fonte': 'manuale'}
            )
            if created:
                created_count += 1
        return Response({
            'message': f'Inizializzate {created_count} presenze per {allievi.count()} partecipanti del corso.'
        })

    @action(detail=True, methods=['post'], url_path='aggiungi-jolly')
    def aggiungi_jolly(self, request, pk=None):
        """
        Aggiunge uno o più allievi come Jolly alle presenze della lezione in stato di attesa risposta (presente=None)
        e, se richiesto (invia_whatsapp=True), invia contestualmente il messaggio WhatsApp.
        """
        lezione = self.get_object()
        allievo_id = request.data.get('allievo_id')
        allievo_ids = request.data.get('allievo_ids')

        ids_to_process = []
        if isinstance(allievo_ids, list):
            ids_to_process = [str(i) for i in allievo_ids if i]
        elif allievo_id:
            ids_to_process = [str(allievo_id)]

        if not ids_to_process:
            return Response({'error': 'allievo_id o allievo_ids obbligatorio.'}, status=status.HTTP_400_BAD_REQUEST)

        testo_raw = (request.data.get('testo') or '').strip()
        invia_wa_raw = request.data.get('invia_whatsapp', None)
        invia_wa = bool(invia_wa_raw) if invia_wa_raw is not None else bool(testo_raw)
        aggiungi_come_presente = bool(request.data.get('aggiungi_come_presente', False))

        if invia_wa and not testo_raw:
            cfg = SondaggioMattutinoConfig.objects.filter(corso__isnull=True).first()
            testo_raw = (
                cfg.jolly_testo
                if (cfg and cfg.jolly_testo)
                else "Ciao {nickname}! Abbiamo bisogno del tuo aiuto come Jolly per la lezione delle {orario}. Fammi sapere se sei disponibile! 💃🕺"
            )

        # Estrai orario e info lezione per i placeholder
        orario_str = ""
        if lezione.corso and lezione.corso.orario:
            if hasattr(lezione.corso.orario, 'strftime'):
                orario_str = lezione.corso.orario.strftime('%H:%M')
            else:
                orario_str = str(lezione.corso.orario)[:5]
        if not orario_str and lezione.corso:
            import re
            m = re.search(r'\(?(\d{1,2}:\d{2})\)?', str(lezione.corso))
            if m:
                orario_str = m.group(1)

        corso_nome = str(lezione.corso) if lezione.corso else ""
        data_str = lezione.data.strftime('%d/%m/%Y') if lezione.data else ""

        first_allievo = Allievo.objects.filter(id=ids_to_process[0]).first() if ids_to_process else None
        first_nick = ""
        first_nome = ""
        if first_allievo:
            first_nick = (getattr(first_allievo, 'nickname', '') or '').strip() or (first_allievo.nome or '').strip()
            first_nome = (first_allievo.nome or '').strip()

        presenze_list = []
        whatsapp_info_list = []
        any_created = False

        for aid in ids_to_process:
            allievo = Allievo.objects.filter(id=aid).first()
            if not allievo:
                continue

            presenza_val = True if aggiungi_come_presente else None
            presenza, created = Presenza.objects.update_or_create(
                lezione=lezione,
                allievo=allievo,
                defaults={'presente': presenza_val, 'fonte': 'manuale', 'is_jolly': True}
            )
            if created:
                any_created = True
            presenze_list.append(presenza)

            if invia_wa:
                telefono = (allievo.telefono or '').strip()
                if not telefono or telefono.upper() == 'TBD':
                    whatsapp_info_list.append({
                        'allievo_id': str(allievo.id),
                        'nome': f"{allievo.nome} {allievo.cognome}",
                        'attempted': False,
                        'success': False,
                        'error': f"Nessun numero di telefono valido registrato per {allievo.nome} {allievo.cognome}.",
                    })
                else:
                    nick = (getattr(allievo, 'nickname', '') or '').strip() or (allievo.nome or '').strip()

                    msg_cur = (
                        testo_raw
                        .replace('{orario}', orario_str)
                        .replace('<orario>', orario_str)
                        .replace('{ora}', orario_str)
                        .replace('<ora>', orario_str)
                        .replace('{corso}', corso_nome)
                        .replace('<corso>', corso_nome)
                        .replace('{data}', data_str)
                        .replace('<data>', data_str)
                    )

                    nick_placeholders = ['{nickname}', '<nickname>', '<nome_allievo>', '{nome_allievo}', '{allievo}', '{nome}', '<nome>']
                    has_nick_ph = any(p in msg_cur for p in nick_placeholders)

                    if has_nick_ph:
                        msg_finale = (
                            msg_cur
                            .replace('{nickname}', nick)
                            .replace('<nickname>', nick)
                            .replace('<nome_allievo>', nick)
                            .replace('{nome_allievo}', nick)
                            .replace('{allievo}', nick)
                            .replace('{nome}', nick)
                            .replace('<nome>', nick)
                        )
                    elif len(ids_to_process) > 1 and first_allievo and allievo.id != first_allievo.id:
                        # Se è un invio multiplo e il testo inviato conteneva il nome specifico del primo allievo (es. Rocco),
                        # sostituiamo il nome del primo allievo con il nome dell'allievo corrente.
                        msg_tmp = msg_cur
                        if first_nick and first_nick in msg_tmp:
                            msg_tmp = msg_tmp.replace(first_nick, nick)
                        elif first_nome and first_nome in msg_tmp:
                            msg_tmp = msg_tmp.replace(first_nome, nick)
                        msg_finale = msg_tmp
                    else:
                        msg_finale = msg_cur

                    wa_res = send_whatsapp_message(
                        to=telefono,
                        message=msg_finale,
                        is_group=False,
                    )
                    whatsapp_info_list.append({
                        'allievo_id': str(allievo.id),
                        'nome': f"{allievo.nome} {allievo.cognome}",
                        'attempted': True,
                        'success': bool(wa_res.get('success')),
                        'messaggio': msg_finale,
                        'error': wa_res.get('error'),
                    })

        if not presenze_list:
            return Response({'error': 'Nessun allievo valido trovato.'}, status=status.HTTP_404_NOT_FOUND)

        if not isinstance(allievo_ids, list):
            serializer = PresenzaSerializer(presenze_list[0])
            payload = dict(serializer.data)
            payload['success'] = True
            payload['invia_whatsapp'] = invia_wa
            payload['aggiungi_come_presente'] = aggiungi_come_presente
            if whatsapp_info_list:
                payload['whatsapp'] = whatsapp_info_list[0]
            return Response(payload, status=status.HTTP_201_CREATED if any_created else status.HTTP_200_OK)

        all_wa_success = all(w.get('success', False) for w in whatsapp_info_list) if whatsapp_info_list else True
        payload = {
            'success': True,
            'count': len(presenze_list),
            'invia_whatsapp': invia_wa,
            'aggiungi_come_presente': aggiungi_come_presente,
            'presenze': [PresenzaSerializer(p).data for p in presenze_list],
            'whatsapp_results': whatsapp_info_list,
        }
        if invia_wa:
            payload['whatsapp'] = {
                'attempted': True,
                'success': all_wa_success,
                'count_sent': sum(1 for w in whatsapp_info_list if w.get('success', False)),
                'error': None if all_wa_success else "Invio WhatsApp fallito per alcuni allievi.",
            }
        return Response(payload, status=status.HTTP_201_CREATED if any_created else status.HTTP_200_OK)


    def perform_create(self, serializer):
        instance = serializer.save()
        instance.refresh_from_db()

    def perform_update(self, serializer):
        instance = serializer.save()
        instance.refresh_from_db()

    @action(detail=False, methods=['post'], url_path='rinumera')
    def rinumera(self, request):
        """
        Rinumera le lezioni per uno specifico corso (se fornito) o per tutti i corsi.
        """
        corso_id = request.data.get('corso') or request.query_params.get('corso')
        if corso_id:
            rinumera_lezioni_corso(corso_id)
        else:
            for c in Corso.objects.all():
                rinumera_lezioni_corso(c.id)
        return Response({'message': 'Rinumerazione lezioni completata con successo.'})

    @action(detail=False, methods=['post'], url_path='crea-trimestre')
    def crea_trimestre(self, request):
        """
        Crea in blocco le lezioni per un trimestre.
        Body:
        {
            "corso": "corso_id",
            "lezioni": [
                {"data": "2025-10-06", "titolo": "1/12 - 1° Trimestre"},
                ...
            ]
        }
        """
        corso_id = request.data.get('corso')
        lezioni_data = request.data.get('lezioni', [])
        if not corso_id or not lezioni_data:
            return Response({'error': 'corso e lezioni sono obbligatori.'}, status=status.HTTP_400_BAD_REQUEST)

        corso = Corso.objects.filter(id=corso_id).first()
        if not corso:
            return Response({'error': 'Corso non trovato.'}, status=status.HTTP_404_NOT_FOUND)

        from django.db.models import Q
        has_t1_autunno = Lezione.objects.filter(
            corso=corso,
            data__month__in=[9, 10, 11, 12],
        ).filter(
            Q(titolo__icontains='1° Trimestre') | Q(titolo__icontains='Primo Trimestre') | Q(titolo='')
        ).exists()

        created = []
        for idx_item, item in enumerate(lezioni_data, start=1):
            raw_titolo = (item.get('titolo') or '').strip()
            raw_data = item['data']
            if isinstance(raw_data, str):
                try:
                    parsed_dt = datetime.datetime.strptime(raw_data[:10], '%Y-%m-%d').date()
                except ValueError:
                    parsed_dt = None
            else:
                parsed_dt = raw_data

            if (
                has_t1_autunno
                and parsed_dt
                and parsed_dt.month in (1, 2, 3, 4, 5, 6)
                and ('1° trimestre' in raw_titolo.lower() or 'primo trimestre' in raw_titolo.lower() or not raw_titolo)
            ):
                auto_trim = '2° Trimestre' if parsed_dt.month in (1, 2, 3) else '3° Trimestre'
                raw_titolo = f"{idx_item}/{len(lezioni_data)} - {auto_trim}"

            lez = Lezione(
                corso=corso,
                data=raw_data,
                titolo=raw_titolo,
                argomento_id=item.get('argomento')
            )
            lez._skip_renumber = True
            lez.save()
            created.append(lez)

        rinumera_lezioni_corso(corso.id)
        created = list(Lezione.objects.filter(id__in=[l.id for l in created]).order_by('data'))

        return Response(self.get_serializer(created, many=True).data, status=status.HTTP_201_CREATED)


class PresenzaViewSet(viewsets.ModelViewSet):
    queryset = Presenza.objects.select_related('lezione', 'allievo').all()
    serializer_class = PresenzaSerializer
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_fields = ['lezione', 'allievo', 'presente', 'lezione__corso']
    ordering_fields = ['timestamp', 'allievo__cognome']

    @action(detail=False, methods=['post'])
    def batch_update(self, request):
        """
        Aggiornamento massivo presenze per una lezione.
        Riceve: { 'lezione_id': 'uuid', 'presenze': [{'allievo_id': 'uuid', 'presente': bool}] }
        """
        lezione_id = request.data.get('lezione_id')
        presenze_data = request.data.get('presenze', [])

        if not lezione_id:
            return Response({'error': 'lezione_id obbligatorio.'}, status=status.HTTP_400_BAD_REQUEST)

        lezione = Lezione.objects.filter(id=lezione_id).first()
        if not lezione:
            return Response({'error': 'Lezione non trovata.'}, status=status.HTTP_404_NOT_FOUND)

        updated_count = 0
        for item in presenze_data:
            allievo_id = item.get('allievo_id')
            presente_val = item.get('presente', None)
            fonte_val = item.get('fonte', 'manuale')
            if allievo_id:
                Presenza.objects.update_or_create(
                    lezione=lezione,
                    allievo_id=allievo_id,
                    defaults={'presente': presente_val, 'fonte': fonte_val}
                )
                updated_count += 1

        return Response({
            'success': True,
            'message': f'{updated_count} presenze salvate con successo.'
        })


class PagamentoViewSet(viewsets.ModelViewSet):
    queryset = Pagamento.objects.select_related('allievo', 'corso', 'corso__scuola').prefetch_related('ricevute').all()
    serializer_class = PagamentoSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['allievo', 'corso', 'corso__scuola', 'trimestre']
    search_fields = ['allievo__nome', 'allievo__cognome', 'corso__scuola__nome', 'causale', 'note']
    ordering_fields = ['data_pagamento', 'importo']

    def get_queryset(self):
        qs = super().get_queryset()
        data_da = self.request.query_params.get('data_da') or self.request.query_params.get('data_inizio') or self.request.query_params.get('date_from')
        data_a = self.request.query_params.get('data_a') or self.request.query_params.get('data_fine') or self.request.query_params.get('date_to')
        data_esatta = self.request.query_params.get('data') or self.request.query_params.get('data_pagamento')
        if data_esatta:
            qs = qs.filter(data_pagamento=data_esatta)
        else:
            if data_da:
                qs = qs.filter(data_pagamento__gte=data_da)
            if data_a:
                qs = qs.filter(data_pagamento__lte=data_a)

        has_ricevuta = self.request.query_params.get('has_ricevuta')
        if has_ricevuta is not None:
            if str(has_ricevuta).lower() in ['true', '1']:
                qs = qs.filter(ricevute__isnull=False).distinct()
            elif str(has_ricevuta).lower() in ['false', '0']:
                qs = qs.filter(ricevute__isnull=True)
        return qs

    @action(detail=True, methods=['get'], url_path='pdf')
    def pdf(self, request, pk=None):
        """Restituisce il PDF della ricevuta compilato dal template per il pagamento specificato."""
        pagamento = self.get_object()
        try:
            allievo_nome = f"{pagamento.allievo.nome} {pagamento.allievo.cognome}" if pagamento.allievo else "Ricevuta"
            numero = str(pagamento.id)[:6].upper()
            anno = pagamento.data_pagamento.year if pagamento.data_pagamento else timezone.now().year
            causale = pagamento.causale
            if not causale:
                causale = f"Quota corso {pagamento.corso.nome if pagamento.corso else ''}"
                if pagamento.trimestre:
                    causale += f" ({pagamento.get_trimestre_display()})"

            pdf_bytes = genera_pdf_ricevuta_da_template(
                numero=numero,
                anno=anno,
                intestatario=allievo_nome,
                importo=pagamento.importo,
                causale=causale,
                data_emissione=pagamento.data_pagamento or timezone.now().date()
            )
            if not pdf_bytes:
                return Response({'error': 'Template ricevuta non trovato o non configurato.'}, status=status.HTTP_404_NOT_FOUND)

            filename = f"ricevuta_pagamento_{pagamento.id}.pdf"
            response = HttpResponse(pdf_bytes, content_type='application/pdf')
            response['Content-Disposition'] = f'inline; filename="{filename}"'
            return response
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class MessageTemplateViewSet(viewsets.ModelViewSet):
    queryset = MessageTemplate.objects.all()
    serializer_class = MessageTemplateSerializer


class MessageLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = MessageLog.objects.select_related('lezione', 'template').all().order_by('-timestamp')
    serializer_class = MessageLogSerializer
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_fields = ['lezione', 'status']


class MatchViewSet(viewsets.ModelViewSet):
    queryset = Match.objects.select_related('lezione', 'leader', 'follower').all()
    serializer_class = MatchSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['lezione', 'is_rotation']

    @action(detail=False, methods=['post'])
    def generate(self, request):
        """Genera le coppie per una data lezione tra gli allievi con presenza=True."""
        lezione_id = request.data.get('lezione_id')
        if not lezione_id:
            return Response({'error': 'lezione_id obbligatorio.'}, status=status.HTTP_400_BAD_REQUEST)

        lezione = Lezione.objects.filter(id=lezione_id).first()
        if not lezione:
            return Response({'error': 'Lezione non trovata.'}, status=status.HTTP_404_NOT_FOUND)

        stats = generate_matches(lezione.id)
        matches = Match.objects.filter(lezione=lezione).select_related('leader', 'follower')
        serializer = self.get_serializer(matches, many=True)
        return Response({
            'stats': stats,
            'matches': serializer.data
        })


class RecurringScheduleViewSet(viewsets.ModelViewSet):
    queryset = RecurringSchedule.objects.select_related('corso').all()
    serializer_class = RecurringScheduleSerializer


# ─── 2.4 Endpoint Invio Messaggi Jolly ──────────────────────────

@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def send_jolly_message(request):
    """
    API dedicata POST /api/jolly/send-message/
    Input:
      - testo: str (obbligatorio)
      - lezione_ids: list (opzionale, ID lezioni per cui servono i jolly)
      - jolly_ids: list (opzionale, ID specifici jolly da contattare)
      - num_jolly: int (opzionale, quanti jolly contattare in ordine di priorità)
    """
    testo = request.data.get('testo', '').strip()
    lezione_ids = request.data.get('lezione_ids', [])
    jolly_ids = request.data.get('jolly_ids', [])
    num_jolly = request.data.get('num_jolly', 0)

    if not testo:
        return Response(
            {'error': 'Il testo del messaggio è obbligatorio.'},
            status=status.HTTP_400_BAD_REQUEST
        )

    # Selezione dei jolly
    if jolly_ids:
        jolly_list = list(Jolly.objects.filter(id__in=jolly_ids).select_related('allievo'))
    elif num_jolly and int(num_jolly) > 0:
        jolly_list = list(Jolly.objects.order_by('priorita').select_related('allievo')[:int(num_jolly)])
    else:
        # Se non specificato, invia a tutti i jolly ordinati per priorità
        jolly_list = list(Jolly.objects.order_by('priorita').select_related('allievo'))

    if not jolly_list:
        return Response(
            {'error': 'Nessun jolly trovato con i criteri specificati.'},
            status=status.HTTP_404_NOT_FOUND
        )

    messaggio_finale = testo

    results = []
    success_count = 0
    for jolly in jolly_list:
        allievo = jolly.allievo
        nick = (allievo.nickname or '').strip() or (allievo.nome or '').strip()
        msg_personalizzato = (
            messaggio_finale
            .replace('{nickname}', nick)
            .replace('<nickname>', nick)
            .replace('{allievo}', nick)
            .replace('{nome}', nick)
        )
        res = send_whatsapp_message(
            to=allievo.telefono,
            message=msg_personalizzato,
            is_group=False
        )
        is_ok = bool(res.get('success'))
        if is_ok:
            success_count += 1
        results.append({
            'jolly_id': str(jolly.id),
            'allievo_nome': f"{allievo.nome} {allievo.cognome}",
            'telefono': allievo.telefono,
            'priorita': jolly.priorita,
            'success': is_ok,
            'error': res.get('error')
        })

    return Response({
        'success': True,
        'totale_contattati': len(results),
        'inviati_con_successo': success_count,
        'dettagli': results
    })


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def api_resolve_whatsapp_group(request):
    """
    Risolve un link di invito o codice WhatsApp nel JID reale e metadati del gruppo.
    """
    link = request.data.get('link') or request.data.get('input') or ''
    if not link:
        return Response(
            {'success': False, 'error': "Link d'invito o codice WhatsApp mancante."},
            status=status.HTTP_400_BAD_REQUEST
        )
    res = resolve_group_link(link)
    if res.get('success'):
        return Response(res, status=status.HTTP_200_OK)
    else:
        return Response(res, status=status.HTTP_400_BAD_REQUEST)


def sync_daemon_schedule(orario_str):
    """
    Sincronizza o aggiorna l'orario del task pianificato in Django-Q
    in base alla configurazione impostata dall'utente.
    """
    try:
        from django_q.models import Schedule
        parts = (orario_str or '08:00').split(':')
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0

        now = timezone.localtime(timezone.now())
        target_time = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target_time <= now:
            target_time += datetime.timedelta(days=1)

        sched = Schedule.objects.filter(func='core.tasks.invia_sondaggio_mattutino_giornaliero').first()
        if sched:
            sched.next_run = target_time
            sched.save()
        else:
            Schedule.objects.create(
                name='Sondaggio Mattutino Giornaliero',
                func='core.tasks.invia_sondaggio_mattutino_giornaliero',
                schedule_type=Schedule.DAILY,
                next_run=target_time
            )
    except Exception as e:
        print(f"Errore sincronizzazione schedule Django-Q: {e}")


def sync_sollecito_schedule(sollecito_orario_str, attivo=True):
    """
    Sincronizza o aggiorna l'orario del task pianificato per il sollecito di mancata risposta in Django-Q.
    """
    try:
        from django_q.models import Schedule
        sched = Schedule.objects.filter(func='core.tasks.controlla_e_invia_solleciti_mancata_risposta').first()
        old_sched = Schedule.objects.filter(func='core.tasks.invia_sollecito_giornaliero').first()
        if old_sched:
            old_sched.delete()

        if not attivo:
            if sched:
                sched.delete()
            return

        parts = (sollecito_orario_str or '16:00').split(':')
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0

        now = timezone.localtime(timezone.now())
        target_time = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target_time <= now:
            target_time += datetime.timedelta(days=1)

        if sched:
            sched.next_run = target_time
            sched.save()
        else:
            Schedule.objects.create(
                name='Sollecito Presenze Mancata Risposta',
                func='core.tasks.controlla_e_invia_solleciti_mancata_risposta',
                schedule_type=Schedule.DAILY,
                next_run=target_time
            )
    except Exception as e:
        print(f"Errore sincronizzazione sollecito Django-Q: {e}")


class SondaggioMattutinoViewSet(viewsets.ModelViewSet):
    """
    CRUD configurazione sondaggio mattutino, impostazione orario/giorni demone, sollecito e invio manuale.
    """
    queryset = SondaggioMattutinoConfig.objects.all().select_related('corso', 'corso__scuola')
    serializer_class = SondaggioMattutinoConfigSerializer
    permission_classes = [permissions.IsAuthenticated]

    @action(detail=False, methods=['get', 'post'], url_path='daemon-config')
    def daemon_config(self, request):
        config = SondaggioMattutinoConfig.objects.filter(corso__isnull=True).first()
        if not config:
            config = SondaggioMattutinoConfig.objects.create(
                corso=None,
                orario='08:00',
                giorni_settimana='0,1,2,3,4,5,6',
                testo="Buongiorno ragazzi! 🕺💃 Vi ricordiamo che oggi c'è lezione per il corso {corso} alle {orario}.\nChi di voi sarà presente stasera? Rispondete al sondaggio per confermare la vostra presenza!",
                is_poll=True,
                poll_opzione_1="Ci sono! 🕺💃",
                poll_opzione_2="Non ci sono 🚫",
                is_active=True,
                sollecito_attivo=False,
                sollecito_orario='16:00'
            )

        if request.method == 'POST':
            data = request.data
            if 'orario' in data:
                config.orario = data['orario']
            if 'giorni_settimana' in data:
                config.giorni_settimana = data['giorni_settimana']
            if 'testo' in data:
                config.testo = data['testo']
            if 'is_poll' in data:
                config.is_poll = bool(data['is_poll'])
            if 'poll_opzione_1' in data:
                config.poll_opzione_1 = data['poll_opzione_1']
            if 'poll_opzione_2' in data:
                config.poll_opzione_2 = data['poll_opzione_2']
            if 'is_active' in data:
                config.is_active = bool(data['is_active'])
            if 'sollecito_attivo' in data:
                config.sollecito_attivo = bool(data['sollecito_attivo'])
            if 'sollecito_ore_attesa' in data:
                try:
                    config.sollecito_ore_attesa = max(1, int(data['sollecito_ore_attesa']))
                except (ValueError, TypeError):
                    pass
            if 'sollecito_orario' in data:
                config.sollecito_orario = data['sollecito_orario']
            if 'sollecito_testo' in data:
                config.sollecito_testo = data['sollecito_testo']
            if 'jolly_testo' in data:
                config.jolly_testo = data['jolly_testo']
            if 'modulo_tesseramento_testo' in data:
                config.modulo_tesseramento_testo = data['modulo_tesseramento_testo']
            if 'ricevuta_testo' in data:
                config.ricevuta_testo = data['ricevuta_testo']
            if 'istruzioni_pagamento_testo' in data:
                config.istruzioni_pagamento_testo = data['istruzioni_pagamento_testo']

            config.save()
            sync_daemon_schedule(config.orario)
            sync_sollecito_schedule(config.sollecito_orario, config.sollecito_attivo)

        serializer = self.get_serializer(config)
        return Response(serializer.data)

    @action(detail=False, methods=['post'], url_path='invia-manuale')
    def invia_manuale(self, request):
        corso_ids = request.data.get('corso_ids', [])
        testo = request.data.get('testo', '')
        is_poll = request.data.get('is_poll', True)
        poll_opzioni = request.data.get('poll_opzioni', None)

        if not corso_ids:
            return Response(
                {'success': False, 'error': "Seleziona almeno un corso a cui inviare il sondaggio."},
                status=status.HTTP_400_BAD_REQUEST
            )

        results = invia_sondaggio_manuale_corsi(
            corso_ids=corso_ids,
            testo_custom=testo,
            is_poll=is_poll,
            poll_opzioni=poll_opzioni
        )

        success_count = sum(1 for r in results if r.get('success'))
        return Response({
            'success': True,
            'totale_corsi': len(results),
            'inviati_con_successo': success_count,
            'dettagli': results
        })

    @action(detail=False, methods=['post'], url_path='esegui-demone-ora')
    def esegui_demone_ora(self, request):
        """Esegue immediatamente il controllo del demone per oggi."""
        try:
            invia_sondaggio_mattutino_giornaliero()
            return Response({'success': True, 'message': 'Esecuzione demone avviata con successo.'})
        except Exception as e:
            return Response({'success': False, 'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'], url_path='invia-sollecito-ora')
    def invia_sollecito_ora(self, request):
        """Invia immediatamente il messaggio di sollecito per oggi o per i corsi selezionati."""
        try:
            corso_ids = request.data.get('corso_ids', None)
            res = invia_messaggio_sollecito(corso_ids=corso_ids)
            return Response(res)
        except Exception as e:
            return Response({'success': False, 'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'], url_path='invia-sollecito-mancata-risposta-ora')
    def invia_sollecito_mancata_risposta_ora(self, request):
        """Invia immediatamente il sollecito individuale a tutti gli allievi di oggi che non hanno ancora risposto."""
        try:
            from .tasks import controlla_e_invia_solleciti_mancata_risposta
            lezione_id = request.data.get('lezione_id')
            corso_ids = request.data.get('corso_ids')
            force = request.data.get('force', True)
            res = controlla_e_invia_solleciti_mancata_risposta(
                lezione_id=lezione_id,
                corso_ids=corso_ids,
                force=force
            )
            return Response(res)
        except Exception as e:
            return Response({'success': False, 'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

class GeminiLogViewSet(viewsets.ModelViewSet):
    serializer_class = GeminiLogSerializer
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_fields = ['esito_interpretato', 'allievo', 'lezione', 'corso']
    ordering_fields = ['timestamp']

    def get_queryset(self):
        # Retention massima 12 ore: pulizia automatica prima della risposta
        GeminiLog.cleanup_expired()
        cutoff = timezone.now() - datetime.timedelta(hours=GeminiLog.RETENTION_HOURS)
        return GeminiLog.objects.filter(timestamp__gte=cutoff).order_by('-timestamp')

    @action(detail=False, methods=['delete', 'post'], url_path='clear-all')
    def clear_all(self, request):
        """Elimina tutti i log di Gemini salvati nel database."""
        count = GeminiLog.objects.count()
        GeminiLog.objects.all().delete()
        return Response({'success': True, 'deleted': count, 'message': f'{count} log Gemini eliminati con successo.'})

    @action(detail=True, methods=['post'], url_path='retry')
    def retry(self, request, pk=None):
        """Riesegue la chiamata a Gemini per questo specifico log e aggiorna le presenze."""
        from .gemini_service import retry_gemini_log
        success, res = retry_gemini_log(pk)
        if success:
            serializer = self.get_serializer(res)
            return Response({'success': True, 'log': serializer.data, 'message': 'Log rieseguito con successo.'})
        return Response({'success': False, 'error': str(res)}, status=status.HTTP_400_BAD_REQUEST)


class DocumentTemplateViewSet(viewsets.ModelViewSet):
    queryset = DocumentTemplate.objects.all()
    serializer_class = DocumentTemplateSerializer
    lookup_field = 'chiave'

    def list(self, request, *args, **kwargs):
        # Assicura che i template predefiniti esistano
        predefiniti = [
            ('ricevuta', 'Template Ricevuta Pagamento', 'Template PDF utilizzato per la generazione delle ricevute di pagamento quote e corsi.'),
            ('modulo_tesseramento', 'Modulo di Tesseramento', 'Modulo PDF ufficiale per la richiesta o rinnovo del tesseramento degli allievi.'),
            ('verbale_rendiconto', 'Verbale Approvazione Rendiconto', 'Modello di verbale assembleare per l\'approvazione del rendiconto economico-finanziario annuale.'),
            ('verbale_ammissione_socio', 'Verbale di Ammissione Socio', 'Modello di verbale del Consiglio Direttivo per l\'ammissione e iscrizione a libro soci dei nuovi associati.'),
            ('tessera_associativa', 'Tessera Associativa', 'Template PDF della tessera associativa del socio, compilato automaticamente con numero, nome, cognome e tessera ACSI.')
        ]
        for chiave, nome, desc in predefiniti:
            DocumentTemplate.objects.get_or_create(
                chiave=chiave,
                defaults={'nome': nome, 'descrizione': desc}
            )
        return super().list(request, *args, **kwargs)

    @action(detail=True, methods=['post'], url_path='upload')
    def upload_file(self, request, chiave=None):
        template = self.get_object()
        file_obj = request.FILES.get('file')
        if not file_obj:
            return Response({'success': False, 'error': 'Nessun file fornito.'}, status=status.HTTP_400_BAD_REQUEST)

        # Se esiste già un file, rimuovilo prima dal disco
        if template.file:
            try:
                template.file.delete(save=False)
            except Exception:
                pass

        template.file = file_obj
        template.save()

        serializer = self.get_serializer(template)
        return Response({'success': True, 'template': serializer.data})

    @action(detail=True, methods=['post', 'delete'], url_path='remove')
    def remove_file(self, request, chiave=None):
        template = self.get_object()
        if template.file:
            try:
                template.file.delete(save=False)
            except Exception:
                pass
            template.file = None
            template.save()

        serializer = self.get_serializer(template)
        return Response({'success': True, 'template': serializer.data})

    @action(detail=True, methods=['get'], url_path='file', permission_classes=[permissions.AllowAny])
    def download_file(self, request, chiave=None):
        template = self.get_object()
        if not template.file:
            raise Http404("Nessun file associato a questo template.")
        try:
            fn = template.filename.lower()
            if fn.endswith('.docx'):
                ct = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
            elif fn.endswith('.doc'):
                ct = 'application/msword'
            else:
                ct = 'application/pdf'
            return FileResponse(template.file.open('rb'), content_type=ct, filename=template.filename)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_404_NOT_FOUND)


class RicevutaViewSet(viewsets.ModelViewSet):
    queryset = Ricevuta.objects.all().order_by('-anno', '-numero')
    serializer_class = RicevutaSerializer
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_fields = ['anno', 'allievo']
    ordering_fields = ['numero', 'anno', 'data', 'importo', 'created_at']

    def get_queryset(self):
        qs = super().get_queryset()
        data_da = self.request.query_params.get('data_da') or self.request.query_params.get('data_inizio') or self.request.query_params.get('date_from')
        data_a = self.request.query_params.get('data_a') or self.request.query_params.get('data_fine') or self.request.query_params.get('date_to')
        data_esatta = self.request.query_params.get('data') or self.request.query_params.get('data_ricevuta')
        if data_esatta:
            qs = qs.filter(data=data_esatta)
        else:
            if data_da:
                qs = qs.filter(data__gte=data_da)
            if data_a:
                qs = qs.filter(data__lte=data_a)

        anno = self.request.query_params.get('anno')
        if anno:
            try:
                qs = qs.filter(anno=int(anno))
            except ValueError:
                pass
        search = self.request.query_params.get('search')
        if search:
            from django.db.models import Q
            qs = qs.filter(
                Q(intestatario__icontains=search) |
                Q(causale__icontains=search) |
                Q(note__icontains=search) |
                Q(numero__icontains=search)
            )
        return qs

    def perform_create(self, serializer):
        serializer.save()

    @action(detail=False, methods=['get'], url_path='anni')
    def get_anni(self, request):
        """Restituisce l'elenco degli anni per cui esistono ricevute, includendo l'anno corrente."""
        curr_year = timezone.now().year
        anni_db = list(Ricevuta.objects.values_list('anno', flat=True).distinct())
        anni_cont = list(ContatoreRicevute.objects.values_list('anno', flat=True).distinct())
        tutti_anni = sorted(list(set(anni_db + anni_cont + [curr_year])), reverse=True)
        return Response({'anni': tutti_anni, 'anno_corrente': curr_year})

    @action(detail=False, methods=['get'], url_path='contatore')
    def get_contatore(self, request):
        """Restituisce il contatore di ricevute per l'anno specificato (default anno corrente)."""
        anno_param = request.query_params.get('anno')
        curr_year = timezone.now().year
        try:
            anno = int(anno_param) if anno_param else curr_year
        except ValueError:
            anno = curr_year

        contatore, created = ContatoreRicevute.objects.get_or_create(
            anno=anno,
            defaults={'ultimo_numero': 0}
        )
        if created:
            from django.db.models import Max
            max_existing = Ricevuta.objects.filter(anno=anno).aggregate(m=Max('numero'))['m'] or 0
            if max_existing > 0:
                contatore.ultimo_numero = max_existing
                contatore.save()

        conteggio_emesse = Ricevuta.objects.filter(anno=anno).count()

        return Response({
            'anno': anno,
            'ultimo_numero': contatore.ultimo_numero,
            'prossimo_numero': contatore.ultimo_numero + 1,
            'conteggio_emesse': conteggio_emesse,
            'is_anno_corrente': (anno == curr_year),
        })

    @action(detail=False, methods=['post'], url_path='aggiorna-contatore')
    def aggiorna_contatore(self, request):
        """Permette di modificare il contatore (ultimo_numero) per un anno specificato."""
        anno = request.data.get('anno')
        ultimo_numero = request.data.get('ultimo_numero')

        curr_year = timezone.now().year
        try:
            anno = int(anno) if anno is not None else curr_year
        except ValueError:
            anno = curr_year

        if ultimo_numero is None:
            return Response({'error': 'Campo ultimo_numero obbligatorio.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            ultimo_numero = int(ultimo_numero)
            if ultimo_numero < 0:
                return Response({'error': 'Il numero deve essere maggiore o uguale a 0.'}, status=status.HTTP_400_BAD_REQUEST)
        except ValueError:
            return Response({'error': 'Valore ultimo_numero non valido.'}, status=status.HTTP_400_BAD_REQUEST)

        contatore, _ = ContatoreRicevute.objects.get_or_create(
            anno=anno,
            defaults={'ultimo_numero': ultimo_numero}
        )
        contatore.ultimo_numero = ultimo_numero
        contatore.save()

        conteggio_emesse = Ricevuta.objects.filter(anno=anno).count()
        return Response({
            'success': True,
            'anno': anno,
            'ultimo_numero': contatore.ultimo_numero,
            'prossimo_numero': contatore.ultimo_numero + 1,
            'conteggio_emesse': conteggio_emesse,
        })

    @action(detail=True, methods=['get'], url_path='pdf')
    def pdf(self, request, pk=None):
        """Restituisce il PDF compilato dal template per la ricevuta specificata."""
        ricevuta = self.get_object()
        try:
            pdf_bytes = genera_pdf_ricevuta_da_template(
                numero=ricevuta.numero,
                anno=ricevuta.anno,
                intestatario=ricevuta.intestatario,
                importo=ricevuta.importo,
                causale=ricevuta.causale,
                data_emissione=ricevuta.data
            )
            if not pdf_bytes:
                return Response({'error': 'Template ricevuta non trovato o non configurato.'}, status=status.HTTP_404_NOT_FOUND)

            filename = f"ricevuta_{ricevuta.numero}_{ricevuta.anno}.pdf"
            response = HttpResponse(pdf_bytes, content_type='application/pdf')
            response['Content-Disposition'] = f'inline; filename="{filename}"'
            return response
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['post'], url_path='upload-to-drive')
    def upload_to_drive(self, request, pk=None):
        """Salva la ricevuta PDF su Google Drive nella cartella configurata per le Ricevute."""
        ricevuta = self.get_object()
        config = GoogleDriveConfig.get_instance()
        if not config.is_configured:
            return Response({
                'success': False,
                'error': 'Google Drive non configurato. Vai in Impostazioni > Google Drive per caricare la chiave privata.'
            }, status=status.HTTP_400_BAD_REQUEST)

        target_folder_id = config.folder_ricevute_id or config.folder_id
        if not target_folder_id:
            return Response({
                'success': False,
                'error': 'Nessuna cartella di destinazione impostata per le Ricevute. Selezionala in Impostazioni > Google Drive.'
            }, status=status.HTTP_400_BAD_REQUEST)

        try:
            pdf_bytes = genera_pdf_ricevuta_da_template(
                numero=ricevuta.numero,
                anno=ricevuta.anno,
                intestatario=ricevuta.intestatario,
                importo=ricevuta.importo,
                causale=ricevuta.causale,
                data_emissione=ricevuta.data
            )
            if not pdf_bytes:
                return Response({'success': False, 'error': 'Impossibile generare il PDF dal template.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

            from googleapiclient.http import MediaIoBaseUpload
            import io

            drive_service = get_google_drive_service(config)

            safe_name = "".join(c for c in ricevuta.intestatario if c.isalnum() or c in (' ', '_', '-')).strip().replace(' ', '_')
            filename = f"Ricevuta_{ricevuta.numero:02d}_{ricevuta.anno}_{safe_name}.pdf"

            file_metadata = {
                'name': filename,
                'parents': [target_folder_id],
                'description': f"Ricevuta {ricevuta.numero_display} per {ricevuta.intestatario} (€ {ricevuta.importo:.2f})"
            }

            media = MediaIoBaseUpload(io.BytesIO(pdf_bytes), mimetype='application/pdf', resumable=True)
            uploaded_file = drive_service.files().create(
                body=file_metadata,
                media_body=media,
                fields='id, name, webViewLink',
                supportsAllDrives=True
            ).execute()

            ricevuta.caricata_drive = True
            ricevuta.data_caricamento_drive = timezone.now()
            ricevuta.drive_file_id = uploaded_file.get('id', '')
            ricevuta.save(update_fields=['caricata_drive', 'data_caricamento_drive', 'drive_file_id', 'updated_at'])

            return Response({
                'success': True,
                'file_id': uploaded_file.get('id'),
                'filename': uploaded_file.get('name'),
                'webViewLink': uploaded_file.get('webViewLink'),
                'folder_nome': config.folder_ricevute_nome or target_folder_id
            })
        except Exception as e:
            return Response({'success': False, 'error': f"Errore caricamento su Google Drive: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['post'], url_path='send-whatsapp')
    def send_whatsapp(self, request, pk=None):
        """Invia il PDF della ricevuta via WhatsApp all'intestatario."""
        ricevuta = self.get_object()
        telefono = (request.data.get('telefono') or '').strip()
        if not telefono and ricevuta.allievo and ricevuta.allievo.telefono:
            telefono = ricevuta.allievo.telefono.strip()

        if not telefono:
            return Response({
                'success': False,
                'error': "Numero di telefono mancante. Specifica il numero WhatsApp dell'intestatario."
            }, status=status.HTTP_400_BAD_REQUEST)

        messaggio = request.data.get('messaggio')
        if not messaggio or not str(messaggio).strip():
            cfg = SondaggioMattutinoConfig.objects.filter(corso__isnull=True).first()
            tmpl = cfg.ricevuta_testo if (cfg and cfg.ricevuta_testo and cfg.ricevuta_testo.strip()) else (
                "Gentile {nickname}, in allegato la ricevuta {numero} del {data} di € {importo} per \"{causale}\"."
            )
            nick = ''
            if ricevuta.allievo:
                nick = (ricevuta.allievo.nickname or ricevuta.allievo.nome or '').strip()
            elif ricevuta.pagamento and ricevuta.pagamento.allievo:
                nick = (ricevuta.pagamento.allievo.nickname or ricevuta.pagamento.allievo.nome or '').strip()
            if not nick and ricevuta.intestatario:
                parts = ricevuta.intestatario.strip().split()
                if len(parts) >= 2:
                    matched = Allievo.objects.filter(nome__iexact=parts[0], cognome__iexact=' '.join(parts[1:])).first()
                    if matched:
                        nick = (matched.nickname or matched.nome or '').strip()
                if not nick and parts:
                    nick = parts[0]
            data_str = ricevuta.data.strftime('%d/%m/%Y') if ricevuta.data else ''
            messaggio = tmpl.replace('{nickname}', nick)\
                            .replace('<nickname>', nick)\
                            .replace('{numero}', ricevuta.numero_display)\
                            .replace('{data}', data_str)\
                            .replace('{importo}', f"{ricevuta.importo:.2f}")\
                            .replace('{causale}', ricevuta.causale or '')\
                            .replace('{intestatario}', ricevuta.intestatario or '')\
                            .replace('{nome_completo}', ricevuta.intestatario or '')

        try:
            pdf_bytes = genera_pdf_ricevuta_da_template(
                numero=ricevuta.numero,
                anno=ricevuta.anno,
                intestatario=ricevuta.intestatario,
                importo=ricevuta.importo,
                causale=ricevuta.causale,
                data_emissione=ricevuta.data
            )
            if not pdf_bytes:
                return Response({'success': False, 'error': 'Impossibile generare il PDF dal template.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

            from .wa_client import send_whatsapp_document
            safe_name = "".join(c for c in ricevuta.intestatario if c.isalnum() or c in (' ', '_', '-')).strip().replace(' ', '_')
            filename = f"Ricevuta_{ricevuta.numero:02d}_{ricevuta.anno}_{safe_name}.pdf"

            res = send_whatsapp_document(
                to=telefono,
                file_bytes=pdf_bytes,
                filename=filename,
                caption=messaggio
            )

            if res.get('success'):
                ricevuta.inviata_whatsapp = True
                ricevuta.data_invio_whatsapp = timezone.now()
                ricevuta.save(update_fields=['inviata_whatsapp', 'data_invio_whatsapp', 'updated_at'])
                return Response({
                    'success': True,
                    'message': f"Ricevuta inviata con successo via WhatsApp a {telefono}!"
                })
            else:
                return Response({
                    'success': False,
                    'error': res.get('error', 'Errore gateway WhatsApp')
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        except Exception as e:
            return Response({'success': False, 'error': f"Errore invio WhatsApp: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['post'], url_path='inserisci-in-cassa')
    def inserisci_in_cassa(self, request, pk=None):
        """
        Crea un movimento di entrata in Prima Nota Cassa (Bilancio) per questa ricevuta,
        oppure restituisce errore se è già presente a bilancio.
        """
        ricevuta = self.get_object()
        if ricevuta.in_bilancio:
            return Response({
                'error': f'La ricevuta {ricevuta.numero_display} è già stata aggiunta alla Prima Nota Cassa (Bilancio).'
            }, status=status.HTTP_400_BAD_REQUEST)

        categoria = request.data.get('categoria')
        if not categoria:
            causale_lower = (ricevuta.causale or '').lower()
            if 'tesser' in causale_lower or 'associat' in causale_lower or 'iscrizion' in causale_lower:
                categoria = 'Tesseramenti'
            elif 'stage' in causale_lower or 'workshop' in causale_lower:
                categoria = 'Stage / Workshop'
            elif 'privat' in causale_lower:
                categoria = 'Lezioni private'
            elif 'milong' in causale_lower or 'serat' in causale_lower:
                categoria = 'Milonghe / Serate'
            elif 'donazion' in causale_lower or 'contribut' in causale_lower:
                categoria = 'Donazioni / Contributi'
            else:
                categoria = 'Quote corsi'

        descrizione = request.data.get('descrizione')
        if not descrizione:
            descrizione = f"Ricevuta {ricevuta.numero_display} - {ricevuta.intestatario}"

        data_mov = request.data.get('data') or ricevuta.data
        note_mov = request.data.get('note')
        if note_mov is None:
            note_mov = f"Generato automaticamente da Ricevuta {ricevuta.numero_display} ({ricevuta.causale})"
            if ricevuta.note:
                note_mov += f". {ricevuta.note}"

        movimento = MovimentoPrimaNota.objects.create(
            data=data_mov,
            descrizione=descrizione,
            categoria=categoria,
            tipo='entrata',
            importo=ricevuta.importo,
            note=note_mov.strip()
        )

        ricevuta.movimento_cassa = movimento
        ricevuta.save()

        return Response({
            'success': True,
            'message': f"Entrata per Ricevuta {ricevuta.numero_display} inserita con successo in Prima Nota Cassa!",
            'ricevuta': RicevutaSerializer(ricevuta).data,
            'movimento_id': str(movimento.id),
        }, status=status.HTTP_201_CREATED)


def get_google_drive_service(config=None):
    """
    Inizializza e restituisce il servizio Google Drive v3 autorizzato,
    utilizzando le credenziali OAuth 2.0 (account personale) o Service Account
    in base alla configurazione attiva.
    """
    if not config:
        config = GoogleDriveConfig.get_instance()
    if not config.is_configured:
        raise ValueError('Google Drive non è configurato. Completa l\'accesso in Impostazioni > Google Drive.')

    from googleapiclient.discovery import build

    if config.auth_type == 'oauth':
        if not config.oauth_refresh_token:
            raise ValueError('Nessun token di autorizzazione Google OAuth 2.0 trovato. Connettiti con il tuo account Google.')
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request

        exp = config.oauth_token_expiry
        if exp and hasattr(exp, 'tzinfo') and exp.tzinfo is not None:
            exp = exp.replace(tzinfo=None)

        creds = Credentials(
            token=config.oauth_access_token or None,
            refresh_token=config.oauth_refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=config.oauth_client_id,
            client_secret=config.oauth_client_secret,
            expiry=exp,
            scopes=[
                'https://www.googleapis.com/auth/drive',
                'https://www.googleapis.com/auth/userinfo.email',
                'https://www.googleapis.com/auth/userinfo.profile',
                'openid'
            ]
        )
        if not creds.valid:
            if creds.refresh_token:
                try:
                    creds.refresh(Request())
                    config.oauth_access_token = creds.token
                    if creds.expiry:
                        config.oauth_token_expiry = timezone.make_aware(creds.expiry) if timezone.is_naive(creds.expiry) else creds.expiry
                    config.last_test_status = 'success'
                    config.save(update_fields=['oauth_access_token', 'oauth_token_expiry', 'last_test_status'])
                except Exception as e:
                    err_str = str(e)
                    config.last_test_status = 'error'
                    config.last_tested_at = timezone.now()
                    if 'invalid_grant' in err_str or 'expired or revoked' in err_str:
                        config.last_test_message = "Token Google scaduto o revocato. Clicca su 'Ricollega Account Google' in Impostazioni per riattivare la sessione."
                        config.save(update_fields=['last_test_status', 'last_test_message', 'last_tested_at'])
                        raise ValueError(config.last_test_message)
                    config.last_test_message = f"Impossibile aggiornare il token di accesso Google: {err_str}"
                    config.save(update_fields=['last_test_status', 'last_test_message', 'last_tested_at'])
                    raise ValueError(config.last_test_message)
        return build('drive', 'v3', credentials=creds)

    else:
        # Service Account
        if not config.is_sa_configured:
            raise ValueError('Nessun file di credenziali Service Account configurato per Google Drive.')
        from google.oauth2 import service_account
        credentials = service_account.Credentials.from_service_account_file(
            config.credentials_file.path,
            scopes=['https://www.googleapis.com/auth/drive']
        )
        return build('drive', 'v3', credentials=credentials)


class GoogleDriveConfigViewSet(viewsets.ViewSet):
    """
    Gestione della configurazione Google Drive (OAuth 2.0 e Service Account).
    """
    def list(self, request):
        config = GoogleDriveConfig.get_instance()
        serializer = GoogleDriveConfigSerializer(config)
        return Response(serializer.data)

    @action(detail=False, methods=['post'], url_path='switch-auth-type')
    def switch_auth_type(self, request):
        """Passa tra OAuth 2.0 e Service Account."""
        config = GoogleDriveConfig.get_instance()
        auth_type = request.data.get('auth_type')
        if auth_type in ['oauth', 'service_account']:
            config.auth_type = auth_type
            config.save(update_fields=['auth_type'])
        serializer = GoogleDriveConfigSerializer(config)
        return Response({'success': True, 'config': serializer.data})

    @action(detail=False, methods=['post'], url_path='oauth-save-credentials')
    def oauth_save_credentials(self, request):
        """
        Salva Client ID e Client Secret OAuth 2.0 da form o da file client_secret.json.
        """
        config = GoogleDriveConfig.get_instance()
        file_obj = request.FILES.get('file')

        client_id = (request.data.get('client_id') or '').strip()
        client_secret = (request.data.get('client_secret') or '').strip()

        if file_obj:
            try:
                import json
                raw = file_obj.read().decode('utf-8')
                data = json.loads(raw)
                # Formato standard Google Cloud Console OAuth 2.0: {"web": {...}} o {"installed": {...}}
                root = data.get('web') or data.get('installed') or data
                client_id = root.get('client_id', '') or client_id
                client_secret = root.get('client_secret', '') or client_secret
            except Exception as e:
                return Response({'success': False, 'error': f"Errore lettura file JSON credenziali: {str(e)}"}, status=status.HTTP_400_BAD_REQUEST)

        if not client_id or not client_secret:
            return Response({'success': False, 'error': 'Client ID e Client Secret sono entrambi obbligatori.'}, status=status.HTTP_400_BAD_REQUEST)

        config.auth_type = 'oauth'
        config.oauth_client_id = client_id
        config.oauth_client_secret = client_secret
        config.save()

        serializer = GoogleDriveConfigSerializer(config)
        return Response({'success': True, 'config': serializer.data})

    @action(detail=False, methods=['get', 'post'], url_path='oauth-init')
    def oauth_init(self, request):
        """
        Genera l'URL di autorizzazione Google OAuth 2.0.
        """
        config = GoogleDriveConfig.get_instance()
        client_id = (request.data.get('client_id') or config.oauth_client_id or '').strip()
        client_secret = (request.data.get('client_secret') or config.oauth_client_secret or '').strip()

        if not client_id or not client_secret:
            return Response({
                'success': False,
                'error': 'OAuth Client ID e Client Secret non configurati. Inseriscili prima di iniziare l\'autenticazione.'
            }, status=status.HTTP_400_BAD_REQUEST)

        if client_id != config.oauth_client_id or client_secret != config.oauth_client_secret:
            config.oauth_client_id = client_id
            config.oauth_client_secret = client_secret
            config.auth_type = 'oauth'
            config.save()

        # Determina redirect_uri
        redirect_uri = request.data.get('redirect_uri')
        if not redirect_uri:
            # Costruisci redirect_uri assoluto
            redirect_uri = request.build_absolute_uri('/api/google-drive/oauth-callback/')

        import urllib.parse
        scopes = [
            'https://www.googleapis.com/auth/drive',
            'https://www.googleapis.com/auth/userinfo.email',
            'https://www.googleapis.com/auth/userinfo.profile',
            'openid'
        ]
        params = {
            'client_id': config.oauth_client_id,
            'redirect_uri': redirect_uri,
            'response_type': 'code',
            'scope': ' '.join(scopes),
            'access_type': 'offline',
            'prompt': 'consent',
            'include_granted_scopes': 'true',
            'state': redirect_uri,
        }
        auth_url = 'https://accounts.google.com/o/oauth2/v2/auth?' + urllib.parse.urlencode(params)
        return Response({
            'success': True,
            'auth_url': auth_url,
            'redirect_uri': redirect_uri
        })

    @action(detail=False, methods=['get'], url_path='oauth-callback', permission_classes=[permissions.AllowAny])
    def oauth_callback(self, request):
        """
        Riceve il redirect da Google con il codice di autorizzazione OAuth 2.0.
        """
        error = request.query_params.get('error')
        if error:
            return HttpResponse(f"""
            <!DOCTYPE html>
            <html>
            <head><meta charset="utf-8"><title>Errore Google OAuth</title></head>
            <body style="font-family: sans-serif; text-align: center; padding-top: 50px;">
                <h2 style="color: #d32f2f;">Errore durante l'autenticazione con Google</h2>
                <p>Messaggio: {error}</p>
                <p>Puoi chiudere questa finestra e riprovare.</p>
            </body>
            </html>
            """, content_type="text/html; charset=utf-8")

        code = request.query_params.get('code')
        if not code:
            return HttpResponse("""
            <!DOCTYPE html>
            <html>
            <head><meta charset="utf-8"><title>Errore</title></head>
            <body style="font-family: sans-serif; text-align: center; padding-top: 50px;">
                <h2 style="color: #d32f2f;">Nessun codice di autorizzazione fornito</h2>
                <p>Puoi chiudere questa finestra.</p>
            </body>
            </html>
            """, content_type="text/html; charset=utf-8")

        config = GoogleDriveConfig.get_instance()
        if not config.oauth_client_id or not config.oauth_client_secret:
            return HttpResponse("""
            <!DOCTYPE html>
            <html>
            <head><meta charset="utf-8"><title>Credenziali mancanti</title></head>
            <body style="font-family: sans-serif; text-align: center; padding-top: 50px;">
                <h2 style="color: #d32f2f;">Client ID o Client Secret mancanti</h2>
                <p>Configura prima le credenziali OAuth in WAManager.</p>
            </body>
            </html>
            """, content_type="text/html; charset=utf-8")

        state = request.query_params.get('state')
        if state and state.startswith('http'):
            redirect_uri = state
        else:
            redirect_uri = request.build_absolute_uri(request.path)

        try:
            import requests
            import datetime

            token_resp = requests.post('https://oauth2.googleapis.com/token', data={
                'code': code,
                'client_id': config.oauth_client_id,
                'client_secret': config.oauth_client_secret,
                'redirect_uri': redirect_uri,
                'grant_type': 'authorization_code'
            })

            if token_resp.status_code != 200:
                return HttpResponse(f"""
                <!DOCTYPE html>
                <html>
                <head><meta charset="utf-8"><title>Errore Scambio Token</title></head>
                <body style="font-family: sans-serif; text-align: center; padding-top: 50px;">
                    <h2 style="color: #d32f2f;">Impossibile completare lo scambio del token</h2>
                    <pre style="background: #f5f5f5; padding: 15px; display: inline-block; text-align: left; border-radius: 8px;">{token_resp.text}</pre>
                </body>
                </html>
                """, content_type="text/html; charset=utf-8")

            tokens = token_resp.json()
            access_token = tokens.get('access_token')
            refresh_token = tokens.get('refresh_token')
            expires_in = tokens.get('expires_in', 3600)

            user_email = ''
            user_name = ''
            user_resp = requests.get('https://www.googleapis.com/oauth2/v3/userinfo', headers={
                'Authorization': f'Bearer {access_token}'
            })
            if user_resp.status_code == 200:
                u_info = user_resp.json()
                user_email = u_info.get('email', '')
                user_name = u_info.get('name', '')

            config.auth_type = 'oauth'
            config.oauth_access_token = access_token
            if refresh_token:
                config.oauth_refresh_token = refresh_token
            config.oauth_token_expiry = timezone.now() + datetime.timedelta(seconds=expires_in)
            config.oauth_user_email = user_email
            config.oauth_user_name = user_name
            config.last_test_status = 'success'
            config.last_test_message = f"Connesso via OAuth 2.0 come {user_email or user_name}"
            config.last_tested_at = timezone.now()
            config.save()

            return HttpResponse(f"""
            <!DOCTYPE html>
            <html>
            <head>
                <meta charset="utf-8">
                <title>Google Drive Connesso!</title>
                <style>
                    body {{
                        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
                        background-color: #f0f4f9;
                        display: flex;
                        justify-content: center;
                        align-items: center;
                        height: 100vh;
                        margin: 0;
                    }}
                    .card {{
                        background: white;
                        padding: 40px 32px;
                        border-radius: 20px;
                        box-shadow: 0 10px 30px rgba(0,0,0,0.08);
                        text-align: center;
                        max-width: 440px;
                        width: 90%;
                    }}
                    .icon {{ font-size: 56px; margin-bottom: 12px; }}
                    h2 {{ color: #1a73e8; margin-bottom: 8px; font-size: 22px; }}
                    p {{ color: #5f6368; font-size: 14px; line-height: 1.5; }}
                    .email-badge {{
                        background: #e8f0fe;
                        color: #1967d2;
                        font-weight: 600;
                        padding: 8px 16px;
                        border-radius: 20px;
                        display: inline-block;
                        margin: 14px 0;
                        font-size: 15px;
                    }}
                    .close-notice {{ font-size: 12px; color: #9aa0a6; margin-top: 16px; }}
                </style>
            </head>
            <body>
                <div class="card">
                    <div class="icon">✅</div>
                    <h2>Account Google Connesso!</h2>
                    <p>L'integrazione Google Drive è attiva per:</p>
                    <div class="email-badge">{user_email or user_name}</div>
                    <p>Tutti i caricamenti di ricevute e tessere utilizzeranno ora la tua quota personale di 15 GB.</p>
                    <p class="close-notice">Questa finestra si chiuderà automaticamente...</p>
                </div>
                <script>
                    if (window.opener) {{
                        try {{
                            window.opener.postMessage({{
                                type: 'GOOGLE_DRIVE_OAUTH_SUCCESS',
                                email: '{user_email}',
                                name: '{user_name}'
                            }}, '*');
                        }} catch (e) {{}}
                        setTimeout(function() {{
                            window.close();
                        }}, 2000);
                    }}
                </script>
            </body>
            </html>
            """, content_type="text/html; charset=utf-8")

        except Exception as e:
            return HttpResponse(f"""
            <!DOCTYPE html>
            <html>
            <head><meta charset="utf-8"><title>Errore</title></head>
            <body style="font-family: sans-serif; text-align: center; padding-top: 50px;">
                <h2 style="color: #d32f2f;">Errore imprevisto durante l'autenticazione</h2>
                <p>{str(e)}</p>
            </body>
            </html>
            """, content_type="text/html; charset=utf-8")

    @action(detail=False, methods=['post'], url_path='oauth-disconnect')
    def oauth_disconnect(self, request):
        """
        Disconnette l'account Google OAuth 2.0 revocando/azzerando i token salvati.
        """
        config = GoogleDriveConfig.get_instance()
        config.oauth_access_token = ''
        config.oauth_refresh_token = ''
        config.oauth_token_expiry = None
        config.oauth_user_email = ''
        config.oauth_user_name = ''
        config.last_test_status = ''
        config.last_test_message = ''
        config.last_tested_at = None
        config.save()

        serializer = GoogleDriveConfigSerializer(config)
        return Response({'success': True, 'config': serializer.data})

    @action(detail=False, methods=['post'], url_path='upload')
    def upload_file(self, request):
        """
        Carica un file di credenziali JSON. Rileva automaticamente se si tratta di
        chiave privata Service Account o file client_secret OAuth 2.0.
        """
        file_obj = request.FILES.get('file')
        if not file_obj:
            return Response({'success': False, 'error': 'Nessun file fornito.'}, status=status.HTTP_400_BAD_REQUEST)

        config = GoogleDriveConfig.get_instance()
        content_bytes = file_obj.read()
        file_obj.seek(0)

        import json
        is_service_account = False
        is_oauth_client = False
        client_id = ''
        client_secret = ''
        client_email = ''
        project_id = ''
        private_key_id = ''

        try:
            data = json.loads(content_bytes.decode('utf-8'))
            if isinstance(data, dict):
                if data.get('type') == 'service_account':
                    is_service_account = True
                    client_email = data.get('client_email', '')
                    project_id = data.get('project_id', '')
                    private_key_id = data.get('private_key_id', '')
                elif 'web' in data or 'installed' in data:
                    is_oauth_client = True
                    root = data.get('web') or data.get('installed')
                    client_id = root.get('client_id', '')
                    client_secret = root.get('client_secret', '')
                elif 'client_id' in data and 'client_secret' in data:
                    is_oauth_client = True
                    client_id = data.get('client_id', '')
                    client_secret = data.get('client_secret', '')
        except Exception as e:
            return Response({'success': False, 'error': f"File JSON non valido: {str(e)}"}, status=status.HTTP_400_BAD_REQUEST)

        if is_oauth_client:
            config.auth_type = 'oauth'
            config.oauth_client_id = client_id
            config.oauth_client_secret = client_secret
            config.save()
            serializer = GoogleDriveConfigSerializer(config)
            return Response({
                'success': True,
                'detected_type': 'oauth',
                'message': 'File credenziali OAuth 2.0 caricato con successo! Clicca su "Connetti con Google" per autorizzare il tuo account.',
                'config': serializer.data
            })

        # Altrimenti gestisce come Service Account
        if config.credentials_file:
            try:
                config.credentials_file.delete(save=False)
            except Exception:
                pass

        config.credentials_file = file_obj
        config.client_email = client_email
        config.project_id = project_id
        config.private_key_id = private_key_id
        config.auth_type = 'service_account'
        config.last_test_status = ''
        config.last_test_message = ''
        config.last_tested_at = None
        config.save()

        serializer = GoogleDriveConfigSerializer(config)
        return Response({
            'success': True,
            'detected_type': 'service_account',
            'config': serializer.data
        })

    @action(detail=False, methods=['post'], url_path='test')
    def test_connection(self, request):
        config = GoogleDriveConfig.get_instance()
        if not config.is_configured:
            return Response({
                'success': False,
                'error': 'Google Drive non è configurato. Completa l\'accesso prima di testare.'
            }, status=status.HTTP_400_BAD_REQUEST)

        try:
            drive_service = get_google_drive_service(config)

            about = drive_service.about().get(fields='user, storageQuota').execute()
            user_info = about.get('user', {})
            user_display = user_info.get('displayName') or user_info.get('emailAddress') or config.oauth_user_email or config.client_email or 'Google Drive'

            quota_info = about.get('storageQuota', {})
            limit = quota_info.get('limit')
            usage = quota_info.get('usage')
            quota_str = ""
            if limit and usage:
                limit_gb = int(limit) / (1024**3)
                usage_gb = int(usage) / (1024**3)
                quota_str = f" • Quota: {usage_gb:.2f} GB usati di {limit_gb:.1f} GB ({int((int(usage)/int(limit))*100)}%)"

            config.last_test_status = 'success'
            config.last_test_message = f"Connessione riuscita! Account: {user_display}{quota_str}"
            config.last_tested_at = timezone.now()
            config.save()

            serializer = GoogleDriveConfigSerializer(config)
            return Response({'success': True, 'config': serializer.data, 'message': config.last_test_message})
        except Exception as e:
            err_str = str(e)
            config.last_test_status = 'error'
            if 'invalid_grant' in err_str or 'expired or revoked' in err_str:
                config.last_test_message = "Token Google scaduto o revocato. Clicca sul pulsante 'Ricollega Account Google' per riattivare la sessione."
            else:
                config.last_test_message = f"Errore connessione Google Drive: {err_str}"
            config.last_tested_at = timezone.now()
            config.save()

            serializer = GoogleDriveConfigSerializer(config)
            return Response({'success': False, 'config': serializer.data, 'error': config.last_test_message})

    @action(detail=False, methods=['post', 'delete'], url_path='remove')
    def remove_file(self, request):
        config = GoogleDriveConfig.get_instance()
        if config.credentials_file:
            try:
                config.credentials_file.delete(save=False)
            except Exception:
                pass
            config.credentials_file = None
            config.client_email = ''
            config.project_id = ''
            config.private_key_id = ''
            config.last_test_status = ''
            config.last_test_message = ''
            config.last_tested_at = None
            config.save()

        serializer = GoogleDriveConfigSerializer(config)
        return Response({'success': True, 'config': serializer.data})

    @action(detail=False, methods=['get'], url_path='folders')
    def list_folders(self, request):
        """
        Sfoglia l'alberatura delle cartelle di Google Drive.
        Supporta sia OAuth 2.0 (Drive personale e Condivisi con me) sia Service Account.
        """
        config = GoogleDriveConfig.get_instance()
        if not config.is_configured:
            return Response({
                'success': False,
                'error': 'Google Drive non configurato. Completa prima l\'accesso in Impostazioni.'
            }, status=status.HTTP_400_BAD_REQUEST)

        parent_id = (request.query_params.get('parent_id') or '').strip()

        try:
            drive_service = get_google_drive_service(config)

            if not parent_id or parent_id == 'root':
                items_dict = {}

                # 1. Cartelle radice di "Il mio Drive"
                try:
                    q_root = "mimeType = 'application/vnd.google-apps.folder' and trashed = false and 'root' in parents"
                    res_root = drive_service.files().list(
                        q=q_root,
                        pageSize=100,
                        fields='files(id, name, mimeType, parents, owners, modifiedTime)',
                        supportsAllDrives=True,
                        includeItemsFromAllDrives=True
                    ).execute()
                    for f in res_root.get('files', []):
                        items_dict[f['id']] = {
                            'id': f['id'],
                            'name': f.get('name', 'Senza nome'),
                            'is_shared': False,
                            'parents': f.get('parents', []),
                        }
                except Exception as e:
                    err_str = str(e)
                    if 'invalid_grant' in err_str or 'expired or revoked' in err_str or '401' in err_str:
                        raise
                    print(f"Avviso cartelle root: {e}")

                # 2. Cartelle condivise (sharedWithMe)
                try:
                    q_shared = "mimeType = 'application/vnd.google-apps.folder' and trashed = false and sharedWithMe = true"
                    res_shared = drive_service.files().list(
                        q=q_shared,
                        pageSize=100,
                        fields='files(id, name, mimeType, parents, owners, modifiedTime)',
                        supportsAllDrives=True,
                        includeItemsFromAllDrives=True
                    ).execute()
                    for f in res_shared.get('files', []):
                        items_dict[f['id']] = {
                            'id': f['id'],
                            'name': f.get('name', 'Senza nome') + (' (Condivisa)' if f['id'] not in items_dict else ''),
                            'is_shared': True,
                            'parents': f.get('parents', []),
                        }
                except Exception as e:
                    err_str = str(e)
                    if 'invalid_grant' in err_str or 'expired or revoked' in err_str or '401' in err_str:
                        raise
                    print(f"Avviso cartelle sharedWithMe: {e}")

                # 3. Shared Drives (Team Drives)
                try:
                    res_drives = drive_service.drives().list(pageSize=50).execute()
                    for d in res_drives.get('drives', []):
                        items_dict[d['id']] = {
                            'id': d['id'],
                            'name': d.get('name', 'Shared Drive') + ' (Unità Condivisa)',
                            'is_drive': True,
                            'parents': [],
                        }
                except Exception:
                    pass

                folders = sorted(items_dict.values(), key=lambda x: x['name'].lower())
                return Response({
                    'success': True,
                    'parent_id': 'root',
                    'current_folder': {
                        'id': 'root',
                        'name': 'Il mio Drive / Condivisi',
                        'parents': [],
                    },
                    'breadcrumbs': [
                        {'id': 'root', 'name': 'Drive (Radice)'}
                    ],
                    'folders': folders
                })
            else:
                # Sottocartella specifica
                current_info = {'id': parent_id, 'name': parent_id, 'parents': []}
                try:
                    current_info = drive_service.files().get(
                        fileId=parent_id,
                        fields='id, name, parents',
                        supportsAllDrives=True
                    ).execute()
                except Exception:
                    pass

                q_sub = f"mimeType = 'application/vnd.google-apps.folder' and trashed = false and '{parent_id}' in parents"
                res_sub = drive_service.files().list(
                    q=q_sub,
                    pageSize=100,
                    fields='files(id, name, mimeType, parents, modifiedTime)',
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True
                ).execute()

                subfolders = []
                for f in res_sub.get('files', []):
                    subfolders.append({
                        'id': f['id'],
                        'name': f.get('name', 'Senza nome'),
                        'parents': f.get('parents', []),
                    })
                subfolders.sort(key=lambda x: x['name'].lower())

                return Response({
                    'success': True,
                    'parent_id': parent_id,
                    'current_folder': current_info,
                    'folders': subfolders
                })

        except Exception as e:
            err_str = str(e)
            if 'invalid_grant' in err_str or 'expired or revoked' in err_str or 'scadut' in err_str:
                err_msg = "Token Google scaduto o revocato. Clicca su 'Ricollega Account Google' in Impostazioni per riattivare la sessione."
            else:
                err_msg = f"Errore durante l'accesso alle cartelle di Google Drive: {err_str}"
            return Response({
                'success': False,
                'error': err_msg
            }, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['post'], url_path='create-folder')
    def create_folder(self, request):
        """
        Crea una nuova cartella su Google Drive all'interno della cartella specificata.
        """
        config = GoogleDriveConfig.get_instance()
        if not config.is_configured:
            return Response({
                'success': False,
                'error': 'Google Drive non configurato.'
            }, status=status.HTTP_400_BAD_REQUEST)

        name = (request.data.get('name') or '').strip()
        parent_id = (request.data.get('parent_id') or '').strip()

        if not name:
            return Response({'success': False, 'error': 'Nome della cartella obbligatorio.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            drive_service = get_google_drive_service(config)
            body = {
                'name': name,
                'mimeType': 'application/vnd.google-apps.folder'
            }
            if parent_id and parent_id != 'root':
                body['parents'] = [parent_id]

            new_folder = drive_service.files().create(
                body=body,
                fields='id, name, parents',
                supportsAllDrives=True
            ).execute()

            return Response({
                'success': True,
                'folder': {
                    'id': new_folder.get('id'),
                    'name': new_folder.get('name'),
                    'parents': new_folder.get('parents', [])
                }
            })
        except Exception as e:
            return Response({
                'success': False,
                'error': f"Errore creazione cartella: {str(e)}"
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['patch', 'post'], url_path='update-settings')
    def update_settings(self, request):
        config = GoogleDriveConfig.get_instance()
        folder_fields = [
            'folder_id',
            'folder_ricevute_id',
            'folder_ricevute_nome',
            'folder_tessere_id',
            'folder_tessere_nome',
            'folder_verbali_id',
            'folder_verbali_nome',
            'folder_verbali_direttivo_id',
            'folder_verbali_direttivo_nome',
            'folder_libro_soci_id',
            'folder_libro_soci_nome',
            'folder_certificati_id',
            'folder_certificati_nome'
        ]
        for f in folder_fields:
            if f in request.data:
                setattr(config, f, str(request.data.get(f) or '').strip())

        if 'is_active' in request.data:
            config.is_active = bool(request.data.get('is_active'))

        config.save()
        serializer = GoogleDriveConfigSerializer(config)
        return Response({'success': True, 'config': serializer.data})


# ─── 2.14b Google Contacts Configuration (OAuth 2.0) ─────────────

class GoogleContactsConfigViewSet(viewsets.ViewSet):
    """
    Gestione della configurazione Google Contacts (OAuth 2.0).
    Consente di inserire Client ID e Client Secret e collegare l'account Google.
    """
    def list(self, request):
        config = GoogleContactsConfig.get_instance()
        serializer = GoogleContactsConfigSerializer(config)
        return Response(serializer.data)

    @action(detail=False, methods=['post'], url_path='save-credentials')
    def save_credentials(self, request):
        """
        Salva Client ID e Client Secret OAuth 2.0 (da form o da file JSON caricato).
        """
        config = GoogleContactsConfig.get_instance()
        file_obj = request.FILES.get('file')

        client_id = (request.data.get('client_id') or '').strip()
        client_secret = (request.data.get('client_secret') or '').strip()

        if file_obj:
            try:
                import json
                raw = file_obj.read().decode('utf-8')
                data = json.loads(raw)
                root = data.get('web') or data.get('installed') or data
                client_id = root.get('client_id', '') or client_id
                client_secret = root.get('client_secret', '') or client_secret
            except Exception as e:
                return Response({'success': False, 'error': f"Errore lettura file JSON credenziali: {str(e)}"}, status=status.HTTP_400_BAD_REQUEST)

        if not client_id or not client_secret:
            return Response({'success': False, 'error': 'Client ID e Client Secret sono entrambi obbligatori.'}, status=status.HTTP_400_BAD_REQUEST)

        config.client_id = client_id
        config.client_secret = client_secret
        config.save()

        serializer = GoogleContactsConfigSerializer(config)
        return Response({'success': True, 'config': serializer.data})

    @action(detail=False, methods=['get', 'post'], url_path='oauth-init')
    def oauth_init(self, request):
        """
        Genera l'URL di autorizzazione Google OAuth 2.0 per Google Contacts (People API).
        """
        config = GoogleContactsConfig.get_instance()
        client_id = (request.data.get('client_id') or config.client_id or '').strip()
        client_secret = (request.data.get('client_secret') or config.client_secret or '').strip()

        if not client_id or not client_secret:
            return Response({
                'success': False,
                'error': 'OAuth Client ID e Client Secret non configurati. Inseriscili prima di iniziare l\'autenticazione.'
            }, status=status.HTTP_400_BAD_REQUEST)

        if client_id != config.client_id or client_secret != config.client_secret:
            config.client_id = client_id
            config.client_secret = client_secret
            config.save()

        redirect_uri = request.data.get('redirect_uri')
        if not redirect_uri:
            redirect_uri = request.build_absolute_uri('/api/google-contacts/oauth-callback/')

        import urllib.parse
        scopes = [
            'https://www.googleapis.com/auth/contacts',
            'https://www.googleapis.com/auth/userinfo.email',
            'https://www.googleapis.com/auth/userinfo.profile',
            'openid'
        ]
        params = {
            'client_id': config.client_id,
            'redirect_uri': redirect_uri,
            'response_type': 'code',
            'scope': ' '.join(scopes),
            'access_type': 'offline',
            'prompt': 'consent',
            'include_granted_scopes': 'true',
            'state': redirect_uri,
        }
        auth_url = 'https://accounts.google.com/o/oauth2/v2/auth?' + urllib.parse.urlencode(params)
        return Response({
            'success': True,
            'auth_url': auth_url,
            'redirect_uri': redirect_uri
        })

    @action(detail=False, methods=['get'], url_path='oauth-callback', permission_classes=[permissions.AllowAny])
    def oauth_callback(self, request):
        """
        Riceve il redirect da Google con il codice di autorizzazione OAuth 2.0.
        """
        error = request.query_params.get('error')
        if error:
            return HttpResponse(f"""
            <!DOCTYPE html>
            <html>
            <head><meta charset="utf-8"><title>Errore Google Contacts OAuth</title></head>
            <body style="font-family: sans-serif; text-align: center; padding-top: 50px;">
                <h2 style="color: #d32f2f;">Errore durante l'autenticazione con Google Contacts</h2>
                <p>Messaggio: {error}</p>
                <p>Puoi chiudere questa finestra e riprovare.</p>
            </body>
            </html>
            """, content_type="text/html; charset=utf-8")

        code = request.query_params.get('code')
        if not code:
            return HttpResponse("""
            <!DOCTYPE html>
            <html>
            <head><meta charset="utf-8"><title>Errore</title></head>
            <body style="font-family: sans-serif; text-align: center; padding-top: 50px;">
                <h2 style="color: #d32f2f;">Nessun codice di autorizzazione ricevuto</h2>
            </body>
            </html>
            """, content_type="text/html; charset=utf-8")

        config = GoogleContactsConfig.get_instance()
        redirect_uri = request.query_params.get('state') or request.build_absolute_uri('/api/google-contacts/oauth-callback/')

        import requests
        try:
            token_url = 'https://oauth2.googleapis.com/token'
            payload = {
                'code': code,
                'client_id': config.client_id,
                'client_secret': config.client_secret,
                'redirect_uri': redirect_uri,
                'grant_type': 'authorization_code',
            }
            resp = requests.post(token_url, data=payload, timeout=15)
            if resp.status_code != 200:
                err_data = resp.json() if resp.headers.get('content-type', '').startswith('application/json') else {}
                err_msg = err_data.get('error_description') or err_data.get('error') or resp.text
                return HttpResponse(f"""
                <!DOCTYPE html>
                <html>
                <head><meta charset="utf-8"><title>Errore Scambio Token</title></head>
                <body style="font-family: sans-serif; text-align: center; padding-top: 50px;">
                    <h2 style="color: #d32f2f;">Errore scambio token con Google</h2>
                    <p style="color: #555;">{err_msg}</p>
                    <p><a href="javascript:window.close()">Chiudi finestra</a></p>
                </body>
                </html>
                """, content_type="text/html; charset=utf-8")

            token_data = resp.json()
            access_token = token_data.get('access_token')
            refresh_token = token_data.get('refresh_token')
            expires_in = token_data.get('expires_in', 3600)

            user_email = ''
            user_name = ''
            try:
                user_info_resp = requests.get(
                    'https://www.googleapis.com/oauth2/v2/userinfo',
                    headers={'Authorization': f'Bearer {access_token}'},
                    timeout=10
                )
                if user_info_resp.status_code == 200:
                    u_data = user_info_resp.json()
                    user_email = u_data.get('email', '')
                    user_name = u_data.get('name', '')
            except Exception:
                pass

            config.access_token = access_token
            if refresh_token:
                config.refresh_token = refresh_token
            config.token_expiry = timezone.now() + datetime.timedelta(seconds=expires_in)
            config.user_email = user_email
            config.user_name = user_name
            config.last_test_status = 'success'
            config.last_test_message = 'Autenticazione OAuth 2.0 completata con successo.'
            config.save()

            return HttpResponse(f"""
            <!DOCTYPE html>
            <html>
            <head>
                <meta charset="utf-8">
                <title>Google Contacts Collegato</title>
                <style>
                    body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; text-align: center; padding: 40px; background: #f8fafc; color: #1e293b; }}
                    .card {{ max-width: 480px; margin: 0 auto; background: white; border-radius: 16px; padding: 32px; box-shadow: 0 10px 25px rgba(0,0,0,0.08); }}
                    .icon {{ width: 64px; height: 64px; background: #ecfdf5; color: #059669; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-size: 32px; margin: 0 auto 16px; }}
                    h2 {{ margin: 0 0 8px; color: #065f46; }}
                    p {{ color: #475569; font-size: 14px; margin-bottom: 24px; }}
                    .email {{ font-weight: bold; color: #1e293b; background: #f1f5f9; padding: 8px 16px; border-radius: 8px; display: inline-block; margin-bottom: 24px; }}
                    button {{ background: #059669; color: white; border: none; padding: 12px 24px; border-radius: 8px; font-weight: 600; cursor: pointer; font-size: 14px; }}
                    button:hover {{ background: #047857; }}
                </style>
            </head>
            <body>
                <div class="card">
                    <div class="icon">✓</div>
                    <h2>Google Contacts Collegato!</h2>
                    <p>L'account Google è stato collegato con successo al gestionale.</p>
                    <div class="email">{user_email or 'Account Google'}</div>
                    <div>
                        <button onclick="window.close()">Chiudi questa finestra</button>
                    </div>
                </div>
                <script>
                    setTimeout(function() {{
                        try {{ window.close(); }} catch(e) {{}}
                    }}, 2500);
                </script>
            </body>
            </html>
            """, content_type="text/html; charset=utf-8")

        except Exception as e:
            return HttpResponse(f"""
            <!DOCTYPE html>
            <html>
            <head><meta charset="utf-8"><title>Errore</title></head>
            <body style="font-family: sans-serif; text-align: center; padding-top: 50px;">
                <h2 style="color: #d32f2f;">Errore imprevisto durante l'autenticazione</h2>
                <p>{str(e)}</p>
            </body>
            </html>
            """, content_type="text/html; charset=utf-8")

    @action(detail=False, methods=['post'], url_path='oauth-disconnect')
    def oauth_disconnect(self, request):
        """
        Disconnette l'account Google Contacts revocando/azzerando i token salvati.
        """
        config = GoogleContactsConfig.get_instance()
        config.access_token = ''
        config.refresh_token = ''
        config.token_expiry = None
        config.user_email = ''
        config.user_name = ''
        config.last_test_status = ''
        config.last_test_message = ''
        config.last_sync_at = None
        config.save()

        serializer = GoogleContactsConfigSerializer(config)
        return Response({'success': True, 'config': serializer.data})

    @action(detail=False, methods=['post'], url_path='test-connection')
    def test_connection(self, request):
        """
        Verifica la validità del token e l'accesso alla People API di Google.
        """
        config = GoogleContactsConfig.get_instance()
        if not config.refresh_token:
            return Response({
                'success': False,
                'status': 'not_configured',
                'message': 'Nessun account Google Contacts collegato via OAuth 2.0.'
            }, status=status.HTTP_400_BAD_REQUEST)

        # Refresh token se necessario
        import requests
        access_token = config.access_token
        need_refresh = not access_token or not config.token_expiry or config.token_expiry <= timezone.now()

        if need_refresh and config.refresh_token:
            try:
                resp = requests.post(
                    'https://oauth2.googleapis.com/token',
                    data={
                        'client_id': config.client_id,
                        'client_secret': config.client_secret,
                        'refresh_token': config.refresh_token,
                        'grant_type': 'refresh_token'
                    },
                    timeout=15
                )
                if resp.status_code == 200:
                    t_data = resp.json()
                    access_token = t_data.get('access_token')
                    expires_in = t_data.get('expires_in', 3600)
                    config.access_token = access_token
                    config.token_expiry = timezone.now() + datetime.timedelta(seconds=expires_in)
                    config.save()
                else:
                    err_msg = resp.text
                    config.last_test_status = 'error'
                    if 'invalid_grant' in err_msg or 'expired or revoked' in err_msg:
                        config.last_test_message = "Token Google scaduto o revocato (in modalità 'Test' i token Google scadono dopo 7 giorni). Clicca su 'Ricollega' per riattivare la connessione."
                    else:
                        config.last_test_message = f"Errore rinnovo token: {err_msg}"
                    config.save()
                    return Response({'success': False, 'status': 'error', 'message': config.last_test_message})
            except Exception as e:
                config.last_test_status = 'error'
                config.last_test_message = f"Errore connessione: {str(e)}"
                config.save()
                return Response({'success': False, 'status': 'error', 'message': config.last_test_message})

        # Test chiamata People API
        try:
            test_resp = requests.get(
                'https://people.googleapis.com/v1/people/me?personFields=names,emailAddresses',
                headers={'Authorization': f'Bearer {access_token}'},
                timeout=15
            )
            if test_resp.status_code == 200:
                p_data = test_resp.json()
                names = p_data.get('names', [])
                display_name = names[0].get('displayName') if names else config.user_name
                config.last_test_status = 'success'
                config.last_test_message = f"Connessione a Google Contacts attiva e funzionante ({display_name or config.user_email})."
                config.save()
                return Response({
                    'success': True,
                    'status': 'success',
                    'message': config.last_test_message,
                    'config': GoogleContactsConfigSerializer(config).data
                })
            else:
                err_msg = test_resp.json().get('error', {}).get('message') or test_resp.text
                config.last_test_status = 'error'
                config.last_test_message = f"Errore People API ({test_resp.status_code}): {err_msg}"
                config.save()
                return Response({'success': False, 'status': 'error', 'message': config.last_test_message})
        except Exception as e:
            config.last_test_status = 'error'
            config.last_test_message = f"Eccezione chiamata People API: {str(e)}"
            config.save()
            return Response({'success': False, 'status': 'error', 'message': config.last_test_message})

    @action(detail=False, methods=['post'], url_path='save-settings')
    def save_settings(self, request):
        """
        Salva impostazioni aggiuntive (es. nome gruppo etichetta contatti, stato attivo).
        """
        config = GoogleContactsConfig.get_instance()
        if 'sync_group_name' in request.data:
            config.sync_group_name = str(request.data.get('sync_group_name') or '').strip()
        if 'is_active' in request.data:
            config.is_active = bool(request.data.get('is_active'))
        config.save()
        serializer = GoogleContactsConfigSerializer(config)
        return Response({'success': True, 'config': serializer.data})

    @action(detail=False, methods=['post'], url_path='sync-all-contacts')
    def sync_all_contacts(self, request):
        """
        Sincronizza in massa tutti gli allievi e prospect con Google Contacts.
        """
        from .google_contacts_service import sync_all_allievi_to_google_contacts
        result = sync_all_allievi_to_google_contacts()
        return Response(result)

    @action(detail=False, methods=['get'], url_path='comparison')
    def comparison(self, request):
        """
        Restituisce la tabella di confronto dettagliata tra Gestionale e Google Contacts:
        Allievi, Prospect e Contatti Google marcati allievo/allieva, con differenze e stato.
        """
        from .google_contacts_service import get_contacts_comparison_report
        report = get_contacts_comparison_report()
        return Response(report)

    @action(detail=False, methods=['post'], url_path='run-full-sync')
    def run_full_sync_action(self, request):
        """
        Avvia la sincronizzazione completa e bidirezionale tra il sistema e Google Contacts.
        """
        from .google_contacts_service import run_full_sync
        res = run_full_sync()
        return Response(res)

    @action(detail=False, methods=['post'], url_path='push-to-google')
    def push_to_google(self, request):
        """
        Invia/crea o aggiorna l'allievo locale su Google Contacts.
        """
        allievo_id = request.data.get('allievo_id')
        if not allievo_id:
            return Response({'success': False, 'error': 'allievo_id obbligatorio.'}, status=status.HTTP_400_BAD_REQUEST)
        allievo = Allievo.objects.filter(id=allievo_id).first()
        if not allievo:
            return Response({'success': False, 'error': 'Allievo non trovato.'}, status=status.HTTP_404_NOT_FOUND)
        from .google_contacts_service import sync_allievo_to_google_contacts
        res = sync_allievo_to_google_contacts(allievo)
        return Response(res)

    @action(detail=False, methods=['post'], url_path='pull-from-google')
    def pull_from_google(self, request):
        """
        Aggiorna l'allievo locale con i dati provenienti da Google Contacts.
        """
        allievo_id = request.data.get('allievo_id')
        google_id = request.data.get('google_id')
        if not allievo_id:
            return Response({'success': False, 'error': 'allievo_id obbligatorio.'}, status=status.HTTP_400_BAD_REQUEST)
        from .google_contacts_service import pull_google_to_system
        res = pull_google_to_system(allievo_id, google_id)
        return Response(res)

    @action(detail=False, methods=['post'], url_path='import-from-google')
    def import_from_google(self, request):
        """
        Importa un contatto da Google Contacts nel gestionale creando un Allievo o Prospect.
        """
        google_id = request.data.get('google_id')
        as_prospect = request.data.get('as_prospect')
        corso_id = request.data.get('corso_id')
        if not google_id:
            return Response({'success': False, 'error': 'google_id obbligatorio.'}, status=status.HTTP_400_BAD_REQUEST)
        from .google_contacts_service import import_google_contact_to_system
        res = import_google_contact_to_system(google_id, as_prospect=as_prospect, corso_id=corso_id)
        return Response(res)

    @action(detail=False, methods=['post'], url_path='delete-google-contact')
    def delete_google_contact_action(self, request):
        """
        Elimina il contatto specificato da Google Contacts (previa conferma utente).
        """
        google_id = request.data.get('google_id')
        allievo_id = request.data.get('allievo_id')
        if not google_id:
            return Response({'success': False, 'error': 'google_id obbligatorio.'}, status=status.HTTP_400_BAD_REQUEST)
        from .google_contacts_service import delete_google_contact
        res = delete_google_contact(google_id)
        if allievo_id:
            allievo = Allievo.objects.filter(id=allievo_id).first()
            if allievo:
                allievo.google_contact_id = ''
                allievo.save(update_fields=['google_contact_id'])
        return Response(res)

    @action(detail=False, methods=['get'], url_path='sync-logs')
    def sync_logs(self, request):
        """
        Restituisce la cronologia dei log di sincronizzazione Google Contacts.
        """
        from .models import GoogleContactsSyncLog
        from .serializers import GoogleContactsSyncLogSerializer
        logs = GoogleContactsSyncLog.objects.all()[:50]
        serializer = GoogleContactsSyncLogSerializer(logs, many=True)
        return Response(serializer.data)


# ─── 2.15 Bilancio: Prima Nota Cassa ────────────────────────────

class MovimentoPrimaNotaViewSet(viewsets.ModelViewSet):
    queryset = MovimentoPrimaNota.objects.all().order_by('-numero_progressivo', '-data', '-created_at')
    serializer_class = MovimentoPrimaNotaSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['tipo', 'categoria']
    search_fields = ['numero_progressivo', 'descrizione', 'categoria', 'note']
    ordering_fields = ['numero_progressivo', 'data', 'importo', 'categoria', 'created_at']

    def get_queryset(self):
        qs = super().get_queryset()

        anno = self.request.query_params.get('anno')
        if anno:
            try:
                qs = qs.filter(data__year=int(anno))
            except ValueError:
                pass

        mese = self.request.query_params.get('mese')
        if mese:
            try:
                qs = qs.filter(data__month=int(mese))
            except ValueError:
                pass

        data_da = self.request.query_params.get('data_da')
        if data_da:
            qs = qs.filter(data__gte=data_da)

        data_a = self.request.query_params.get('data_a')
        if data_a:
            qs = qs.filter(data__lte=data_a)

        return qs

    @action(detail=False, methods=['get'], url_path='riepilogo')
    def riepilogo(self, request):
        """Restituisce il riepilogo con totale entrate, totale uscite, saldo, categorie e anni."""
        qs = self.get_queryset()
        from django.db.models import Sum

        totale_entrate = qs.filter(tipo='entrata').aggregate(tot=Sum('importo'))['tot'] or 0.0
        totale_uscite = qs.filter(tipo='uscita').aggregate(tot=Sum('importo'))['tot'] or 0.0
        saldo = float(totale_entrate) - float(totale_uscite)

        CategoriaBilancio.ensure_defaults()

        categorie_entrate = list(CategoriaBilancio.objects.filter(tipo='entrata').order_by('ordine', 'nome').values_list('nome', flat=True))
        categorie_uscite = list(CategoriaBilancio.objects.filter(tipo='uscita').order_by('ordine', 'nome').values_list('nome', flat=True))

        categorie_db = list(MovimentoPrimaNota.objects.values_list('categoria', flat=True).distinct())
        categorie_combinate = sorted(list(set([c for c in (categorie_entrate + categorie_uscite + categorie_db) if c and c.strip()])))

        anni = list(MovimentoPrimaNota.objects.dates('data', 'year').values_list('data__year', flat=True))
        anni = sorted(list(set([y for y in anni if y >= 2026])), reverse=True)
        cur_year = max(2026, timezone.now().year)
        if cur_year not in anni:
            anni.insert(0, cur_year)

        return Response({
            'conteggio': qs.count(),
            'totale_entrate': float(totale_entrate),
            'totale_uscite': float(totale_uscite),
            'saldo': saldo,
            'categorie': categorie_combinate,
            'categorie_entrate': categorie_entrate,
            'categorie_uscite': categorie_uscite,
            'anni': anni,
        })

    @action(detail=False, methods=['get'], url_path='bilancio-mensile')
    def bilancio_mensile(self, request):
        """
        Restituisce il prospetto mensile (1-12) delle entrate, uscite, saldo e stato (avanzo, perdita, pareggio) per un anno.
        """
        from django.db.models import Sum

        anno_param = request.query_params.get('anno')
        try:
            anno = int(anno_param) if anno_param else max(2026, timezone.now().year)
        except ValueError:
            anno = max(2026, timezone.now().year)
        if anno < 2026:
            anno = 2026

        qs_anno = MovimentoPrimaNota.objects.filter(data__year=anno)

        nomi_mesi = [
            'Gennaio', 'Febbraio', 'Marzo', 'Aprile', 'Maggio', 'Giugno',
            'Luglio', 'Agosto', 'Settembre', 'Ottobre', 'Novembre', 'Dicembre'
        ]

        prospetto_mesi = []
        tot_entrate_anno = 0.0
        tot_uscite_anno = 0.0

        for mese_idx in range(1, 13):
            qs_mese = qs_anno.filter(data__month=mese_idx)
            entrate = float(qs_mese.filter(tipo='entrata').aggregate(tot=Sum('importo'))['tot'] or 0.0)
            uscite = float(qs_mese.filter(tipo='uscita').aggregate(tot=Sum('importo'))['tot'] or 0.0)
            saldo = entrate - uscite

            if saldo > 0.001:
                stato = 'avanzo'
                stato_display = 'Avanzo'
            elif saldo < -0.001:
                stato = 'perdita'
                stato_display = 'Perdita'
            else:
                stato = 'pareggio'
                stato_display = 'Pareggio'

            tot_entrate_anno += entrate
            tot_uscite_anno += uscite

            prospetto_mesi.append({
                'mese': mese_idx,
                'nome_mese': nomi_mesi[mese_idx - 1],
                'entrate': entrate,
                'uscite': uscite,
                'saldo': saldo,
                'stato': stato,
                'stato_display': stato_display,
                'movimenti_count': qs_mese.count(),
            })

        saldo_totale = tot_entrate_anno - tot_uscite_anno
        if saldo_totale > 0.001:
            stato_totale = 'avanzo'
            stato_totale_display = 'Avanzo'
        elif saldo_totale < -0.001:
            stato_totale = 'perdita'
            stato_totale_display = 'Perdita'
        else:
            stato_totale = 'pareggio'
            stato_totale_display = 'Pareggio'

        anni = list(MovimentoPrimaNota.objects.dates('data', 'year').values_list('data__year', flat=True))
        anni = sorted(list(set([y for y in anni if y >= 2026])), reverse=True)
        cur_year = max(2026, timezone.now().year)
        if cur_year not in anni:
            anni.insert(0, cur_year)

        return Response({
            'anno': anno,
            'anni_disponibili': anni,
            'mesi': prospetto_mesi,
            'totale_entrate': tot_entrate_anno,
            'totale_uscite': tot_uscite_anno,
            'saldo_totale': saldo_totale,
            'stato_totale': stato_totale,
            'stato_totale_display': stato_totale_display,
        })

    @action(detail=False, methods=['get'], url_path='bilancio-annuale')
    def bilancio_annuale(self, request):
        """
        Restituisce il bilancio annuale con due tabelle distinte (Entrate e Uscite),
        con colonne: VOCE (categoria), GEN, FEB, MAR, APR, MAG, GIU, LUG, AGO, SET, OTT, NOV, DIC, TOTALE.
        """
        from django.db.models import Sum

        anno_param = request.query_params.get('anno')
        try:
            anno = int(anno_param) if anno_param else max(2026, timezone.now().year)
        except ValueError:
            anno = max(2026, timezone.now().year)
        if anno < 2026:
            anno = 2026

        CategoriaBilancio.ensure_defaults()
        qs_anno = MovimentoPrimaNota.objects.filter(data__year=anno)

        def elabora_tipo(tipo_val):
            # Categorie configurate
            cat_config = list(CategoriaBilancio.objects.filter(tipo=tipo_val).order_by('ordine', 'nome').values_list('nome', flat=True))
            # Categorie presenti nei movimenti dell'anno
            cat_mov = list(qs_anno.filter(tipo=tipo_val).values_list('categoria', flat=True).distinct())

            tutte_cat = []
            for c in cat_config:
                if c not in tutte_cat:
                    tutte_cat.append(c)
            for c in sorted(cat_mov):
                if c and c not in tutte_cat:
                    tutte_cat.append(c)

            righe = []
            totali_mesi = [0.0] * 12
            totale_complessivo = 0.0

            for cat in tutte_cat:
                importi_mesi = []
                tot_riga = 0.0
                for m in range(1, 13):
                    val = float(qs_anno.filter(tipo=tipo_val, categoria=cat, data__month=m).aggregate(tot=Sum('importo'))['tot'] or 0.0)
                    importi_mesi.append(val)
                    tot_riga += val
                    totali_mesi[m - 1] += val

                totale_complessivo += tot_riga
                righe.append({
                    'categoria': cat,
                    'mesi': importi_mesi,
                    'totale': tot_riga,
                })

            return {
                'righe': righe,
                'totali_mesi': totali_mesi,
                'totale_complessivo': totale_complessivo,
            }

        dati_entrate = elabora_tipo('entrata')
        dati_uscite = elabora_tipo('uscita')

        saldo_mesi = [
            round(dati_entrate['totali_mesi'][i] - dati_uscite['totali_mesi'][i], 2)
            for i in range(12)
        ]
        saldo_complessivo = round(dati_entrate['totale_complessivo'] - dati_uscite['totale_complessivo'], 2)

        anni = list(MovimentoPrimaNota.objects.dates('data', 'year').values_list('data__year', flat=True))
        anni = sorted(list(set([y for y in anni if y >= 2026])), reverse=True)
        cur_year = max(2026, timezone.now().year)
        if cur_year not in anni:
            anni.insert(0, cur_year)

        mesi_labels = ['GEN', 'FEB', 'MAR', 'APR', 'MAG', 'GIU', 'LUG', 'AGO', 'SET', 'OTT', 'NOV', 'DIC']

        return Response({
            'anno': anno,
            'anni_disponibili': anni,
            'mesi_labels': mesi_labels,
            'entrate': dati_entrate,
            'uscite': dati_uscite,
            'saldo_mesi': saldo_mesi,
            'saldo_complessivo': saldo_complessivo,
        })


class CategoriaBilancioViewSet(viewsets.ModelViewSet):

    """
    CRUD completo per le categorie di Bilancio (Entrate e Uscite).
    """
    queryset = CategoriaBilancio.objects.all()
    serializer_class = CategoriaBilancioSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['tipo']
    search_fields = ['nome', 'descrizione']
    ordering_fields = ['tipo', 'ordine', 'nome', 'created_at']
    ordering = ['tipo', 'ordine', 'nome']

    def get_queryset(self):
        CategoriaBilancio.ensure_defaults()
        return super().get_queryset()

    @action(detail=False, methods=['post'], url_path='reset-defaults')
    def reset_defaults(self, request):
        """Ripristina o reintegra le categorie predefinite per entrate e uscite."""
        CategoriaBilancio.ensure_defaults()
        serializer = self.get_serializer(self.get_queryset(), many=True)
        return Response({
            'success': True,
            'message': 'Categorie predefinite verificate e integrate con successo.',
            'categorie': serializer.data
        })


# ─── 2.15 Configurazione ASD & Membri Direttivo ─────────────────

class ConfigurazioneASDViewSet(viewsets.ViewSet):
    """
    Gestione e configurazione dei dati generali dell'ASD (nome, CF, sede legale, sede operativa, ecc.).
    """
    permission_classes = [permissions.IsAuthenticated]

    def list(self, request):
        asd = ConfigurazioneASD.get_instance()
        serializer = ConfigurazioneASDSerializer(asd)
        return Response(serializer.data)

    @action(detail=False, methods=['post', 'put', 'patch'], url_path='salva')
    def salva(self, request):
        asd = ConfigurazioneASD.get_instance()
        serializer = ConfigurazioneASDSerializer(asd, data=request.data, partial=True)
        if serializer.is_valid():
            serializer.save()
            return Response({
                'success': True,
                'message': 'Dati ASD aggiornati con successo.',
                'dati': serializer.data
            })
        return Response({
            'success': False,
            'error': 'Dati non validi.',
            'errors': serializer.errors
        }, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['get'], url_path='dati-verbale-default')
    def dati_verbale_default(self, request):
        """
        Restituisce i dati iniziali e di verifica per la generazione del verbale di approvazione rendiconto.
        """
        import datetime
        now = timezone.now()
        cur_year = now.year
        anno_default = cur_year - 1 if now.month <= 6 else cur_year

        anni = list(MovimentoPrimaNota.objects.dates('data', 'year').values_list('data__year', flat=True))
        anni = sorted(list(set([y for y in anni if y >= 2024])), reverse=True)
        if anno_default not in anni:
            anni.insert(0, anno_default)

        asd = ConfigurazioneASD.get_instance()
        pres = MembroDirettivo.objects.filter(ruolo='presidente').first()
        vice = MembroDirettivo.objects.filter(ruolo='vicepresidente').first()
        seg = MembroDirettivo.objects.filter(ruolo='segretario').first()

        gd_config = GoogleDriveConfig.get_instance()
        tmpl = DocumentTemplate.objects.filter(chiave='verbale_rendiconto').first()
        has_tmpl = bool(tmpl and tmpl.file and os.path.exists(tmpl.file.path))
        if not has_tmpl:
            from django.conf import settings
            has_tmpl = os.path.exists(os.path.join(settings.MEDIA_ROOT, 'templates_pdf', 'Verbale.pdf'))

        return Response({
            'success': True,
            'anno_esercizio_default': anno_default,
            'anni_disponibili': anni,
            'data_assemblea_default': now.strftime('%Y-%m-%d'),
            'orario_assemblea_default': '20:00',
            'data_affissione_default': (now - datetime.timedelta(days=15)).strftime('%Y-%m-%d'),
            'presidente': pres.nome_completo if pres else '',
            'has_firma_presidente': bool(pres and pres.firma and os.path.exists(pres.firma.path)),
            'vicepresidente': vice.nome_completo if vice else '',
            'has_firma_vicepresidente': bool(vice and vice.firma and os.path.exists(vice.firma.path)),
            'segretario': seg.nome_completo if seg else '',
            'has_firma_segretario': bool(seg and seg.firma and os.path.exists(seg.firma.path)),
            'sede_legale': asd.sede_legale or '',
            'google_drive_configured': gd_config.is_configured,
            'google_drive_folder_id': gd_config.folder_verbali_id or gd_config.folder_id,
            'google_drive_folder_nome': gd_config.folder_verbali_nome or gd_config.folder_ricevute_nome or 'Predefinita',
            'has_template_verbale': has_tmpl,
        })

    @action(detail=False, methods=['post'], url_path='genera-verbale')
    def genera_verbale(self, request):
        """
        Genera il verbale compilato in formato PDF dai parametri inviati dal form.
        """
        data_assemblea = request.data.get('data_assemblea')
        orario_assemblea = request.data.get('orario_assemblea')
        data_affissione = request.data.get('data_affissione_convocazione')
        anno_esercizio = request.data.get('anno_esercizio')

        if not data_assemblea:
            return Response({'success': False, 'error': 'Il campo "Data assemblea" è obbligatorio.'}, status=status.HTTP_400_BAD_REQUEST)
        if not orario_assemblea:
            return Response({'success': False, 'error': 'Il campo "Orario assemblea" è obbligatorio.'}, status=status.HTTP_400_BAD_REQUEST)
        if not data_affissione:
            return Response({'success': False, 'error': 'Il campo "Data affissione convocazione" è obbligatorio.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            from .pdf_template_service import genera_pdf_verbale_rendiconto
            pdf_bytes, filename, info = genera_pdf_verbale_rendiconto(
                data_assemblea=data_assemblea,
                orario_assemblea=orario_assemblea,
                data_affissione=data_affissione,
                anno_esercizio=anno_esercizio
            )
            response = HttpResponse(pdf_bytes, content_type='application/pdf')
            response['Content-Disposition'] = f'inline; filename="{filename}"'
            response['X-Filename'] = filename
            return response
        except Exception as e:
            return Response({'success': False, 'error': f"Errore generazione verbale: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'], url_path='upload-verbale-drive')
    def upload_verbale_drive(self, request):
        """
        Genera il verbale e lo carica direttamente nella cartella Verbali di Google Drive.
        """
        data_assemblea = request.data.get('data_assemblea')
        orario_assemblea = request.data.get('orario_assemblea')
        data_affissione = request.data.get('data_affissione_convocazione')
        anno_esercizio = request.data.get('anno_esercizio')

        if not data_assemblea or not orario_assemblea or not data_affissione:
            return Response({'success': False, 'error': 'Tutti i campi (Data, Orario e Data affissione) sono obbligatori.'}, status=status.HTTP_400_BAD_REQUEST)

        config = GoogleDriveConfig.get_instance()
        if not config.is_configured:
            return Response({
                'success': False,
                'error': 'Google Drive non configurato. Vai in Impostazioni > Google Drive per collegare il tuo account.'
            }, status=status.HTTP_400_BAD_REQUEST)

        target_folder_id = config.folder_verbali_id or config.folder_id
        if not target_folder_id:
            return Response({
                'success': False,
                'error': 'Nessuna cartella di destinazione impostata per i Verbali. Selezionala in Impostazioni > Google Drive.'
            }, status=status.HTTP_400_BAD_REQUEST)

        try:
            from .pdf_template_service import genera_pdf_verbale_rendiconto
            pdf_bytes, filename, info = genera_pdf_verbale_rendiconto(
                data_assemblea=data_assemblea,
                orario_assemblea=orario_assemblea,
                data_affissione=data_affissione,
                anno_esercizio=anno_esercizio
            )

            from googleapiclient.http import MediaIoBaseUpload
            import io

            drive_service = get_google_drive_service(config)

            file_metadata = {
                'name': filename,
                'parents': [target_folder_id],
                'description': f"Verbale di approvazione rendiconto {info['anno_esercizio']} redatto in data {info['data_assemblea']}"
            }

            media = MediaIoBaseUpload(io.BytesIO(pdf_bytes), mimetype='application/pdf', resumable=True)
            uploaded_file = drive_service.files().create(
                body=file_metadata,
                media_body=media,
                fields='id, name, webViewLink',
                supportsAllDrives=True
            ).execute()

            folder_nome = config.folder_verbali_nome or config.folder_ricevute_nome or 'Google Drive'

            return Response({
                'success': True,
                'message': f"Verbale caricato con successo su Google Drive nella cartella '{folder_nome}'!",
                'file_id': uploaded_file.get('id'),
                'filename': uploaded_file.get('name'),
                'webViewLink': uploaded_file.get('webViewLink'),
                'folder_nome': folder_nome,
                'info': info
            })
        except Exception as e:
            return Response({'success': False, 'error': f"Errore caricamento su Google Drive: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class MembroDirettivoViewSet(viewsets.ModelViewSet):
    """
    Gestione anagrafiche dei membri del direttivo (Presidente, Vicepresidente, Segretario)
    e caricamento della loro firma autografa.
    """
    queryset = MembroDirettivo.objects.all().order_by('ordine', 'ruolo')
    serializer_class = MembroDirettivoSerializer
    permission_classes = [permissions.IsAuthenticated]

    def list(self, request, *args, **kwargs):
        MembroDirettivo.ensure_defaults()
        return super().list(request, *args, **kwargs)

    @action(detail=True, methods=['post'], url_path='upload-firma')
    def upload_firma(self, request, pk=None):
        """Carica l'immagine della firma per il membro del direttivo specificato."""
        membro = self.get_object()
        file_obj = request.FILES.get('firma') or request.FILES.get('file')
        if not file_obj:
            return Response({'success': False, 'error': 'Nessun file immagine fornito.'}, status=status.HTTP_400_BAD_REQUEST)

        # Rimuovi l'eventuale file precedente
        if membro.firma:
            try:
                membro.firma.delete(save=False)
            except Exception:
                pass

        membro.firma = file_obj
        membro.save()

        serializer = self.get_serializer(membro)
        return Response({
            'success': True,
            'message': f'Firma caricata con successo per {membro.get_ruolo_display()}.',
            'membro': serializer.data
        })

    @action(detail=True, methods=['post', 'delete'], url_path='remove-firma')
    def remove_firma(self, request, pk=None):
        """Rimuove l'immagine della firma del membro del direttivo specificato."""
        membro = self.get_object()
        if membro.firma:
            try:
                membro.firma.delete(save=False)
            except Exception:
                pass
            membro.firma = None
            membro.save()

        serializer = self.get_serializer(membro)
        return Response({
            'success': True,
            'message': f'Firma rimossa con successo per {membro.get_ruolo_display()}.',
            'membro': serializer.data
        })

    @action(detail=True, methods=['get'], url_path='firma-file', permission_classes=[permissions.AllowAny])
    def firma_file(self, request, pk=None):
        """Serve l'immagine della firma associata al membro."""
        import os
        membro = self.get_object()
        if not membro.firma or not membro.firma.name:
            raise Http404("Nessuna firma presente per questo membro.")
        try:
            filename = os.path.basename(membro.firma.name)
            ext = os.path.splitext(filename)[1].lower()
            ct = 'image/png' if ext == '.png' else ('image/jpeg' if ext in ['.jpg', '.jpeg'] else 'image/png')
            return FileResponse(membro.firma.open('rb'), content_type=ct, filename=filename)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)







# ─── 2.5 Export / Download Pacchetto Mobile APK ───────────────────

@api_view(['GET'])
@permission_classes([permissions.AllowAny])
def get_apk_info(request):
    """Restituisce informazioni sulla disponibilità del file APK Android generato."""
    import os
    from django.conf import settings

    candidate_paths = [
        os.path.join(settings.BASE_DIR, 'flutter_app', 'build', 'app', 'outputs', 'apk', 'release', 'app-release.apk'),
        os.path.join(settings.BASE_DIR, 'flutter_app', 'build', 'app', 'outputs', 'flutter-apk', 'app-release.apk'),
    ]
    for apk_path in candidate_paths:
        if os.path.exists(apk_path):
            stat = os.stat(apk_path)
            size_mb = round(stat.st_size / (1024 * 1024), 1)
            modified_dt = datetime.datetime.fromtimestamp(stat.st_mtime).strftime('%d/%m/%Y %H:%M')
            return Response({
                'available': True,
                'filename': 'TantoTango-Manager.apk',
                'size_bytes': stat.st_size,
                'size_mb': size_mb,
                'modified_at': modified_dt,
                'download_url': '/api/app/download-apk/',
            })
    return Response({
        'available': False,
        'message': 'File APK non ancora generato sul server.',
    })


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
def download_mobile_apk(request):
    """Scarica il file APK dell'app Android TantoTango Manager."""
    import os
    from django.conf import settings

    candidate_paths = [
        os.path.join(settings.BASE_DIR, 'flutter_app', 'build', 'app', 'outputs', 'apk', 'release', 'app-release.apk'),
        os.path.join(settings.BASE_DIR, 'flutter_app', 'build', 'app', 'outputs', 'flutter-apk', 'app-release.apk'),
    ]
    for apk_path in candidate_paths:
        if os.path.exists(apk_path):
            response = FileResponse(
                open(apk_path, 'rb'),
                as_attachment=True,
                filename='TantoTango-Manager.apk',
                content_type='application/vnd.android.package-archive',
            )
            return response
    raise Http404("File APK non trovato sul server.")


# ─────────────────────────────────────────────────────────────────────────────
# LIBRO SOCI
# ─────────────────────────────────────────────────────────────────────────────

def genera_excel_libro_soci(soci_qs):
    """
    Genera il file XLSX del Libro Soci formattato secondo le specifiche.
    Ordinamento: numeroProgressivo ASC.
    """
    import io
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Libro Soci"

    # Stili
    header_fill = PatternFill(start_color="1F4E79", end_color="1F4E79", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    data_font = Font(name="Calibri", size=10)
    center_align = Alignment(horizontal="center", vertical="center")
    left_align = Alignment(horizontal="left", vertical="center")
    right_align = Alignment(horizontal="right", vertical="center")

    thin_border = Border(
        left=Side(style='thin', color='D9D9D9'),
        right=Side(style='thin', color='D9D9D9'),
        top=Side(style='thin', color='D9D9D9'),
        bottom=Side(style='thin', color='D9D9D9')
    )

    headers = [
        "Numero Tessera",
        "Cognome",
        "Nome",
        "Data Nascita",
        "Luogo Nascita",
        "Codice Fiscale",
        "Residenza",
        "Telefono",
        "Email",
        "Data Iscrizione",
        "Categoria",
        "Quota Associativa",
        "Stato",
        "Data Cessazione",
        "Motivo Cessazione"
    ]

    ws.append(headers)
    ws.row_dimensions[1].height = 28

    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = header_alignment

    def natural_sort_key(s):
        val = s.numero_tessera or ''
        try:
            return (0, int(val), '')
        except (ValueError, TypeError):
            import re
            m = re.match(r'(\d+)(.*)', str(val))
            if m:
                return (0, int(m.group(1)), m.group(2))
            return (1, 0, str(val))

    soci_list = sorted(list(soci_qs), key=natural_sort_key)
    for socio in soci_list:
        stato_str = "Attivo" if socio.attivo else "Cessato"
        quota_val = float(socio.quota_associativa) if socio.quota_associativa is not None else 0.0

        row_data = [
            socio.numero_tessera,
            socio.cognome,
            socio.nome,
            socio.data_nascita.strftime('%d/%m/%Y') if socio.data_nascita else '',
            socio.luogo_nascita or '',
            socio.codice_fiscale or '',
            socio.indirizzo_residenza or '',
            socio.telefono or '',
            socio.email or '',
            socio.data_iscrizione.strftime('%d/%m/%Y') if socio.data_iscrizione else '',
            socio.get_categoria_display(),
            quota_val,
            stato_str,
            socio.data_cessazione.strftime('%d/%m/%Y') if socio.data_cessazione else '',
            socio.get_motivo_cessazione_display() if socio.motivo_cessazione else ''
        ]
        ws.append(row_data)
        current_row = ws.max_row
        ws.row_dimensions[current_row].height = 20

        for col_idx in range(1, len(row_data) + 1):
            cell = ws.cell(row=current_row, column=col_idx)
            cell.font = data_font
            cell.border = thin_border
            if col_idx in [4, 10, 13, 14]:
                cell.alignment = center_align
            elif col_idx == 12:
                cell.alignment = right_align
                cell.number_format = '€ #,##0.00'
            else:
                cell.alignment = left_align

    # Adattamento larghezza colonne
    for col in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            val_str = str(cell.value or '')
            if len(val_str) > max_len:
                max_len = len(val_str)
        ws.column_dimensions[col_letter].width = max(max_len + 4, 12)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    xlsx_bytes = output.getvalue()
    today_str = datetime.date.today().strftime('%Y%m%d')
    filename = f"Libro_Soci_{today_str}.xlsx"
    return xlsx_bytes, filename


class SocioViewSet(viewsets.ModelViewSet):
    queryset = Socio.objects.all().order_by(Length('numero_tessera'), 'numero_tessera')
    serializer_class = SocioSerializer
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ['nome', 'cognome', 'codice_fiscale', 'numero_tessera']
    ordering_fields = ['numero_tessera', 'cognome', 'nome', 'data_iscrizione', 'attivo']
    ordering = ['numero_tessera']

    def filter_queryset(self, queryset):
        ordering = self.request.query_params.get('ordering', 'numero_tessera')
        qs = super().filter_queryset(queryset)
        if ordering in ['numero_tessera', '+numero_tessera']:
            return qs.order_by(Length('numero_tessera').asc(), 'numero_tessera')
        elif ordering == '-numero_tessera':
            return qs.order_by(Length('numero_tessera').desc(), '-numero_tessera')
        return qs

    def get_queryset(self):
        qs = super().get_queryset()

        stato = self.request.query_params.get('stato')
        attivo_param = self.request.query_params.get('attivo')
        if stato:
            if stato.lower() == 'attivi':
                qs = qs.filter(attivo=True)
            elif stato.lower() == 'cessati':
                qs = qs.filter(attivo=False)
        elif attivo_param is not None:
            if attivo_param.lower() in ['true', '1']:
                qs = qs.filter(attivo=True)
            elif attivo_param.lower() in ['false', '0']:
                qs = qs.filter(attivo=False)

        categoria = self.request.query_params.get('categoria')
        if categoria:
            qs = qs.filter(categoria=categoria)

        origine = self.request.query_params.get('origine')
        if origine:
            qs = qs.filter(origine=origine)

        senza_allievo = self.request.query_params.get('senza_allievo')
        if senza_allievo is not None and senza_allievo.lower() in ['true', '1']:
            qs = qs.filter(allievo__isnull=True)

        return qs

    def perform_destroy(self, instance):
        if instance.origine == OrigineSocio.STUDENTE or instance.allievo is not None:
            from rest_framework.exceptions import ValidationError
            raise ValidationError("I soci derivati da allievi non possono essere eliminati direttamente dal Libro Soci.")
        instance.delete()

    @action(detail=True, methods=['post'], url_path='cessazione')
    def cessazione(self, request, pk=None):
        socio = self.get_object()
        data_cessazione_raw = request.data.get('data_cessazione')
        motivo_cessazione = request.data.get('motivo_cessazione')

        if not motivo_cessazione:
            return Response({'error': 'Il motivo della cessazione è obbligatorio.'}, status=status.HTTP_400_BAD_REQUEST)

        valid_motivi = [c[0] for c in MotivoCessazione.choices]
        if motivo_cessazione not in valid_motivi:
            return Response({'error': f'Motivo cessazione non valido. Valori ammessi: {", ".join(valid_motivi)}'}, status=status.HTTP_400_BAD_REQUEST)

        if data_cessazione_raw:
            try:
                data_cessazione = datetime.datetime.strptime(data_cessazione_raw, '%Y-%m-%d').date()
            except ValueError:
                return Response({'error': 'Formato data_cessazione non valido. Usare YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)
        else:
            data_cessazione = datetime.date.today()

        socio.attivo = False
        socio.data_cessazione = data_cessazione
        socio.motivo_cessazione = motivo_cessazione
        socio.save()

        serializer = self.get_serializer(socio)
        return Response(serializer.data)

    @action(detail=False, methods=['get', 'post'], url_path='export', permission_classes=[permissions.AllowAny])
    def export_excel(self, request):
        # Verifica autenticazione tramite Sessione, Header Authorization o query param ?token=...
        user = request.user if (request.user and request.user.is_authenticated) else None
        if not user:
            auth_header = request.headers.get('Authorization', '')
            token_key = None
            if auth_header.startswith('Token '):
                token_key = auth_header.split(' ')[1].strip()
            elif request.GET.get('token'):
                token_key = request.GET.get('token').strip()
            elif request.data and isinstance(request.data, dict) and request.data.get('token'):
                token_key = str(request.data.get('token')).strip()

            if token_key:
                from rest_framework.authtoken.models import Token
                try:
                    token_obj = Token.objects.select_related('user').get(key=token_key)
                    user = token_obj.user
                except Token.DoesNotExist:
                    pass

        if not user:
            return Response({'detail': 'Non sono state immesse le credenziali di autenticazione.'}, status=status.HTTP_401_UNAUTHORIZED)

        qs = self.filter_queryset(self.get_queryset())
        xlsx_bytes, filename = genera_excel_libro_soci(qs)

        upload_drive = request.query_params.get('upload_drive', '').lower() in ['true', '1']
        if not upload_drive and request.method == 'POST' and isinstance(request.data, dict):
            upload_drive = str(request.data.get('upload_drive', '')).lower() in ['true', '1']

        if upload_drive:
            config = GoogleDriveConfig.get_instance()
            if not config.is_configured:
                return Response({
                    'success': False,
                    'error': 'Google Drive non configurato. Vai in Impostazioni > Google Drive per collegare il tuo account.'
                }, status=status.HTTP_400_BAD_REQUEST)

            target_folder_id = config.folder_libro_soci_id or config.folder_id
            if not target_folder_id:
                return Response({
                    'success': False,
                    'error': 'Nessuna cartella di destinazione impostata per il Libro Soci. Selezionala in Impostazioni > Google Drive.'
                }, status=status.HTTP_400_BAD_REQUEST)

            try:
                from googleapiclient.http import MediaIoBaseUpload
                import io

                drive_service = get_google_drive_service(config)

                # Cerca file preesistenti del Libro Soci nella cartella di destinazione
                query = f"name contains 'Libro_Soci_' and '{target_folder_id}' in parents and trashed = false"
                existing = drive_service.files().list(
                    q=query,
                    spaces='drive',
                    fields='files(id, name, webViewLink)',
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True
                ).execute()

                files_found = existing.get('files', [])

                media = MediaIoBaseUpload(
                    io.BytesIO(xlsx_bytes),
                    mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    resumable=True
                )

                file_metadata = {
                    'name': filename,
                    'parents': [target_folder_id],
                    'description': f"Libro Soci esportato in data {datetime.date.today().strftime('%d/%m/%Y')}"
                }
                uploaded_file = drive_service.files().create(
                    body=file_metadata,
                    media_body=media,
                    fields='id, name, webViewLink',
                    supportsAllDrives=True
                ).execute()

                # Elimina tutti i file precedenti del Libro Soci nella cartella
                for old_f in files_found:
                    try:
                        if old_f.get('id') != uploaded_file.get('id'):
                            drive_service.files().delete(fileId=old_f['id'], supportsAllDrives=True).execute()
                            logger.info(f"File precedente Libro Soci eliminato da Google Drive: {old_f.get('name')} (id: {old_f.get('id')})")
                    except Exception as del_err:
                        logger.warning(f"Impossibile eliminare il vecchio file Drive {old_f.get('id')}: {del_err}")

                return Response({
                    'success': True,
                    'message': 'Libro Soci esportato correttamente su Google Drive.',
                    'file_id': uploaded_file.get('id'),
                    'filename': uploaded_file.get('name'),
                    'webViewLink': uploaded_file.get('webViewLink'),
                })
            except Exception as e:
                logger.exception("Errore upload Google Drive Libro Soci")
                return Response({'success': False, 'error': f"Errore durante l'upload su Google Drive: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        response = HttpResponse(
            xlsx_bytes,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response

    @action(detail=False, methods=['get'], url_path='drive-status')
    def drive_status(self, request):
        """
        Punto 5: Controlla lo stato del file Libro Soci su Google Drive:
        - Verifica se Google Drive è configurato.
        - Cerca il file Libro_Soci_*.xlsx nella cartella configurata.
        - Se non presente: status = 'NON_PRESENTE'.
        - Se presente: confronta la data di ultima modifica del file Drive (modifiedTime)
          con l'ultima data di modifica dei record dei soci (Max('updated_at')).
          Se modifiedTime < latest_socio_update: status = 'NON_AGGIORNATO'.
          Altrimenti: status = 'AGGIORNATO'.
        """
        config = GoogleDriveConfig.get_instance()
        if not config.is_configured:
            return Response({
                'configured': False,
                'status': 'NON_CONFIGURATO',
                'message': 'Google Drive non configurato.',
            })

        target_folder_id = config.folder_libro_soci_id or config.folder_id
        if not target_folder_id:
            return Response({
                'configured': False,
                'status': 'NON_CONFIGURATO',
                'message': 'Nessuna cartella impostata per il Libro Soci in Google Drive.',
            })

        try:
            drive_service = get_google_drive_service(config)
            query = f"name contains 'Libro_Soci_' and '{target_folder_id}' in parents and trashed = false"
            res = drive_service.files().list(
                q=query,
                spaces='drive',
                fields='files(id, name, modifiedTime, webViewLink)',
                orderBy='modifiedTime desc',
                pageSize=1,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True
            ).execute()

            files = res.get('files', [])
            if not files:
                return Response({
                    'configured': True,
                    'status': 'NON_PRESENTE',
                    'message': 'Nessun file del Libro Soci presente su Google Drive.',
                    'last_drive_update': None,
                    'webViewLink': None,
                    'differenze': [],
                    'differenze_count': 0,
                })

            drive_file = files[0]
            drive_mod_str = drive_file.get('modifiedTime')
            drive_mod_dt = None
            if drive_mod_str:
                drive_mod_dt = datetime.datetime.fromisoformat(drive_mod_str.replace('Z', '+00:00'))

            from django.db.models import Max
            latest_socio_update = Socio.objects.aggregate(m=Max('updated_at'))['m']

            is_obsolete = False
            differenze = []
            if latest_socio_update and drive_mod_dt:
                is_obsolete = latest_socio_update > drive_mod_dt

            if is_obsolete and drive_mod_dt:
                # Scarica il file Excel da Drive per confrontare i singoli campi modificati
                drive_rows_by_tessera = {}
                try:
                    import io
                    import openpyxl
                    file_bytes = drive_service.files().get_media(
                        fileId=drive_file['id'],
                        supportsAllDrives=True,
                    ).execute()
                    wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
                    ws = wb.active
                    rows_iter = ws.iter_rows(values_only=True)
                    headers = next(rows_iter, None)
                    if headers:
                        header_idx = {str(h).strip(): idx for idx, h in enumerate(headers) if h is not None}
                        tess_idx = header_idx.get('N. Tessera', 0)
                        for row in rows_iter:
                            if not row or len(row) <= tess_idx:
                                continue
                            t_val = str(row[tess_idx] or '').strip()
                            if t_val:
                                drive_rows_by_tessera[t_val] = (row, header_idx)
                except Exception as e_diff:
                    logger.warning(f"Impossibile leggere dettagli differenze da Excel Drive: {e_diff}")

                def _fmt_drive_cell(val):
                    if val is None:
                        return ''
                    if isinstance(val, (datetime.datetime, datetime.date)):
                        return val.strftime('%d/%m/%Y')
                    return str(val).strip()

                def _fmt_quota(val):
                    try:
                        return f"{float(val):.2f} €"
                    except (ValueError, TypeError):
                        return str(val or '').strip()

                soci_modificati = Socio.objects.filter(updated_at__gt=drive_mod_dt).order_by(Length('numero_tessera'), 'numero_tessera')
                for s in soci_modificati:
                    is_nuovo = bool(s.created_at and s.created_at > drive_mod_dt)
                    campi_modificati = []
                    drive_entry = drive_rows_by_tessera.get(str(s.numero_tessera or '').strip())
                    if drive_entry and not is_nuovo:
                        row, h_idx = drive_entry
                        current_fields = [
                            ('Cognome', s.cognome or ''),
                            ('Nome', s.nome or ''),
                            ('Data Nascita', s.data_nascita.strftime('%d/%m/%Y') if s.data_nascita else ''),
                            ('Luogo Nascita', s.luogo_nascita or ''),
                            ('Codice Fiscale', s.codice_fiscale or ''),
                            ('Residenza', s.indirizzo_residenza or ''),
                            ('Telefono', s.telefono or ''),
                            ('Email', s.email or ''),
                            ('Data Iscrizione', s.data_iscrizione.strftime('%d/%m/%Y') if s.data_iscrizione else ''),
                            ('Categoria', s.get_categoria_display() or ''),
                            ('Quota Associativa', _fmt_quota(s.quota_associativa if s.quota_associativa is not None else 0.0)),
                            ('Stato', 'Attivo' if s.attivo else 'Cessato'),
                            ('Data Cessazione', s.data_cessazione.strftime('%d/%m/%Y') if s.data_cessazione else ''),
                            ('Motivo Cessazione', s.get_motivo_cessazione_display() if s.motivo_cessazione else ''),
                        ]
                        for label, cur_val in current_fields:
                            col_i = h_idx.get(label)
                            if col_i is None or col_i >= len(row):
                                continue
                            raw_old = row[col_i]
                            old_val = _fmt_quota(raw_old) if label == 'Quota Associativa' else _fmt_drive_cell(raw_old)
                            if old_val != str(cur_val).strip():
                                campi_modificati.append({
                                    'campo': label,
                                    'prima': old_val,
                                    'dopo': str(cur_val).strip(),
                                })

                    differenze.append({
                        'id': s.id,
                        'numero_tessera': s.numero_tessera,
                        'nome_completo': s.nome_completo,
                        'attivo': s.attivo,
                        'is_nuovo': is_nuovo,
                        'updated_at': s.updated_at.isoformat() if s.updated_at else None,
                        'created_at': s.created_at.isoformat() if s.created_at else None,
                        'campi_modificati': campi_modificati,
                    })

            status_str = 'NON_AGGIORNATO' if is_obsolete else 'AGGIORNATO'
            message = (
                'Il file del Libro Soci su Google Drive non è aggiornato rispetto alle ultime modifiche sul sistema.'
                if is_obsolete else
                'Il file su Google Drive è aggiornato.'
            )

            return Response({
                'configured': True,
                'status': status_str,
                'message': message,
                'filename': drive_file.get('name'),
                'webViewLink': drive_file.get('webViewLink'),
                'last_drive_update': drive_mod_dt.isoformat() if drive_mod_dt else None,
                'last_system_update': latest_socio_update.isoformat() if latest_socio_update else None,
                'differenze_count': len(differenze),
                'differenze': differenze,
            })
        except Exception as e:
            logger.exception("Errore recupero drive-status Libro Soci")
            return Response({
                'configured': True,
                'status': 'ERRORE',
                'message': f"Impossibile verificare lo stato di Google Drive: {str(e)}",
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['get'], url_path='tessera-pdf', permission_classes=[permissions.AllowAny])
    def tessera_pdf(self, request, pk=None):
        """Restituisce il PDF della tessera associativa compilato per il socio."""
        user = request.user if (request.user and request.user.is_authenticated) else None
        if not user:
            auth_header = request.headers.get('Authorization', '')
            token_key = None
            if auth_header.startswith('Token '):
                token_key = auth_header.split(' ')[1].strip()
            elif request.GET.get('token'):
                token_key = request.GET.get('token').strip()

            if token_key:
                from rest_framework.authtoken.models import Token
                try:
                    token_obj = Token.objects.select_related('user').get(key=token_key)
                    user = token_obj.user
                except Token.DoesNotExist:
                    pass

        if not user:
            return Response({'detail': 'Non sono state immesse le credenziali di autenticazione.'}, status=status.HTTP_401_UNAUTHORIZED)

        socio = self.get_object()
        try:
            from .pdf_template_service import genera_pdf_tessera_associativa_da_template
            pdf_bytes = genera_pdf_tessera_associativa_da_template(socio)
            if not pdf_bytes:
                return Response(
                    {'error': 'Template Tessera Associativa non trovato o non configurato. Caricalo nella sezione Template PDF.'},
                    status=status.HTTP_404_NOT_FOUND
                )

            safe_name = "".join(c for c in f"{socio.cognome}_{socio.nome}" if c.isalnum() or c in (' ', '_', '-')).strip().replace(' ', '_')
            filename = f"Tessera_Socio_{socio.numero_tessera}_{safe_name}.pdf"
            disposition = 'attachment' if request.GET.get('download') in ('1', 'true') else 'inline'
            response = HttpResponse(pdf_bytes, content_type='application/pdf')
            response['Content-Disposition'] = f'{disposition}; filename="{filename}"'
            return response
        except Exception as e:
            logger.exception("Errore generazione PDF Tessera Associativa")
            return Response({'error': f"Errore generazione PDF Tessera Associativa: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['post'], url_path='send-tessera-whatsapp')
    def send_tessera_whatsapp(self, request, pk=None):
        """Invia il PDF della tessera associativa compilato via WhatsApp al socio."""
        socio = self.get_object()
        telefono = (request.data.get('telefono') or socio.telefono or '').strip()
        if not telefono and socio.allievo and socio.allievo.telefono:
            telefono = socio.allievo.telefono.strip()

        if not telefono or telefono.upper() == 'TBD':
            return Response({
                'success': False,
                'error': f"Numero di telefono mancante per {socio.cognome} {socio.nome}. Specifica un numero WhatsApp valido."
            }, status=status.HTTP_400_BAD_REQUEST)

        messaggio = request.data.get('messaggio')
        if not messaggio or not str(messaggio).strip():
            messaggio = (
                f"Ciao {socio.nome}, in allegato trovi la tua Tessera Associativa n. {socio.numero_tessera}!"
            )

        try:
            from .pdf_template_service import genera_pdf_tessera_associativa_da_template
            pdf_bytes = genera_pdf_tessera_associativa_da_template(socio)
            if not pdf_bytes:
                return Response({
                    'success': False,
                    'error': 'Template Tessera Associativa non trovato o non configurato. Caricalo nella sezione Template PDF.'
                }, status=status.HTTP_404_NOT_FOUND)

            from .wa_client import send_whatsapp_document
            safe_name = "".join(c for c in f"{socio.cognome}_{socio.nome}" if c.isalnum() or c in (' ', '_', '-')).strip().replace(' ', '_')
            filename = f"Tessera_Socio_{socio.numero_tessera}_{safe_name}.pdf"

            res = send_whatsapp_document(
                to=telefono,
                file_bytes=pdf_bytes,
                filename=filename,
                caption=str(messaggio).strip()
            )
            if res.get('success'):
                return Response({
                    'success': True,
                    'message': f"Tessera associativa inviata con successo via WhatsApp a {telefono}!"
                })
            return Response({
                'success': False,
                'error': res.get('error', 'Errore durante l\'invio tramite WhatsApp Gateway.')
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            logger.exception("Errore invio WhatsApp Tessera Associativa")
            return Response({
                'success': False,
                'error': f"Errore invio WhatsApp Tessera Associativa: {str(e)}"
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['get'], url_path='date-iscrizione')
    def date_iscrizione(self, request):
        """Restituisce le date di iscrizione distinte presenti nel Libro Soci con il relativo conteggio."""
        from django.db.models import Count
        rows = (
            Socio.objects.exclude(data_iscrizione__isnull=True)
            .values('data_iscrizione')
            .annotate(count=Count('id'))
            .order_by('-data_iscrizione')
        )
        dates = [
            {
                'date': r['data_iscrizione'].strftime('%Y-%m-%d'),
                'count': r['count'],
            }
            for r in rows
        ]
        return Response({'dates': dates})

    @action(detail=False, methods=['get'], url_path='verbale-ammissione-pdf', permission_classes=[permissions.AllowAny])
    def verbale_ammissione_pdf(self, request):
        """Genera e restituisce il PDF del Verbale di Ammissione Socio per una data di iscrizione."""
        user = request.user if (request.user and request.user.is_authenticated) else None
        if not user:
            auth_header = request.headers.get('Authorization', '')
            token_key = None
            if auth_header.startswith('Token '):
                token_key = auth_header.split(' ')[1].strip()
            elif request.GET.get('token'):
                token_key = request.GET.get('token').strip()

            if token_key:
                from rest_framework.authtoken.models import Token
                try:
                    token_obj = Token.objects.select_related('user').get(key=token_key)
                    user = token_obj.user
                except Token.DoesNotExist:
                    pass

        if not user:
            return Response({'detail': 'Non sono state immesse le credenziali di autenticazione.'}, status=status.HTTP_401_UNAUTHORIZED)

        data_isc = (request.GET.get('data_iscrizione') or '').strip()
        if not data_isc:
            return Response({'error': 'Parametro data_iscrizione obbligatorio (YYYY-MM-DD).'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            from .pdf_template_service import genera_pdf_verbale_ammissione_socio
            pdf_bytes, filename = genera_pdf_verbale_ammissione_socio(data_isc)

            drive_uploaded = False
            drive_folder_nome = ''
            drive_error = ''
            config = GoogleDriveConfig.get_instance()
            target_folder_id = (config.folder_verbali_direttivo_id or '').strip()
            if config.is_configured and target_folder_id:
                try:
                    from googleapiclient.http import MediaIoBaseUpload
                    import io

                    drive_service = get_google_drive_service(config)
                    query = f"name = '{filename}' and '{target_folder_id}' in parents and trashed = false"
                    existing = drive_service.files().list(
                        q=query,
                        spaces='drive',
                        fields='files(id, name, webViewLink)',
                        supportsAllDrives=True,
                        includeItemsFromAllDrives=True,
                    ).execute()
                    files_found = existing.get('files', [])
                    media = MediaIoBaseUpload(io.BytesIO(pdf_bytes), mimetype='application/pdf', resumable=True)

                    if files_found:
                        drive_service.files().update(
                            fileId=files_found[0]['id'],
                            media_body=media,
                            fields='id, name, webViewLink',
                            supportsAllDrives=True,
                        ).execute()
                    else:
                        file_metadata = {
                            'name': filename,
                            'parents': [target_folder_id],
                            'description': f"Verbale di ammissione soci - data iscrizione {data_isc}",
                        }
                        drive_service.files().create(
                            body=file_metadata,
                            media_body=media,
                            fields='id, name, webViewLink',
                            supportsAllDrives=True,
                        ).execute()

                    drive_uploaded = True
                    drive_folder_nome = config.folder_verbali_direttivo_nome or 'Verbali Consiglio Direttivo'
                except Exception as g_err:
                    logger.warning(f"Impossibile caricare il verbale ammissione soci su Google Drive: {g_err}")
                    drive_error = str(g_err)

            disposition = 'attachment' if request.GET.get('download') in ('1', 'true') else 'inline'
            response = HttpResponse(pdf_bytes, content_type='application/pdf')
            response['Content-Disposition'] = f'{disposition}; filename="{filename}"'
            response['X-Drive-Uploaded'] = 'true' if drive_uploaded else 'false'
            if drive_folder_nome:
                response['X-Drive-Folder'] = drive_folder_nome
            if drive_error:
                response['X-Drive-Error'] = drive_error
            return response
        except ValueError as ve:
            return Response({'error': str(ve)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            logger.exception("Errore generazione PDF Verbale Ammissione Socio")
            return Response({'error': f"Errore generazione PDF Verbale: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class ConvocazioneAssembleaViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Gestisce la generazione, l'invio (con privacy BCC), il reinvio e lo storico
    con prova legale delle convocazioni delle assemblee ai soci attivi.
    """
    queryset = ConvocazioneAssemblea.objects.prefetch_related('allegati').all().order_by('-data_invio')
    serializer_class = ConvocazioneAssembleaSerializer
    permission_classes = [permissions.IsAuthenticated]

    def _get_soci_attivi_split(self):
        soci_attivi = Socio.objects.filter(attivo=True).order_by('cognome', 'nome')
        con_email = []
        senza_email = []
        seen_emails = set()

        for s in soci_attivi:
            email_clean = (s.email or '').strip().lower()
            entry = {
                'id': s.id,
                'numero_tessera': s.numero_tessera or '',
                'cognome': s.cognome or '',
                'nome': s.nome or '',
                'email': email_clean,
            }
            if email_clean and '@' in email_clean:
                if email_clean not in seen_emails:
                    seen_emails.add(email_clean)
                    con_email.append(entry)
            else:
                senza_email.append(entry)
        return con_email, senza_email

    def _build_smtp_connection(self, config_asd):
        from django.core.mail import get_connection
        from django.conf import settings

        # Se in ambiente di test/locmem è impostato un backend non-SMTP esplicito, rispettalo
        backend_path = getattr(settings, 'EMAIL_BACKEND', 'django.core.mail.backends.smtp.EmailBackend')
        if backend_path != 'django.core.mail.backends.smtp.EmailBackend':
            return get_connection(fail_silently=False), True

        smtp_host = (getattr(config_asd, 'smtp_host', '') or '').strip()
        if smtp_host:
            return get_connection(
                backend='django.core.mail.backends.smtp.EmailBackend',
                host=smtp_host,
                port=int(getattr(config_asd, 'smtp_port', 587) or 587),
                username=(getattr(config_asd, 'smtp_username', '') or '').strip() or None,
                password=(getattr(config_asd, 'smtp_password', '') or '') or None,
                use_tls=bool(getattr(config_asd, 'smtp_use_tls', True)),
                use_ssl=bool(getattr(config_asd, 'smtp_use_ssl', False)),
                fail_silently=False,
            ), True

        env_host = (getattr(settings, 'EMAIL_HOST', '') or '').strip()
        if env_host:
            return get_connection(fail_silently=False), True

        return None, False

    def _send_and_persist(
        self,
        *,
        user,
        payload,
        attachments_data,
        convocazione_originale=None,
    ):
        import hashlib
        from email.utils import formataddr, make_msgid
        from django.core.mail import EmailMessage
        from django.core.files.base import ContentFile

        config_asd = ConfigurazioneASD.get_instance()
        con_email, senza_email = self._get_soci_attivi_split()
        if not con_email:
            return None, Response(
                {
                    'success': False,
                    'error': 'Nessun socio attivo con indirizzo email valido trovato in anagrafica.',
                    'soci_senza_email_count': len(senza_email),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        email_mittente = payload['email_mittente']
        nome_mittente = payload['nome_mittente']
        email_to = (
            (payload.get('email_destinatario_to') or '').strip()
            or (getattr(config_asd, 'email_tecnica_destinatario', '') or '').strip()
            or email_mittente
        )

        domain = email_mittente.split('@')[-1] if '@' in email_mittente else 'tantotango.it'
        generated_message_id = make_msgid(domain=domain)

        allegati_meta = []
        for att in attachments_data:
            raw_bytes = att['bytes']
            digest = hashlib.sha256(raw_bytes).hexdigest()
            allegati_meta.append({
                'filename': att['filename'],
                'size': len(raw_bytes),
                'content_type': att['content_type'],
                'sha256': digest,
            })

        convocazione = ConvocazioneAssemblea.objects.create(
            titolo=payload['titolo'],
            tipo_assemblea=payload['tipo_assemblea'],
            data_assemblea=payload['data_assemblea'],
            ora_prima_convocazione=payload['ora_prima_convocazione'],
            ora_seconda_convocazione=payload['ora_seconda_convocazione'],
            luogo=payload['luogo'],
            indirizzo_completo=payload['indirizzo_completo'],
            ordine_del_giorno=payload['ordine_del_giorno'],
            note_aggiuntive=payload.get('note_aggiuntive', ''),
            email_mittente=email_mittente,
            nome_mittente=nome_mittente,
            email_destinatario_to=email_to,
            oggetto_email=payload['oggetto_email'],
            corpo_email=payload['corpo_email'],
            destinatari_json=con_email,
            destinatari_count=len(con_email),
            soci_senza_email_json=senza_email,
            allegati_json=allegati_meta,
            message_id=generated_message_id,
            stato_invio=StatoInvioConvocazione.SUCCESSO,
            inviato_da=user if user and user.is_authenticated else None,
            inviato_da_username=(user.username if user and user.is_authenticated else ''),
            convocazione_originale=convocazione_originale,
        )

        for att, meta in zip(attachments_data, allegati_meta):
            all_obj = ConvocazioneAllegato(
                convocazione=convocazione,
                nome_originale=att['filename'],
                content_type=att['content_type'],
                dimensione=meta['size'],
                sha256=meta['sha256'],
            )
            all_obj.file.save(att['filename'], ContentFile(att['bytes']), save=True)

        connection, is_configured = self._build_smtp_connection(config_asd)
        if not is_configured:
            err_msg = (
                "Server email (SMTP) non configurato. "
                "Configura i parametri SMTP nella sezione 'Impostazioni > Email / SMTP'."
            )
            convocazione.stato_invio = StatoInvioConvocazione.ERRORE
            convocazione.errore_dettaglio = err_msg
            convocazione.save(update_fields=['stato_invio', 'errore_dettaglio'])
            logger.error(
                "[AUDIT CONVOCAZIONE ASSEMBLEA] ERRORE SMTP non configurato | id=%s | utente=%s | destinatari=%d",
                convocazione.id, convocazione.inviato_da_username, convocazione.destinatari_count
            )
            return convocazione, Response(
                {
                    'success': False,
                    'error': err_msg,
                    'convocazione': ConvocazioneAssembleaSerializer(convocazione).data,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            bcc_list = [d['email'] for d in con_email]
            from_header = formataddr((nome_mittente, email_mittente))
            msg = EmailMessage(
                subject=payload['oggetto_email'],
                body=payload['corpo_email'],
                from_email=from_header,
                to=[email_to],
                bcc=bcc_list,
                connection=connection,
                headers={'Message-ID': generated_message_id},
            )
            for att in attachments_data:
                msg.attach(att['filename'], att['bytes'], att['content_type'])

            msg.send(fail_silently=False)

            logger.info(
                "[AUDIT CONVOCAZIONE ASSEMBLEA] SUCCESSO | id=%s | msg_id=%s | tipo=%s | data=%s | utente=%s | to=%s | bcc_count=%d | allegati=%d",
                convocazione.id,
                generated_message_id,
                convocazione.tipo_assemblea,
                convocazione.data_assemblea,
                convocazione.inviato_da_username,
                email_to,
                len(bcc_list),
                len(attachments_data),
            )
            return convocazione, Response(
                {
                    'success': True,
                    'message': f"Convocazione inviata con successo a {len(bcc_list)} soci attivi in CCN/BCC.",
                    'convocazione': ConvocazioneAssembleaSerializer(convocazione).data,
                },
                status=status.HTTP_200_OK,
            )
        except Exception as exc:
            err_str = str(exc)
            convocazione.stato_invio = StatoInvioConvocazione.ERRORE
            convocazione.errore_dettaglio = err_str
            convocazione.save(update_fields=['stato_invio', 'errore_dettaglio'])
            logger.exception(
                "[AUDIT CONVOCAZIONE ASSEMBLEA] ERRORE INVIO | id=%s | msg_id=%s | utente=%s | errore=%s",
                convocazione.id,
                generated_message_id,
                convocazione.inviato_da_username,
                err_str,
            )
            return convocazione, Response(
                {
                    'success': False,
                    'error': f"Errore durante l'invio dell'email: {err_str}",
                    'convocazione': ConvocazioneAssembleaSerializer(convocazione).data,
                },
                status=status.HTTP_502_BAD_GATEWAY,
            )

    @action(detail=False, methods=['get'], url_path='destinatari-attivi')
    def destinatari_attivi(self, request):
        con_email, senza_email = self._get_soci_attivi_split()
        return Response({
            'totale_soci_attivi': len(con_email) + len(senza_email),
            'con_email_count': len(con_email),
            'senza_email_count': len(senza_email),
            'destinatari': con_email,
            'soci_senza_email': senza_email,
        })

    @action(detail=False, methods=['post'], url_path='invia')
    def invia(self, request):
        from django.core.validators import validate_email
        from django.core.exceptions import ValidationError as DjangoValidationError

        required_fields = {
            'titolo': 'Titolo assemblea',
            'data_assemblea': 'Data assemblea',
            'ora_prima_convocazione': 'Ora prima convocazione',
            'ora_seconda_convocazione': 'Ora seconda convocazione',
            'luogo': "Luogo dell'assemblea",
            'indirizzo_completo': 'Indirizzo completo',
            'ordine_del_giorno': 'Ordine del giorno',
            'email_mittente': 'Indirizzo email mittente',
            'nome_mittente': 'Nome mittente visualizzato',
            'oggetto_email': 'Oggetto email',
            'corpo_email': 'Corpo email',
        }
        missing = []
        cleaned = {}
        for key, label in required_fields.items():
            val = (request.data.get(key) or '').strip()
            if not val:
                missing.append(label)
            cleaned[key] = val

        if missing:
            return Response(
                {'success': False, 'error': f"Campi obbligatori mancanti: {', '.join(missing)}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        tipo = (request.data.get('tipo_assemblea') or TipoAssemblea.ORDINARIA).strip().upper()
        if tipo not in (TipoAssemblea.ORDINARIA, TipoAssemblea.STRAORDINARIA):
            return Response(
                {'success': False, 'error': 'Tipo assemblea non valido (usa ORDINARIA o STRAORDINARIA).'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Parse data_assemblea (supporta YYYY-MM-DD o DD/MM/YYYY)
        parsed_date = None
        for fmt in ('%Y-%m-%d', '%d/%m/%Y'):
            try:
                parsed_date = datetime.datetime.strptime(cleaned['data_assemblea'], fmt).date()
                break
            except ValueError:
                pass
        if not parsed_date:
            return Response(
                {'success': False, 'error': 'Formato data assemblea non valido (atteso YYYY-MM-DD o DD/MM/YYYY).'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            validate_email(cleaned['email_mittente'])
        except DjangoValidationError:
            return Response(
                {'success': False, 'error': 'Indirizzo email mittente non valido.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        email_to = (request.data.get('email_destinatario_to') or '').strip()
        if email_to:
            try:
                validate_email(email_to)
            except DjangoValidationError:
                return Response(
                    {'success': False, 'error': 'Indirizzo email tecnico (campo A) non valido.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        attachments_data = []
        for f in request.FILES.getlist('allegati'):
            raw = f.read()
            if raw:
                attachments_data.append({
                    'filename': f.name,
                    'bytes': raw,
                    'content_type': f.content_type or 'application/octet-stream',
                })

        payload = {
            'titolo': cleaned['titolo'],
            'tipo_assemblea': tipo,
            'data_assemblea': parsed_date,
            'ora_prima_convocazione': cleaned['ora_prima_convocazione'],
            'ora_seconda_convocazione': cleaned['ora_seconda_convocazione'],
            'luogo': cleaned['luogo'],
            'indirizzo_completo': cleaned['indirizzo_completo'],
            'ordine_del_giorno': cleaned['ordine_del_giorno'],
            'note_aggiuntive': (request.data.get('note_aggiuntive') or '').strip(),
            'email_mittente': cleaned['email_mittente'],
            'nome_mittente': cleaned['nome_mittente'],
            'email_destinatario_to': email_to,
            'oggetto_email': cleaned['oggetto_email'],
            'corpo_email': cleaned['corpo_email'],
        }

        _, response = self._send_and_persist(
            user=request.user,
            payload=payload,
            attachments_data=attachments_data,
        )
        return response

    @action(detail=True, methods=['post'], url_path='reinvia')
    def reinvia(self, request, pk=None):
        orig = self.get_object()
        attachments_data = []
        for all_obj in orig.allegati.all():
            try:
                with all_obj.file.open('rb') as fp:
                    attachments_data.append({
                        'filename': all_obj.nome_originale,
                        'bytes': fp.read(),
                        'content_type': all_obj.content_type or 'application/octet-stream',
                    })
            except Exception as e:
                logger.warning("Impossibile rileggere allegato %s per reinvio convocazione %s: %s", all_obj.id, orig.id, e)

        payload = {
            'titolo': orig.titolo,
            'tipo_assemblea': orig.tipo_assemblea,
            'data_assemblea': orig.data_assemblea,
            'ora_prima_convocazione': orig.ora_prima_convocazione,
            'ora_seconda_convocazione': orig.ora_seconda_convocazione,
            'luogo': orig.luogo,
            'indirizzo_completo': orig.indirizzo_completo,
            'ordine_del_giorno': orig.ordine_del_giorno,
            'note_aggiuntive': orig.note_aggiuntive,
            'email_mittente': orig.email_mittente,
            'nome_mittente': orig.nome_mittente,
            'email_destinatario_to': orig.email_destinatario_to,
            'oggetto_email': orig.oggetto_email,
            'corpo_email': orig.corpo_email,
        }

        _, response = self._send_and_persist(
            user=request.user,
            payload=payload,
            attachments_data=attachments_data,
            convocazione_originale=orig,
        )
        return response

    @action(detail=False, methods=['get'], url_path=r'allegato/(?P<allegato_id>[^/.]+)')
    def scarica_allegato(self, request, allegato_id=None):
        try:
            all_obj = ConvocazioneAllegato.objects.get(pk=allegato_id)
        except ConvocazioneAllegato.DoesNotExist:
            raise Http404("Allegato non trovato")
        resp = FileResponse(
            all_obj.file.open('rb'),
            content_type=all_obj.content_type or 'application/octet-stream',
        )
        resp['Content-Disposition'] = f'attachment; filename="{all_obj.nome_originale}"'
        return resp

    @action(detail=False, methods=['get', 'post'], url_path='smtp-config')
    def smtp_config(self, request):
        from django.conf import settings
        config_asd = ConfigurazioneASD.get_instance()
        if request.method == 'GET':
            return Response({
                'smtp_host': config_asd.smtp_host or getattr(settings, 'EMAIL_HOST', ''),
                'smtp_port': config_asd.smtp_port or getattr(settings, 'EMAIL_PORT', 587),
                'smtp_username': config_asd.smtp_username or getattr(settings, 'EMAIL_HOST_USER', ''),
                'smtp_password_configured': bool(config_asd.smtp_password or getattr(settings, 'EMAIL_HOST_PASSWORD', '')),
                'smtp_use_tls': config_asd.smtp_use_tls,
                'smtp_use_ssl': config_asd.smtp_use_ssl,
                'email_tecnica_destinatario': config_asd.email_tecnica_destinatario,
                'email_mittente_default': config_asd.email or config_asd.smtp_username or getattr(settings, 'DEFAULT_FROM_EMAIL', ''),
                'nome_mittente_default': config_asd.nome or 'TantoTango ASD',
            })

        config_asd.smtp_host = (request.data.get('smtp_host') or '').strip()
        try:
            config_asd.smtp_port = int(request.data.get('smtp_port') or 587)
        except (ValueError, TypeError):
            config_asd.smtp_port = 587
        config_asd.smtp_username = (request.data.get('smtp_username') or '').strip()
        new_pwd = request.data.get('smtp_password')
        if new_pwd is not None and str(new_pwd).strip() != '':
            config_asd.smtp_password = str(new_pwd)
        config_asd.smtp_use_tls = str(request.data.get('smtp_use_tls', True)).lower() in ('1', 'true', 'yes')
        config_asd.smtp_use_ssl = str(request.data.get('smtp_use_ssl', False)).lower() in ('1', 'true', 'yes')
        config_asd.email_tecnica_destinatario = (request.data.get('email_tecnica_destinatario') or '').strip()
        config_asd.save()
        logger.info("[AUDIT CONVOCAZIONE ASSEMBLEA] Aggiornata configurazione SMTP da utente=%s", request.user.username)
        return Response({
            'success': True,
            'message': 'Configurazione SMTP salvata con successo.',
            'smtp_password_configured': bool(config_asd.smtp_password),
        })



