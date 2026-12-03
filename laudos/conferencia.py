"""Conferências feitas no código, sem depender do prompt.

O prompt pede, mas o modelo nem sempre obedece. Aqui ficam as regras que dá
para checar de forma determinística: o que falhar vira pedido de reescrita e,
se ainda sobrar depois dela, aviso no bloco para a psicóloga ver.
"""

import re
import unicodedata
from collections import Counter

VERBOS_DE_RELATO = [
    "relata", "informa", "refere", "menciona", "descreve", "destaca", "afirma", "cita", "explica", "recorda",
    "ressalta", "reconhece", "pontua", "acrescenta", "conta", "observa", "aponta", "declara", "esclarece", "enfatiza",
]

# Palavras que ela já rejeitou: informais, rebuscadas ou vagas. Nunca entram.
PROIBIDAS = {
    r"paix(ão|ões)|apaixonad[oa]s?": "paixão",
    r"genitor(a|es|as)?|progenitor(a|es|as)?": "genitor",
    r"descendente": "descendente",
    r"respons[áa]vel familiar": "responsável familiar",
    r"estado an[íi]mico": "estado anímico",
    r"comportamentos? at[íi]picos?|condutas? at[íi]picas?": "comportamentos atípicos",
    r"perfeitamente": "perfeitamente",
    r"total aus[êe]ncia": "total ausência",
    r"de forma alguma": "de forma alguma",
    r"imprescind[íi]ve(l|is)": "imprescindível",
    r"in[úu]mer[oa]s": "inúmeros",
}

# Intensificadores que só podem aparecer se as anotações também trazem a ideia.
INTENSIFICADORES = {
    r"significativ[oa]s?|significativamente": "signific",
    r"sever[oa]s?|severamente": "sever",
    r"extrem[oa]s?|extremamente": "extrem",
    r"expressiv[oa]s?|expressivamente": "expressiv",
}

# Na anamnese só entra o relato do paciente ou do informante, nunca a voz da avaliadora.
VOZ_DA_AVALIADORA = [
    r"o que sugere", r"o que evidencia", r"o que reflete", r"o que indica", r"a investiga[çc][ãa]o",
    r"observa-se", r"nota-se", r"evidencia-se", r"percebe-se",
]

ASPAS = re.compile(r"[\"“”]")
MAXIMO_PALAVRAS_TEMA = 230
# Nos laudos dela, a frase narrativa tem em média 22 palavras. Abaixo disso, o parágrafo sai picotado.
MINIMO_MEDIA_PALAVRAS_FRASE = 17
MINIMO_FRASES_PARA_MEDIR = 4
FIM_DE_FRASE = re.compile(r"(?<=[.!?])\s+")


def _achar(padrao, texto):
    return re.search(rf"\b(?:{padrao})\b", texto, re.IGNORECASE)


def media_palavras_por_frase(texto):
    """(média de palavras por frase, número de frases) do texto."""
    frases = [f for f in FIM_DE_FRASE.split(texto.strip()) if f.strip()]
    if not frases:
        return 0, 0
    return sum(len(f.split()) for f in frases) / len(frases), len(frases)


def problemas_de_estilo(secao, paragrafos, material):
    """{id do bloco: [pedidos de correção]} para os blocos que a IA escreveu (revisões dela ficam de fora)."""
    material = (material or "").lower()
    resultado = {}
    reconhece_visto = False
    for p in paragrafos:
        if p.modo.value == "revisao":
            continue
        texto, pedidos = p.texto, []
        if ASPAS.search(texto):
            pedidos.append("Tire as aspas e passe a fala para discurso indireto.")
        for padrao, nome in PROIBIDAS.items():
            if _achar(padrao, texto):
                pedidos.append(f"Não use {nome}; troque por uma palavra simples do dia a dia.")
        for padrao, raiz in INTENSIFICADORES.items():
            achado = _achar(padrao, texto)
            if achado and raiz not in material:
                pedidos.append(f"Tire {achado.group(0)}: as anotações não trazem essa intensidade.")
        if secao.ordem_livre:
            for padrao in VOZ_DA_AVALIADORA:
                achado = _achar(padrao, texto)
                if achado:
                    pedidos.append(f"Tire {achado.group(0)}: a anamnese é só o relato do paciente ou do informante, sem interpretação.")
        contagem = Counter(m.group(0).lower() for m in re.finditer(rf"\b({'|'.join(VERBOS_DE_RELATO)})\b", texto, re.IGNORECASE))
        repetidos = [v for v, n in contagem.items() if n >= 2]
        if repetidos:
            pedidos.append(f"Não repita {', '.join(repetidos)} no mesmo parágrafo: reorganize a frase ou omita o sujeito.")
        if contagem.get("reconhece"):
            if reconhece_visto:
                pedidos.append("Reconhece já foi usado na seção; use outro verbo de relato.")
            reconhece_visto = True
        tema_grande = secao.ordem_livre and p.tema not in secao.tipos_finais | secao.tipos_abertura
        if tema_grande and len(texto.split()) > MAXIMO_PALAVRAS_TEMA:
            pedidos.append("Parágrafo longo demais: condense para até 200 palavras cortando palavras e repetições, nunca fatos.")
        media, frases = media_palavras_por_frase(texto)
        if tema_grande and frases >= MINIMO_FRASES_PARA_MEDIR and media < MINIMO_MEDIA_PALAVRAS_FRASE:
            pedidos.append(
                f"Parágrafo picotado: {frases} frases com média de {media:.0f} palavras. Junte as frases do mesmo assunto, "
                "encaixando o fato seguinte em oração (em que, no qual, embora, resultando em, gerúndio), até a média "
                "ficar perto de 22 palavras, sem cortar nem acrescentar fatos."
            )
        if pedidos:
            resultado[p.id] = pedidos
    return resultado


NUMERO = re.compile(r"\d+(?:[.,]\d+)?")
# Um e uma ficam de fora: quase sempre são artigos.
POR_EXTENSO = {
    "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10,
    "onze": 11, "doze": 12, "treze": 13, "catorze": 14, "quatorze": 14, "quinze": 15, "dezesseis": 16,
    "dezessete": 17, "dezoito": 18, "dezenove": 19, "vinte": 20, "trinta": 30, "quarenta": 40, "cinquenta": 50,
    "sessenta": 60, "setenta": 70, "oitenta": 80, "noventa": 90, "cem": 100,
}
# Trecho citado conta como presente se está no material ou se quase todas as suas palavras estão.
MINIMO_PALAVRAS_DO_TRECHO = 0.8


def _plano(texto):
    """Minúsculas, sem acento e sem pontuação: para comparar o que a IA copiou com o material."""
    sem_acento = "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn")
    return " ".join(re.findall(r"[a-z0-9]+(?:[.,][0-9]+)?", sem_acento))


def _numeros(plano):
    """Números de um texto já plano, em algarismos ou por extenso, todos na mesma forma."""
    achados = {m.group(0).replace(",", ".").lstrip("0") or "0" for m in NUMERO.finditer(plano)}
    return achados | {str(POR_EXTENSO[p]) for p in plano.split() if p in POR_EXTENSO}


def _trecho_presente(trecho, material, palavras_do_material):
    palavras = [p for p in trecho.split() if len(p) > 3]
    if trecho in material or len(palavras) < 3:
        return True
    return sum(p in palavras_do_material for p in palavras) / len(palavras) >= MINIMO_PALAVRAS_DO_TRECHO


def sem_apoio_no_material(secao, paragrafos, material):
    """{id do bloco: [o que o código não achou no material]}: números do texto e trechos de origem citados.

    Não gasta IA e não depende de a segunda chamada perceber. Fica de fora o texto que ela mesma
    escreveu (revisão) e as seções em que códigos e textos padrão não vêm do material.
    """
    if not secao.fontes_no_material:
        return {}
    material = _plano(material or "")
    numeros, palavras = _numeros(material), set(material.split())
    resultado = {}
    for p in paragrafos:
        if p.modo.value == "revisao":
            continue
        achados = [f"o número {n}" for n in sorted(_numeros(_plano(p.texto)) - numeros)]
        achados += [
            f"a fonte citada «{t.strip()[:80]}»" for t in p.trechos_origem if not _trecho_presente(_plano(t), material, palavras)
        ]
        if achados:
            resultado[p.id] = achados
    return resultado


def tirar_aspas(texto):
    """Último recurso, quando a reescrita ainda deixou aspas."""
    return re.sub(r"\s{2,}", " ", ASPAS.sub("", texto)).strip()


def juntar_temas_repetidos(secao, resposta, existentes):
    """Garante um parágrafo por tema nas seções de ordem livre. Devolve os ids dos blocos que receberam junção.

    - Dois blocos da resposta com o mesmo tema viram um só (o primeiro), e os ids existentes dos outros saem.
    - Um bloco novo de um tema que já existe na seção é juntado ao parágrafo existente.
    `existentes` = {tema: (id "P12", texto atual)} dos parágrafos ativos que não vieram na resposta.
    """
    from .gemini import Modo

    if not secao.ordem_livre:
        return []
    juntados, primeiro = [], {}
    for p in list(resposta.paragrafos):
        if p.tema == "outro" or p.modo.value == "revisao":
            continue
        if p.tema in primeiro:
            alvo = primeiro[p.tema]
            alvo.texto = f"{alvo.texto.strip()} {p.texto.strip()}"
            alvo.trechos_origem = alvo.trechos_origem + p.trechos_origem
            resposta.paragrafos.remove(p)
            if p.id.startswith("P"):
                resposta.remover.append(p.id)
            if alvo.id not in juntados:
                juntados.append(alvo.id)
            continue
        primeiro[p.tema] = p
        if not p.id.startswith("P") and p.tema in existentes:
            id_existente, texto_existente = existentes[p.tema]
            if id_existente not in {q.id for q in resposta.paragrafos} and id_existente not in resposta.remover:
                p.id = id_existente
                p.texto = f"{texto_existente.strip()} {p.texto.strip()}"
                p.modo = Modo.ajuste
                juntados.append(p.id)
    return juntados
