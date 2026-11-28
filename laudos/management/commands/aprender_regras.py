from django.core.management.base import BaseCommand

from laudos import aprendizado


class Command(BaseCommand):
    help = (
        "Procura regras de escrita nas avaliações de gestores que a IA ainda não analisou: as anteriores a esta "
        "função e as que falharam. As regras ficam como propostas, para o gestor revisar em Avaliações."
    )

    def add_arguments(self, parser):
        parser.add_argument("--limite", type=int, default=30, help="Quantas avaliações analisar nesta rodada, das mais novas para as mais antigas.")

    def handle(self, *args, limite, **opcoes):
        avaliacoes = list(aprendizado.pendentes()[:limite])
        propostas = sum(1 for avaliacao in avaliacoes if aprendizado.analisar(avaliacao))
        self.stdout.write(self.style.SUCCESS(
            f"{len(avaliacoes)} avaliações analisadas, {propostas} regras propostas. Faltam {aprendizado.pendentes().count()}."
        ))
