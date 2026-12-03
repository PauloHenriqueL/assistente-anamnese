"""Régua de qualidade: escreve o laudo de casos fictícios com a IA de verdade e mede o resultado.

Rode antes e depois de mexer em prompt ou modelo e compare os relatórios. Nada fica no banco:
tudo roda numa transação desfeita no fim. Gasta IA (umas 30 chamadas por caso).
"""

import json
import os
from collections import defaultdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Sum

from laudos import secoes, servico
from laudos.models import ChamadaIA, Laudo, Mensagem

CASOS = Path(__file__).resolve().parents[2] / "seeds" / "regua.json"


class Command(BaseCommand):
    help = "Escreve o laudo dos casos fictícios de laudos/seeds/regua.json com a IA e grava um relatório para comparar versões."

    def add_arguments(self, parser):
        parser.add_argument("--caso", action="append", help="Id do caso; pode repetir. Padrão: todos.")
        parser.add_argument("--secao", action="append", help="Seção; pode repetir. Padrão: todas.")
        parser.add_argument("--saida", default="regua.md")

    def handle(self, *args, caso, secao, saida, **opcoes):
        casos = json.loads(CASOS.read_text(encoding="utf-8"))["casos"]
        if caso:
            casos = [c for c in casos if c["id"] in caso]
        chaves = secao or secoes.CHAVES
        if not casos or any(c not in secoes.CHAVES for c in chaves):
            raise CommandError("Caso ou seção inexistente.")
        linhas, textos, totais = [], [], defaultdict(lambda: defaultdict(float))
        with transaction.atomic():
            for c in casos:
                laudo = Laudo.objects.create(paciente=c["paciente"], anamnese=c["anamnese"])
                for chave in chaves:
                    self.stdout.write(f"{c['id']} · {chave}")
                    resposta = servico.processar_mensagem(laudo, c["mensagens"].get(chave, ""), chave)
                    linha = self._medir(laudo, chave, resposta)
                    linhas.append((c["id"], chave, linha))
                    for k, v in linha.items():
                        if isinstance(v, (int, float)):
                            totais[chave][k] += v
                    textos.append(f"### {c['id']} · {chave}\n\n{laudo.texto_secao(chave) or '(sem blocos)'}"
                                  + (f"\n\nIA: {resposta.texto}" if resposta.texto else "")
                                  + (f"\n\nERRO: {resposta.erro}" if resposta.erro else ""))
            transaction.set_rollback(True)
        Path(saida).write_text(self._relatorio(linhas, totais, textos), encoding="utf-8")
        self.stdout.write(self.style.SUCCESS(f"Relatório em {saida}."))

    def _medir(self, laudo, chave, resposta):
        versoes = [v for m in Mensagem.objects.filter(id=resposta.id) for v in m.versoes.all()]
        uso = ChamadaIA.objects.filter(laudo=laudo, secao=chave).aggregate(
            entrada=Sum("tokens_entrada"), saida=Sum("tokens_saida"), segundos=Sum("segundos")
        )
        return {
            "blocos": len(versoes), "palavras": sum(v.palavras for v in versoes),
            "faltou": sum(len(v.faltou) for v in versoes), "sem_apoio": sum(len(v.sem_apoio) for v in versoes),
            "escrita": sum(len(v.estilo) for v in versoes), "erro": 1 if resposta.erro else 0,
            "chamadas": ChamadaIA.objects.filter(laudo=laudo, secao=chave).count(),
            "tokens_entrada": uso["entrada"] or 0, "tokens_saida": uso["saida"] or 0, "segundos": round(uso["segundos"] or 0),
        }

    def _relatorio(self, linhas, totais, textos):
        campos = ["blocos", "palavras", "faltou", "sem_apoio", "escrita", "erro", "chamadas", "tokens_entrada", "tokens_saida", "segundos"]

        def tabela(primeiras, corpo):
            return "\n".join(["| " + " | ".join(primeiras + campos) + " |", "|" + "---|" * (len(primeiras) + len(campos))] + corpo)

        casos_por_secao = defaultdict(int)
        for _, chave, _ in linhas:
            casos_por_secao[chave] += 1
        cabecalho = (
            f"Modelos: escrita {settings.OPENAI_MODEL} ({settings.OPENAI_RACIOCINIO or 'sem raciocínio'}), "
            f"conferência {settings.OPENAI_MODEL_VERIFICACAO} ({settings.OPENAI_RACIOCINIO_VERIFICACAO or 'sem raciocínio'}) · "
            f"exemplos {settings.EXEMPLOS_CONFIG} · versão {os.environ.get('RENDER_GIT_COMMIT', 'local')[:12]}"
        )
        return "\n\n".join([
            "# Régua de qualidade", cabecalho,
            "Avisos que sobraram depois da reescrita (faltou, sem_apoio, escrita): quanto menos, melhor. Leia também os textos no fim.",
            "## Por seção (soma dos casos)",
            tabela(["seção", "casos"], [
                f"| {chave} | {casos_por_secao[chave]} | " + " | ".join(str(round(t[k])) for k in campos) + " |"
                for chave, t in totais.items()
            ]),
            "## Por caso",
            tabela(["caso", "seção"], [f"| {caso} | {chave} | " + " | ".join(str(m[k]) for k in campos) + " |" for caso, chave, m in linhas]),
            "## Textos", *textos,
        ]) + "\n"
