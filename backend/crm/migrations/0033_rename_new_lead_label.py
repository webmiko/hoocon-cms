"""Rename the seeded «Новый лид» queue mark to «Новая заявка» in existing databases."""

from django.db import migrations


def rename_forward(apps, schema_editor):
    WorkLabel = apps.get_model("crm", "WorkLabel")
    WorkLabel.objects.filter(code="new_lead", name="Новый лид").update(name="Новая заявка")


def rename_backward(apps, schema_editor):
    WorkLabel = apps.get_model("crm", "WorkLabel")
    WorkLabel.objects.filter(code="new_lead", name="Новая заявка").update(name="Новый лид")


class Migration(migrations.Migration):
    dependencies = [
        ("crm", "0032_alter_plannedtouch_lead"),
    ]

    operations = [
        migrations.RunPython(rename_forward, rename_backward),
    ]
