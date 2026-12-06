"""Regras de escrita aprendidas com as correções dos gestores.

Cada "Não gostei" de gestor num texto da IA que traga um comentário ou uma edição
é mostrado a uma chamada de IA, que devolve a preferência de escrita por trás da
correção, ou nada. A regra já nasce em uso: a gestora não precisa aprovar nada.
Ela vê o que foi aprendido na própria seção e em Avaliações, onde pode corrigir o
texto, mudar o alcance ou parar de usar. Os reforços de `exemplos.py` continuam como estavam: contam
os motivos marcados em todo "Não gostei", inclusive nos que viraram regra.
"""

import logging
import threading
from datetime import timedelta

from django.conf import settings
from django.db import connections
from django.db.models import Q
from django.utils import timezone

from . import conferencia, exemplos, gemini, papeis, secoes
from .models import Avaliacao, RegraAprendida, Versao

logger = logging.getLogger(__name__)

# Regras em uso que entram num prompt, das mais novas para as mais antigas.
MAXIMO_NO_PROMPT = 20
# Regras já existentes mostradas à IA, para ela não repetir o que foi proposto, aprovado ou descartado.
MAXIMO_CONHECIDAS = 40
# A cada gatilho, a análise também retoma o que ficou pendente há pouco (servidor reiniciado, IA fora do ar).
JANELA_DE_RETOMADA = timedelta(days=7)
MAXIMO_POR_GATILHO = 5
_uma_por_vez = threading.Lock()

INSTRUCAO = """
Você observa as correções que uma neuropsicóloga faz nos textos que uma IA escreve para os laudos dela. A partir de uma correção, você escreve a regra de escrita que a IA precisa seguir para ela não ter de corrigir a mesma coisa de novo.

Você recebe a seção do laudo e o tipo de bloco, o texto que a IA escreveu, o texto como ela reescreveu (quando ela editou), os motivos que ela marcou, o comentário dela e as regras que já existem.

Escreva uma única regra, numa frase curta e direta, no imperativo. A regra precisa:
- valer para outros pacientes. Ela descreve o padrão de escrita que a correção revela (palavras, tom, ordem, tamanho, estrutura, o que entra e o que fica de fora), e não o conteúdo deste bloco: fale em fatos do mesmo assunto, e não no horário de dormir ou no café que aparecem no texto. Nunca cite nome, idade, diagnóstico ou fato do caso.
- ser concreta o bastante para mudar o próximo texto. Quando ela troca palavras ou expressões, cite as trocas, como em escreva a mãe, e não genitora. Quando ela muda a estrutura, diga a estrutura, como em junte numa frase só os fatos do mesmo assunto ou não feche o parágrafo com frase de resumo. Regra vaga, como escreva com mais clareza, não serve.
- dizer o que fazer, e não só o que evitar, sempre que der.

Devolva regra vazia quando:
- a correção só acerta um fato do caso, acrescenta uma informação que faltou ou tira algo que não estava nas anotações. As regras fixas já cobrem isso.
- a mudança é pequena demais ou ambígua demais para revelar uma preferência.
- uma regra que já existe diz a mesma coisa, esteja ela em uso, para revisar ou descartada. Regra descartada é algo que ela não quer: não proponha de novo.

alcance: tema, só quando a regra trata de algo próprio deste tipo de bloco. secao, quando vale para a seção inteira; na dúvida entre os dois, secao. laudo, quando trata do jeito de escrever em qualquer seção, como a escolha de palavras.
justificativa: uma frase para ela, dizendo o que você viu na correção, sem dados do paciente.
"""


def pendentes():
    """"Não gostei" de gestor em texto da IA que a análise ainda não olhou, do mais novo para o mais antigo."""
    return (
        Avaliacao.objects.filter(
            tipo=Avaliacao.DESLIKE, analisada_em=None, autor__in=papeis.gestores(),
            versao__origem__in=exemplos.ORIGENS_DA_IA,
        )
        .select_related("versao__paragrafo", "autor")
        .order_by("-criado_em", "-id")
    )


def _reescrita(avaliacao):
    """A edição do mesmo gestor que substituiu o texto avaliado, se houve."""
    versao = avaliacao.versao
    return versao.paragrafo.versoes.filter(
        origem=Versao.EDICAO, numero=versao.numero + 1, autor=avaliacao.autor
    ).first()


def _ensina(avaliacao, reescrita):
    """Só há o que aprender quando ela disse o que quer: num comentário ou reescrevendo de verdade."""
    if avaliacao.comentario.strip():
        return True
    return bool(reescrita) and exemplos.mudou(avaliacao.versao.texto, reescrita.texto)


def _conteudo(avaliacao, reescrita):
    paragrafo = avaliacao.versao.paragrafo
    secao = secoes.secao(paragrafo.secao)
    rotulos = dict(Avaliacao.MOTIVOS)
    partes = [
        f"# Seção: {secao.titulo}\n# Tipo de bloco: {paragrafo.rotulo}",
        f"# Texto da IA\n{avaliacao.versao.texto}",
        "# Como ela reescreveu\n" + (reescrita.texto if reescrita else "Ela não reescreveu."),
        "# Motivos que ela marcou\n" + (", ".join(rotulos.get(m, m) for m in avaliacao.motivos) or "Nenhum."),
        "# Comentário dela\n" + (avaliacao.comentario.strip() or "Nenhum."),
    ]
    conhecidas = RegraAprendida.objects.filter(Q(alcance=RegraAprendida.LAUDO) | Q(secao=secao.chave))[:MAXIMO_CONHECIDAS]
    if conhecidas:
        partes.append(
            "# Regras que já existem\n"
            + "\n".join(f"- ({r.get_estado_display().lower()}) {r.texto}" for r in conhecidas)
        )
    return "\n\n".join(partes)


def analisar(avaliacao):
    """Propõe, se houver, a regra que esta avaliação revela. Devolve a regra criada ou None.

    Se a IA falhar, a avaliação continua pendente e o comando aprender_regras tenta de novo.
    """
    reescrita = _reescrita(avaliacao)
    regra = None
    if _ensina(avaliacao, reescrita):
        paragrafo = avaliacao.versao.paragrafo
        proposta = gemini.propor_regra(INSTRUCAO, _conteudo(avaliacao, reescrita), paragrafo.secao, paragrafo.laudo_id)
        # Sem aspas, como o resto do prompt: a regra vai para a IA que escreve o laudo, onde aspas são proibidas.
        texto = conferencia.tirar_aspas(proposta.regra)
        if texto:
            regra = RegraAprendida.objects.create(
                secao=paragrafo.secao, tema=paragrafo.tema, alcance=proposta.alcance,
                texto=texto, justificativa=proposta.justificativa.strip(), origem=avaliacao,
                estado=RegraAprendida.ATIVA,
            )
    avaliacao.analisada_em = timezone.now()
    avaliacao.save(update_fields=["analisada_em"])
    return regra


def _tentar():
    """Analisa as pendentes recentes, uma passada por vez. A edição ou o "Não gostei" já foi salvo:
    uma falha da IA aqui só deixa a avaliação pendente para o próximo gatilho ou para o comando."""
    with _uma_por_vez:
        try:
            recentes = pendentes().filter(criado_em__gte=timezone.now() - JANELA_DE_RETOMADA)
            for avaliacao in recentes[:MAXIMO_POR_GATILHO]:
                analisar(avaliacao)
        except Exception:
            logger.exception("Falha ao procurar regras nas avaliações pendentes")


def _em_thread():
    try:
        _tentar()
    finally:
        connections.close_all()  # a thread abre conexões próprias com o banco


def agendar():
    """Procura as regras sem segurar a tela: numa thread, como a geração, ou na hora quando não há segundo plano."""
    if settings.IA_EM_SEGUNDO_PLANO:
        threading.Thread(target=_em_thread, daemon=True).start()
    else:
        _tentar()


def em_uso(secao, temas_presentes=None):
    """Regras em uso que valem para a seção: as do laudo todo, as da seção e as dos blocos presentes."""
    do_tema = Q(alcance=RegraAprendida.TEMA, secao=secao.chave)
    if temas_presentes:
        do_tema &= Q(tema__in=temas_presentes)
    return list(RegraAprendida.objects.filter(
        Q(alcance=RegraAprendida.LAUDO) | Q(alcance=RegraAprendida.SECAO, secao=secao.chave) | do_tema,
        estado=RegraAprendida.ATIVA,
    )[:MAXIMO_NO_PROMPT])


def linhas_do_prompt(regras):
    return "\n".join(
        f"- Nos blocos de {r.rotulo_do_tema}: {r.texto}" if r.alcance == RegraAprendida.TEMA else f"- {r.texto}"
        for r in regras
    )


def recentes(secao):
    """Regras aprendidas na última semana que valem para a seção, para a gestora ver o que a IA aprendeu com ela."""
    return RegraAprendida.objects.filter(
        Q(alcance=RegraAprendida.LAUDO) | Q(secao=secao.chave),
        estado=RegraAprendida.ATIVA, criado_em__gte=timezone.now() - JANELA_DE_RETOMADA,
    )
