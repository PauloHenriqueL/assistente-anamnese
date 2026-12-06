from django.db import migrations


def usar_propostas(apps, schema_editor):
    """Com uma gestora só, a regra não espera aprovação: as que ficaram paradas como proposta passam a valer."""
    apps.get_model("laudos", "RegraAprendida").objects.filter(estado="proposta").update(estado="ativa")


class Migration(migrations.Migration):
    dependencies = (("laudos", "0013_aprendido_na_resposta"),)
    operations = (migrations.RunPython(usar_propostas, migrations.RunPython.noop),)
