import json

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from catalogo.conectores.shopee import (
    ErroShopee,
    buscar_ofertas_shopee,
    criar_transporte_shopee,
    obter_credenciais_shopee,
)


class Command(BaseCommand):
    help = "Diagnostica a consulta de produtos da Shopee com requisições somente de leitura."

    def add_arguments(self, parser):
        parser.add_argument("--termo", required=True)
        parser.add_argument("--limite", type=int, default=3, choices=range(1, 51))

    def handle(self, *args, **opcoes):
        termo = opcoes["termo"].strip()
        if not termo:
            raise CommandError("Informe um termo de busca.")
        limite = opcoes["limite"]
        app_id, secret = obter_credenciais_shopee()
        try:
            consultar = criar_transporte_shopee(app_id=app_id, secret=secret)
            buscar_ofertas_shopee(
                observado_em=timezone.now(),
                keyword=termo,
                limite=limite,
                transporte=consultar,
            )
        except ErroShopee as erro:
            if erro.codigo != "10000":
                raise CommandError(str(erro)) from None
            self.stdout.write("Consulta completa: erro 10000 após duas tentativas.")
        else:
            self.stdout.write("Consulta completa: OK.")
            return

        filtro = f"keyword: {json.dumps(termo, ensure_ascii=False)}, listType: 0, limit: {limite}, page: 1"
        sondagens = (
            ("Produtos, apenas itemId", "productOfferV2", f"{filtro}, sortType: 2", "itemId"),
            ("Produtos, ordenação padrão", "productOfferV2", filtro, "itemId"),
            ("Produtos, sem palavra-chave", "productOfferV2", f"listType: 0, limit: {limite}, page: 1", "itemId"),
            ("Campanhas Shopee", "shopeeOfferV2", "page: 1, limit: 1", "offerName"),
        )
        for rotulo, operacao, parametros, campo in sondagens:
            query = f"{{ {operacao}({parametros}) {{ nodes {{ {campo} }} }} }}"
            try:
                resposta = consultar(query)
            except ErroShopee as erro:
                if erro.codigo in {"10020", "10030", "10031", "10032", "10033", "10034", "10035"}:
                    raise CommandError(f"{rotulo}: erro {erro.codigo}.") from None
                detalhe = f"erro {erro.codigo}" if erro.codigo else "falha no transporte ou na resposta"
                self.stdout.write(f"{rotulo}: {detalhe}.")
                continue

            bloco = (resposta.get("data") or {}).get(operacao)
            nodos = bloco.get("nodes") if isinstance(bloco, dict) else None
            if isinstance(nodos, list):
                self.stdout.write(f"{rotulo}: OK, {len(nodos)} retorno(s).")
                if nodos:
                    break
            else:
                self.stdout.write(f"{rotulo}: resposta sem lista de resultados.")
