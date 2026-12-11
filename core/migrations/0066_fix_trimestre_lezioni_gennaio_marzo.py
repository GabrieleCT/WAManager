import re
from django.db import migrations


def _trimestre_da_mese(month):
    if month in (9, 10, 11, 12):
        return '1° Trimestre'
    if month in (1, 2, 3):
        return '2° Trimestre'
    if month in (4, 5, 6):
        return '3° Trimestre'
    return '4° Trimestre'


def _estrai_trimestre_titolo(titolo):
    if not titolo:
        return None
    titolo_lower = titolo.lower()
    m = re.search(r'(\d+)\s*[°ª\xb0]?\s*trimestre', titolo, re.IGNORECASE)
    if m:
        return f"{m.group(1)}° Trimestre"
    if 'primo trimestre' in titolo_lower:
        return '1° Trimestre'
    if 'secondo trimestre' in titolo_lower:
        return '2° Trimestre'
    if 'terzo trimestre' in titolo_lower:
        return '3° Trimestre'
    if 'quarto trimestre' in titolo_lower:
        return '4° Trimestre'
    return None


def separa_trimestri_sovrapposti(apps, schema_editor):
    Corso = apps.get_model('core', 'Corso')
    Lezione = apps.get_model('core', 'Lezione')

    for corso in Corso.objects.all():
        lezioni = list(Lezione.objects.filter(corso=corso).order_by('data', 'id'))
        if not lezioni:
            continue

        # Verifica se nel corso ci sono lezioni di Set-Dic in 1° Trimestre
        has_t1_autunno = any(
            l.data.month in (9, 10, 11, 12)
            and (_estrai_trimestre_titolo(l.titolo) in (None, '1° Trimestre'))
            for l in lezioni
        )

        changed = False
        if has_t1_autunno:
            for l in lezioni:
                t_tit = _estrai_trimestre_titolo(l.titolo)
                if t_tit == '1° Trimestre' and l.data.month in (1, 2, 3, 4, 5, 6):
                    nuovo_trim = _trimestre_da_mese(l.data.month)
                    l.titolo = f"1/1 - {nuovo_trim}"
                    changed = True

        if changed:
            Lezione.objects.bulk_update(lezioni, ['titolo'])

        # Rinumera sempre tutti i gruppi del corso
        groups = {}
        for l in lezioni:
            trim = _estrai_trimestre_titolo(l.titolo) or _trimestre_da_mese(l.data.month)
            groups.setdefault(trim, []).append(l)

        to_update = []
        for trim, lista_lezioni in groups.items():
            total = len(lista_lezioni)
            for idx, lez in enumerate(lista_lezioni, start=1):
                nuovo_titolo = f"{idx}/{total} - {trim}"
                if lez.titolo != nuovo_titolo:
                    lez.titolo = nuovo_titolo
                    to_update.append(lez)

        if to_update:
            Lezione.objects.bulk_update(to_update, ['titolo'])


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0065_configurazioneasd_email_tecnica_destinatario_and_more'),
    ]

    operations = [
        migrations.RunPython(separa_trimestri_sovrapposti, migrations.RunPython.noop),
    ]
