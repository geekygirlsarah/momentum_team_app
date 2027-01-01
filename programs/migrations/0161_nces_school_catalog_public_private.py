from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("applications", "0036_add_nces_school_fields"),
        ("programs", "0160_add_nces_school_fields"),
    ]

    operations = [
        migrations.RenameField(
            model_name="ncesschool",
            old_name="ncessch",
            new_name="catalog_id",
        ),
        migrations.AlterField(
            model_name="ncesschool",
            name="catalog_id",
            field=models.CharField(
                editable=False,
                help_text="Public NCESSCH or a PPIN-prefixed private-school key.",
                max_length=12,
                primary_key=True,
                serialize=False,
            ),
        ),
        migrations.AddField(
            model_name="ncesschool",
            name="ncessch",
            field=models.CharField(
                blank=True,
                help_text="NCES school ID (NCESSCH). Kept as text to preserve leading zeroes.",
                max_length=12,
                null=True,
                unique=True,
                verbose_name="NCESSCH",
            ),
        ),
        migrations.AddField(
            model_name="ncesschool",
            name="ppin",
            field=models.CharField(
                blank=True,
                help_text="NCES private-school identifier, stored as text.",
                max_length=8,
                null=True,
                unique=True,
                verbose_name="PPIN",
            ),
        ),
        migrations.AddField(
            model_name="ncesschool",
            name="school_type",
            field=models.CharField(
                choices=[("public", "Public"), ("private", "Private")],
                db_index=True,
                default="public",
                max_length=7,
            ),
        ),
        migrations.AlterField(
            model_name="ncesschool",
            name="lea_id",
            field=models.CharField(
                blank=True,
                db_index=True,
                default="",
                help_text="NCES district/local education agency ID. Kept as text; not a district name.",
                max_length=7,
                verbose_name="LEAID",
            ),
        ),
        migrations.AddField(
            model_name="ncesschool",
            name="op_state_fips",
            field=models.CharField(
                blank=True,
                default="",
                help_text="NCES operational state FIPS code (public-school source field).",
                max_length=2,
                verbose_name="OPSTFIPS",
            ),
        ),
        migrations.AlterModelOptions(
            name="ncesschool",
            options={
                "ordering": ["name", "state", "city", "catalog_id"],
                "verbose_name": "NCES school",
                "verbose_name_plural": "NCES schools",
            },
        ),
    ]
