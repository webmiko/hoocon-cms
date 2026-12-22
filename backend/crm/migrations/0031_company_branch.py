"""Branches inside a company card, and the person's link to a branch."""

from __future__ import annotations

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Add CompanyBranch and Client.branch."""

    dependencies = [
        ("crm", "0030_backfill_company_refs"),
    ]

    operations = [
        migrations.CreateModel(
            name="CompanyBranch",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=200, verbose_name="название")),
                ("inn", models.CharField(blank=True, db_index=True, default="", max_length=12, verbose_name="ИНН")),
                (
                    "legal_address",
                    models.CharField(blank=True, default="", max_length=400, verbose_name="юридический адрес"),
                ),
                ("phone", models.CharField(blank=True, default="", max_length=300, verbose_name="телефон")),
                ("email", models.CharField(blank=True, default="", max_length=300, verbose_name="эл. почта")),
                ("city", models.CharField(blank=True, default="", max_length=80, verbose_name="город")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="обновлено")),
                (
                    "company",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="branches",
                        to="crm.company",
                        verbose_name="компания",
                    ),
                ),
            ],
            options={
                "verbose_name": "филиал",
                "verbose_name_plural": "филиалы",
                "ordering": ("name", "pk"),
            },
        ),
        migrations.AddConstraint(
            model_name="companybranch",
            constraint=models.UniqueConstraint(
                fields=("company", "name"),
                name="crm_companybranch_company_name",
            ),
        ),
        migrations.AddField(
            model_name="client",
            name="branch",
            field=models.ForeignKey(
                blank=True,
                help_text="Если человек работает в филиале, КП и кабинет берут ИНН и адрес филиала.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="clients",
                to="crm.companybranch",
                verbose_name="филиал",
            ),
        ),
    ]
