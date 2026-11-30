import django.core.validators
import django.db.models.deletion
from decimal import Decimal
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
    ]

    operations = [
        migrations.CreateModel(
            name='BuscaSalva',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('nome', models.CharField(max_length=160, unique=True)),
                ('plataforma', models.CharField(blank=True, choices=[('mercado_livre', 'Mercado Livre'), ('shopee', 'Shopee')], max_length=20)),
                ('categoria', models.CharField(blank=True, max_length=160)),
                ('termo', models.CharField(blank=True, max_length=160, verbose_name='termo no título')),
                ('preco_maximo', models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True, validators=[django.core.validators.MinValueValidator(Decimal('0.01'))], verbose_name='preço máximo (R$)')),
                ('posicao_maxima', models.PositiveIntegerField(blank=True, null=True, validators=[django.core.validators.MinValueValidator(1)], verbose_name='posição máxima')),
                ('subida_minima', models.PositiveIntegerField(blank=True, null=True, validators=[django.core.validators.MinValueValidator(1)], verbose_name='subida mínima em posições')),
                ('apenas_disponiveis', models.BooleanField(default=True, verbose_name='apenas disponíveis')),
                ('apenas_elegiveis', models.BooleanField(default=False, verbose_name='apenas elegíveis para comissão')),
            ],
            options={
                'verbose_name': 'busca salva',
                'verbose_name_plural': 'buscas salvas',
            },
        ),
        migrations.CreateModel(
            name='Oferta',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('plataforma', models.CharField(choices=[('mercado_livre', 'Mercado Livre'), ('shopee', 'Shopee')], max_length=20)),
                ('anuncio_id', models.CharField(max_length=120, verbose_name='ID do anúncio')),
                ('vendedor_id', models.CharField(max_length=120, verbose_name='ID do vendedor')),
                ('variante', models.CharField(max_length=160)),
                ('titulo', models.CharField(max_length=300, verbose_name='título')),
                ('categoria', models.CharField(max_length=160)),
                ('url', models.URLField(max_length=2048, verbose_name='URL original do produto')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('plataforma', 'anuncio_id', 'vendedor_id', 'variante'), name='oferta_identidade_unica')],
            },
        ),
        migrations.CreateModel(
            name='Observacao',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('observado_em', models.DateTimeField(verbose_name='observado em')),
                ('preco', models.DecimalField(decimal_places=2, max_digits=12, validators=[django.core.validators.MinValueValidator(Decimal('0.01'))], verbose_name='preço (R$)')),
                ('disponivel', models.BooleanField(verbose_name='disponível')),
                ('titulo', models.CharField(max_length=300, verbose_name='título observado')),
                ('categoria', models.CharField(max_length=160, verbose_name='categoria observada')),
                ('url', models.URLField(max_length=2048, verbose_name='URL observada')),
                ('posicao', models.PositiveIntegerField(blank=True, null=True, validators=[django.core.validators.MinValueValidator(1)], verbose_name='posição no ranking')),
                ('elegivel', models.BooleanField(blank=True, null=True, verbose_name='elegível para comissão')),
                ('oferta', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='observacoes', to='catalogo.oferta')),
            ],
            options={
                'verbose_name': 'observação',
                'verbose_name_plural': 'observações',
                'ordering': ['-observado_em'],
                'constraints': [models.UniqueConstraint(fields=('oferta', 'observado_em'), name='oferta_instante_unico'), models.CheckConstraint(condition=models.Q(('preco__gt', 0)), name='observacao_preco_positivo'), models.CheckConstraint(condition=models.Q(('posicao__isnull', True), ('posicao__gte', 1), _connector='OR'), name='observacao_posicao_valida')],
            },
        ),
    ]
