from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from catalogo.coleta import executar_coleta_shopee
from catalogo.conectores.mercado_livre import ErroColeta
from catalogo.models import CanalDestino, Plataforma


class Command(BaseCommand):
    help = "Garimpa ofertas elegíveis na Shopee Open API e emite links curtos s.shopee.com.br por canal."

    def add_arguments(self, parser):
        parser.add_argument(
            "--coleta-id",
            required=True,
            help="Identificador único desta coleta (ex.: shopee-casa-01).",
        )
        parser.add_argument(
            "--termo",
            default="",
            help="Palavra-chave opcional para filtrar ofertas (ex.: cozinha, fone bluetooth).",
        )
        parser.add_argument(
            "--categoria",
            default="",
            help="Nome da categoria para classificar as ofertas no catálogo (ex.: Casa e cozinha).",
        )
        parser.add_argument("--categoria-shopee-id", type=int, help="ID oficial da categoria na Shopee.")
        parser.add_argument("--desconto-minimo", type=int, help="Desconto mínimo na loja em porcentagem.")
        parser.add_argument("--vendas-minimas", type=int, help="Mínimo de vendas informadas pela Shopee.")
        parser.add_argument("--avaliacao-minima", help="Avaliação mínima até 5.")
        parser.add_argument(
            "--ordenacao",
            type=int,
            choices=[1, 2, 4, 5, 6],
            default=2,
            help="1=Relevância, 2=Mais vendidos (padrão), 4=Menor preço, 5=Maior comissão, 6=Maior pontuação.",
        )
        parser.add_argument(
            "--limite",
            type=int,
            default=10,
            help="Quantidade de ofertas a consultar (1 a 50, padrão 10).",
        )
        parser.add_argument(
            "--preco-maximo",
            type=str,
            default=None,
            help="Teto opcional de preço em reais (ex.: 100.00).",
        )
        parser.add_argument(
            "--comissao-minima",
            type=str,
            default=None,
            help="Taxa mínima de comissão em porcentagem (ex.: 8.0).",
        )
        parser.add_argument(
            "--canal",
            type=int,
            action="append",
            default=[],
            help="ID de canal(is) para já emitir e vincular o link curto s.shopee.com.br com Sub_id.",
        )
        parser.add_argument(
            "--simular",
            action="store_true",
            help="Consulta a API e valida os itens sem gravar no banco.",
        )

    def _converter_decimal(self, texto: str | None, nome: str) -> Decimal | None:
        if texto is None or not str(texto).strip():
            return None
        try:
            val = Decimal(str(texto).strip().replace(",", "."))
            if not val.is_finite() or val <= 0:
                raise InvalidOperation
            return val
        except InvalidOperation:
            raise CommandError(f"Valor inválido em {nome}: {texto}") from None

    def handle(self, *args, **opcoes):
        preco_max = self._converter_decimal(opcoes["preco_maximo"], "--preco-maximo")
        comissao_min = self._converter_decimal(opcoes["comissao_minima"], "--comissao-minima")

        canais = []
        if opcoes["canal"]:
            canais = list(
                CanalDestino.objects.filter(
                    pk__in=opcoes["canal"],
                    ativo=True,
                    aceita_shopee=True,
                ).order_by("pk")
            )

        try:
            resultado = executar_coleta_shopee(
                coleta_id=opcoes["coleta_id"],
                keyword=opcoes["termo"],
                categoria_destino=opcoes["categoria"],
                categoria_shopee_id=opcoes["categoria_shopee_id"],
                desconto_minimo_percentual=opcoes["desconto_minimo"],
                vendas_minimas=opcoes["vendas_minimas"],
                avaliacao_minima=self._converter_decimal(opcoes["avaliacao_minima"], "--avaliacao-minima"),
                considerar_cupom_no_preco_maximo=True,
                sort_type=opcoes["ordenacao"],
                limite=opcoes["limite"],
                preco_maximo=preco_max,
                comissao_minima_pct=comissao_min,
                canais_para_link=canais,
                simular=opcoes["simular"],
            )
        except (ErroColeta, ValidationError) as erro:
            motivo = " ".join(erro.messages) if isinstance(erro, ValidationError) else str(erro)
            raise CommandError(motivo) from None

        if resultado.reutilizada:
            rotulo = "Execução já concluída (sem nova consulta)"
        elif opcoes["simular"]:
            rotulo = "Simulação Shopee (sem gravação)"
        else:
            rotulo = "Coleta Shopee concluída"

        self.stdout.write(
            f"{rotulo}. Novas: {resultado.novas}. Existentes: {resultado.existentes}. "
            f"Links gerados: {resultado.links_gerados}. Descartes: {len(resultado.ignorados)}."
        )
        for motivo in resultado.ignorados:
            self.stdout.write(f"  - {motivo}")
