"""Fluxo de cada mensagem da psicóloga, dentro de uma seção do laudo.

1. A IA responde com os blocos criados ou alterados, em formato fixo.
2. Uma segunda chamada confere o que faltou do material e o que não tem apoio.
3. Se houver problema, a IA reescreve só os blocos afetados, uma única vez.
4. A reescrita é conferida de novo, e o que ainda sobrar vira aviso no bloco.
5. Cada bloco ganha uma nova versão; os demais ficam como estavam.

O material do caso é a anamnese, o texto atual das seções de que esta seção
depende e as mensagens da psicóloga na conversa desta seção.

Com modelos que pensam, o fluxo leva minutos. Por isso a tela chama
`iniciar_mensagem`, que responde na hora e roda o fluxo numa thread; a mensagem
da psicóloga fica pendente até a resposta (ou o erro) ser gravada.

A mensagem pendente funciona como uma fila no próprio banco. Enquanto a thread
trabalha, ela grava um sinal de vida (`vivo_em`). Se o servidor reiniciar no
meio (deploy, falta de memória), o sinal para; na próxima consulta da tela, a
geração é retomada do zero, até `TENTATIVAS_MAXIMAS` vezes. Nada é gravado no
laudo antes do fim, então recomeçar não duplica texto.
"""

import json
import logging
import threading
from datetime import timedelta

from django.conf import settings
from django.db import close_old_connections, connection, connections, transaction
from django.utils import timezone

from . import aprendizado, conferencia, exemplos, gemini, papeis, perfil, prompt, secoes
from .models import Avaliacao, Exemplo, Laudo, Mensagem, Paragrafo, Versao

logger = logging.getLogger(__name__)

HISTORICO_MAXIMO = 12  # mensagens recentes enviadas como contexto
LIMITE_MUDANCA_REVISAO = 0.75  # abaixo disso, a revisão mudou demais o texto dela
# Depois disso, uma geração pendente é dada como interrompida, mesmo que ainda dê sinal de vida.
PRAZO_DA_GERACAO = timedelta(minutes=45)
ERRO_INTERROMPIDA = "A geração foi interrompida antes de terminar. Envie a mensagem de novo."
# A thread que gera grava um sinal de vida a cada BATIMENTO; sem sinal por SEM_SINAL, a geração morreu.
BATIMENTO = timedelta(seconds=20)
SEM_SINAL = timedelta(seconds=90)
TENTATIVAS_MAXIMAS = 3

ORIGEM_POR_MODO = {"geracao": Versao.GERACAO, "ajuste": Versao.AJUSTE, "revisao": Versao.REVISAO}

PEDIDO_INICIAL = secoes.ANAMNESE.pedido_inicial


def _estado_atual(laudo, secao):
    linhas = []
    for p in laudo.paragrafos_atuais(secao.chave):
        v = p.versao_atual()
        if v:
            assunto = f", assunto «{p.titulo}»" if p.titulo else ""
            linhas.append(f"[P{p.id}] tipo {p.tema}{assunto}\n{v.texto}")
    return "\n\n".join(linhas)


def _secoes_de_contexto(laudo, secao):
    partes = []
    for chave in secao.contexto:
        base, texto = secoes.secao(chave), laudo.texto_secao(chave)
        if texto or not base.opcional:
            partes.append(f"## {base.titulo}\n{texto or 'Ainda não escrita.'}")
    return "\n\n".join(partes)


def _mensagens_da_psicologa(laudo, secao):
    return "\n".join(
        f"- {m.texto}" for m in laudo.mensagens.filter(secao=secao.chave, papel=Mensagem.USUARIA).order_by("criado_em", "id")
    )


def _historico(laudo, secao, excluir_id):
    mensagens = list(
        laudo.mensagens.filter(secao=secao.chave).exclude(id=excluir_id).order_by("-criado_em", "-id")[:HISTORICO_MAXIMO]
    )
    linhas = []
    for m in reversed(mensagens):
        if m.papel == Mensagem.USUARIA:
            linhas.append(f"Psicóloga: {m.texto}")
        elif m.texto:
            linhas.append(f"Você: {m.texto}")
    return "\n".join(linhas)


def _conteudo(laudo, secao, texto_usuaria, mensagem_id, do_zero=False):
    """Pedido à IA. `do_zero` ignora o texto atual e a conversa, como numa primeira geração."""
    partes = [f"# Anamnese anotada de {laudo.paciente}\n{laudo.anamnese}"]
    if secao.contexto:
        partes.append("# Seções anteriores do laudo, já aprovadas\n" + _secoes_de_contexto(laudo, secao))
    estado = "" if do_zero else _estado_atual(laudo, secao)
    partes.append(f"# {secao.titulo}, texto atual\n" + (estado or "Ainda não há blocos. Esta é a primeira geração da seção."))
    historico = "" if do_zero else _historico(laudo, secao, mensagem_id)
    if historico:
        partes.append("# Conversa recente desta seção\n" + historico)
    partes.append(f"# Nova mensagem da psicóloga\n{texto_usuaria}")
    return "\n\n".join(partes)


def _material(laudo, secao, do_zero=False):
    partes = [f"# Anamnese\n{laudo.anamnese}"]
    if secao.contexto:
        partes.append("# Seções anteriores\n" + _secoes_de_contexto(laudo, secao))
    mensagens = "" if do_zero else _mensagens_da_psicologa(laudo, secao)
    if mensagens:
        partes.append("# Mensagens da psicóloga nesta seção\n" + mensagens)
    return "\n\n".join(partes)


def _mudanca(base, texto):
    return exemplos.semelhanca(base, texto)


def _secao_resultante(laudo, secao, paragrafos, do_zero=False):
    """Texto da seção como ficaria com esta resposta, para a verificação ver o todo."""
    novos = {p.id for p in paragrafos}
    blocos = []
    for p in [] if do_zero else laudo.paragrafos_atuais(secao.chave):
        chave = f"P{p.id}"
        v = p.versao_atual()
        if chave not in novos and v:
            blocos.append(f"[{chave}] tipo {p.tema}\n{v.texto}")
    for p in paragrafos:
        blocos.append(f"[{p.id}] tipo {p.tema}\n{p.texto}")
    return "\n\n".join(blocos)


def _registro(problemas, chave):
    return problemas.setdefault(
        chave, {"faltou": [], "sem_apoio": [], "mudou_demais": False, "estilo": [], "juntado": False}
    )


def _verificar(laudo, secao, paragrafos, do_zero=False):
    """Devolve {id: {faltou, sem_apoio, mudou_demais, estilo, juntado}} só para quem tem problema.

    Junta a conferência da IA (o que faltou e o que não tem apoio) com as conferências
    feitas no código (conferencia.py), que não dependem de o modelo obedecer ao prompt.
    """
    problemas = {}
    material = _material(laudo, secao, do_zero)
    for p in paragrafos:
        if p.modo.value == "revisao" and p.texto_base_usuaria and not p.pediu_acrescimo:
            if _mudanca(p.texto_base_usuaria, p.texto) < LIMITE_MUDANCA_REVISAO:
                _registro(problemas, p.id)["mudou_demais"] = True
    for chave, pedidos in conferencia.problemas_de_estilo(secao, paragrafos, material).items():
        _registro(problemas, chave)["estilo"] = pedidos

    conferir_faltou = {
        p.id for p in paragrafos if secao.conferir_faltou and (p.modo.value == "geracao" or p.pediu_acrescimo)
    }
    conteudo = (
        f"{material}\n\n"
        f"# {secao.titulo}, texto escrito\n{_secao_resultante(laudo, secao, paragrafos, do_zero)}\n\n"
        "# Blocos a conferir\n"
        + "\n".join(
            f"- {p.id}: tipo {p.tema}; conferir o que faltou: {'sim' if p.id in conferir_faltou else 'não'}"
            for p in paragrafos
        )
    )
    resultado = gemini.verificar(prompt.instrucao_verificacao(secao), conteudo, secao.chave, laudo.id)
    ids = {p.id for p in paragrafos}
    for item in resultado.itens:
        if item.id not in ids:
            continue
        faltou = item.faltou if item.id in conferir_faltou else []
        if faltou or item.sem_apoio:
            registro = _registro(problemas, item.id)
            registro["faltou"] = faltou
            registro["sem_apoio"] = item.sem_apoio
    # O que o código não achou no material soma ao que a IA apontou.
    for chave, achados in conferencia.sem_apoio_no_material(secao, paragrafos, material).items():
        registro = _registro(problemas, chave)
        registro["sem_apoio"] = registro["sem_apoio"] + achados
    return problemas


def _pedido_reescrita(conteudo, resposta, problemas):
    afetados = [p for p in resposta.paragrafos if p.id in problemas]
    linhas = []
    for p in afetados:
        pr = problemas[p.id]
        linhas.append(f"## {p.id}")
        if pr["faltou"]:
            linhas.append("Acrescente o que faltou do material: " + "; ".join(pr["faltou"]))
        if pr["sem_apoio"]:
            linhas.append("Retire ou corrija o que não está no material: " + "; ".join(pr["sem_apoio"]))
        if pr["mudou_demais"]:
            linhas.append("Você mudou demais o texto dela. Volte ao texto dela e corrija só gramática e ligação entre frases.")
        if pr.get("juntado"):
            linhas.append(
                "Este bloco juntou parágrafos do mesmo tema. Costure tudo num parágrafo único, em ordem "
                "cronológica e com transições, sem repetir informação e sem perder fatos."
            )
        linhas += pr.get("estilo", [])
    anterior = json.dumps([p.model_dump(mode="json") for p in afetados], ensure_ascii=False, indent=1)
    return (
        f"{conteudo}\n\n# Sua resposta anterior para estes blocos\n{anterior}\n\n"
        "# Problemas encontrados na revisão\n" + "\n".join(linhas) + "\n\n"
        "Reescreva apenas estes blocos, mantendo o mesmo id, tipo e modo de cada um. "
        "Mantenha o estilo e a estrutura da seção. Deixe mensagem vazia e remover vazio."
    )


def _tipo_valido(secao, tipo):
    if tipo in secao.chaves_tipos:
        return tipo
    return "outro" if "outro" in secao.chaves_tipos else secao.chaves_tipos[-1]


def _posicoes_livres(secao, existentes, resposta):
    """Posição de cada bloco da resposta, numa seção de ordem livre.

    Na primeira geração, ou quando a IA reescreve a seção inteira em modo geracao,
    a resposta define a ordem de todos os blocos. Num ajuste ou revisão, os blocos
    existentes ficam onde estão e os novos vão para o fim.
    """
    restantes = {k: p for k, p in existentes.items() if k not in resposta.remover}
    ids = [p.id for p in resposta.paragrafos]
    regerou_tudo = set(restantes) <= set(ids) and all(p.modo.value == "geracao" for p in resposta.paragrafos)
    if not restantes or regerou_tudo:
        return {chave: i for i, chave in enumerate(ids)}
    proxima = max((p.posicao for p in restantes.values()), default=-1) + 1
    novos = [chave for chave in ids if chave not in restantes]
    return {chave: proxima + i for i, chave in enumerate(novos)}


def _aplicar(laudo, secao, resposta, avisos, mensagem_ia):
    existentes = {f"P{p.id}": p for p in laudo.paragrafos.filter(ativo=True, secao=secao.chave)}
    posicoes = _posicoes_livres(secao, existentes, resposta) if secao.ordem_livre else {}
    for chave in resposta.remover:
        if chave in existentes:
            existentes[chave].ativo = False
            existentes[chave].save(update_fields=["ativo"])
    for p in resposta.paragrafos:
        paragrafo = existentes.get(p.id)
        tipo = _tipo_valido(secao, p.tema)
        if paragrafo is None:
            if secao.ordem_livre:
                posicao = posicoes[p.id]
            else:
                posicao = laudo.paragrafos.filter(secao=secao.chave, tema=tipo).count()
            paragrafo = Paragrafo.objects.create(laudo=laudo, secao=secao.chave, tema=tipo, posicao=posicao)
        else:
            campos = []
            if paragrafo.tema != tipo:
                paragrafo.tema = tipo
                campos.append("tema")
            if p.id in posicoes and paragrafo.posicao != posicoes[p.id]:
                paragrafo.posicao = posicoes[p.id]
                campos.append("posicao")
            if campos:
                paragrafo.save(update_fields=campos)
        numero = (paragrafo.versoes.order_by("-numero").values_list("numero", flat=True).first() or 0) + 1
        aviso = avisos.get(p.id, {})
        Versao.objects.create(
            paragrafo=paragrafo,
            numero=numero,
            texto=p.texto.strip(),
            trechos_origem=p.trechos_origem,
            origem=ORIGEM_POR_MODO.get(p.modo.value, Versao.AJUSTE),
            faltou=aviso.get("faltou", []),
            sem_apoio=aviso.get("sem_apoio", []),
            estilo=aviso.get("estilo", []),
            mensagem=mensagem_ia,
        )


def rotulo_insercao(secao, insercao):
    return insercao.get("titulo") or secao.rotulo_tipo(insercao["tema"])


def _pedido_insercao(secao, insercao, texto_usuaria):
    return (
        f"Ela inseriu pela tela um tema novo nesta seção: «{rotulo_insercao(secao, insercao)}» "
        f"(tipo {insercao['tema']}). Escreva um único bloco novo, com id N1 e modo geracao, só com o que o "
        "material traz sobre esse assunto. Não altere, não repita e não remova os outros blocos: devolva só "
        f"o bloco novo e remover vazio.\nO que ela escreveu: {texto_usuaria}"
    )


def _so_o_bloco_inserido(resposta, insercao):
    """O prompt pede um bloco só; o código garante. Blocos existentes que a IA tenha mexido são ignorados."""
    novos = [p for p in resposta.paragrafos if not p.id.startswith("P")]
    if not novos:
        raise gemini.ErroGemini("A IA não escreveu o tema novo. Tente inserir de novo.")
    novo = novos[0]
    novo.id, novo.tema, novo.modo = "N1", insercao["tema"], gemini.Modo.geracao
    resposta.paragrafos = [novo]
    resposta.remover = []


def _lugar_da_insercao(laudo, secao, insercao):
    """Posição do tema inserido. Na ordem livre, logo depois de `depois_de`, renumerando os temas seguintes."""
    if not secao.ordem_livre:
        return laudo.paragrafos.filter(secao=secao.chave, tema=insercao["tema"]).count()
    fixos = secao.tipos_abertura | secao.tipos_finais
    if insercao["tema"] in fixos:
        return 0  # abertura e linhas de dados têm lugar fixo pelo tipo
    meio = [p for p in laudo.paragrafos_atuais(secao.chave) if p.tema not in fixos]
    ids = [p.id for p in meio]
    depois = insercao.get("depois_de")
    if depois in ids:
        lugar = ids.index(depois) + 1
    elif depois and laudo.paragrafos.filter(id=depois, tema__in=secao.tipos_finais).exists():
        lugar = len(meio)
    else:
        lugar = 0
    for i, p in enumerate(meio):
        nova = i if i < lugar else i + 1
        if p.posicao != nova:
            p.posicao = nova
            p.save(update_fields=["posicao"])
    return lugar


def _criar_inserido(laudo, secao, resposta, avisos, insercao):
    """Cria o parágrafo do tema inserido no lugar escolhido; o _aplicar grava o texto como em qualquer bloco."""
    paragrafo = Paragrafo.objects.create(
        laudo=laudo, secao=secao.chave, tema=insercao["tema"], titulo=insercao.get("titulo", ""),
        posicao=_lugar_da_insercao(laudo, secao, insercao),
    )
    novo_id = f"P{paragrafo.id}"
    for p in resposta.paragrafos:
        avisos = {novo_id if chave == p.id else chave: aviso for chave, aviso in avisos.items()}
        p.id, p.tema = novo_id, insercao["tema"]
    return avisos


def _ids_unicos(resposta):
    """Dá um id próprio a cada bloco novo, para a verificação e a reescrita saberem de quem se fala."""
    contador = 0
    for p in resposta.paragrafos:
        if not p.id.startswith("P") or not p.id[1:].isdigit():
            contador += 1
            p.id = f"N{contador}"


def preparar(
    laudo, secao, texto_usuaria, mensagem_id=None, do_zero=False, candidatos_estilo=None, config=None, tema_novo=None
):
    """Prompt do sistema e conteúdo do pedido para uma mensagem da psicóloga.

    `candidatos_estilo` troca os laudos base do banco por outros e `config` escolhe outra
    configuração de exemplos (o comando de avaliação usa os dois). `tema_novo` é o tema que ela
    mandou inserir: entra entre os presentes para vir com exemplos dele.
    """
    caso = perfil.do_texto(laudo.anamnese)
    config = exemplos.configuracao(config)
    # O padrão é o que os gestores avaliaram, seja de quem for o laudo. O que o analista edita não entra.
    padrao = list(papeis.gestores().values_list("id", flat=True))
    tipos_presentes = None if do_zero else (
        sorted({p.tema for p in laudo.paragrafos.filter(ativo=True, secao=secao.chave)} | ({tema_novo} - {None})) or None
    )
    regras = aprendizado.em_uso(secao, tipos_presentes)
    pares = exemplos.pares(padrao, secao.chave, tipos_presentes, caso["faixa"], laudo=laudo, config=config)
    reforcos = exemplos.reforcos(padrao, secao.chave)
    correcoes = (
        exemplos.correcoes(padrao, secao.chave, tipos_presentes, laudo=laudo, maximo=config.correcoes)
        if config.correcoes else ()
    )
    sistema = prompt.instrucao_sistema(
        secao,
        exemplos.estilo(secao.chave, caso, candidatos_estilo),
        pares,
        "\n".join(filter(None, [aprendizado.linhas_do_prompt(regras), reforcos])),
        correcoes,
    )
    # O que a IA recebeu do que os gestores ensinaram, para a tela mostrar junto do texto.
    aprendido = {
        "regras": [r.texto for r in regras],
        "reforcos": [linha.removeprefix("- ") for linha in reforcos.splitlines()],
        "aprovados": len(pares),
        "correcoes": len(correcoes),
    }
    return sistema, _conteudo(laudo, secao, texto_usuaria, mensagem_id, do_zero), aprendido


def _existentes_por_tema(laudo, secao, do_zero):
    if do_zero or not secao.ordem_livre:
        return {}
    existentes = {}
    for p in laudo.paragrafos_atuais(secao.chave):
        v = p.versao_atual()
        if v:
            existentes.setdefault(p.tema, (f"P{p.id}", v.texto))
    return existentes


def executar(laudo, secao, sistema, conteudo, do_zero=False, escolha=None, insercao=None):
    """Gera, verifica e reescreve uma vez. Só lê o banco: devolve (resposta, avisos).

    `escolha` = (modelo, raciocínio) da tela; vale para gerar e reescrever. A verificação usa o padrão.
    Com `insercao`, fica só o bloco do tema inserido, e ele não é juntado a outro do mesmo tema.
    """
    resposta = gemini.gerar(sistema, conteudo, secao.chave, escolha, laudo.id)
    _ids_unicos(resposta)
    if insercao:
        _so_o_bloco_inserido(resposta, insercao)
        juntados = []
    else:
        juntados = conferencia.juntar_temas_repetidos(secao, resposta, _existentes_por_tema(laudo, secao, do_zero))
    avisos = {}
    if resposta.paragrafos:
        problemas = _verificar(laudo, secao, resposta.paragrafos, do_zero)
        for chave in juntados:
            _registro(problemas, chave)["juntado"] = True
        if problemas:
            reescrita = gemini.gerar(sistema, _pedido_reescrita(conteudo, resposta, problemas), secao.chave, escolha, laudo.id)
            por_id = {p.id: p for p in reescrita.paragrafos if p.id in problemas}
            resposta.paragrafos = [por_id.get(p.id, p) for p in resposta.paragrafos]
            refeitos = [p for p in resposta.paragrafos if p.id in por_id]
            if refeitos:
                avisos = _verificar(laudo, secao, refeitos, do_zero)
            for chave in problemas:
                if chave not in por_id:
                    avisos[chave] = problemas[chave]
    # Último recurso determinístico: aspas que sobraram saem pelo código.
    for p in resposta.paragrafos:
        if p.modo.value != "revisao" and conferencia.ASPAS.search(p.texto):
            p.texto = conferencia.tirar_aspas(p.texto)
            if p.id in avisos:
                avisos[p.id]["estilo"] = [e for e in avisos[p.id].get("estilo", []) if "aspas" not in e]
    return resposta, avisos


def _liberar(mensagem_usuaria):
    """Tira a pendência. Devolve False se ela já tinha saído (geração dada como interrompida)."""
    return Mensagem.objects.filter(id=mensagem_usuaria.id, pendente=True).update(pendente=False) == 1


def _rotulo_escolha(mensagem_usuaria):
    modelo = mensagem_usuaria.modelo or gemini.modelo()
    pensar = "sem pensar" if mensagem_usuaria.raciocinio == "none" else "pensando"
    return f"{modelo}, {pensar}"


def responder(mensagem_usuaria):
    """Roda o fluxo para uma mensagem já gravada e grava a resposta ou o erro."""
    laudo, secao = mensagem_usuaria.laudo, secoes.secao(mensagem_usuaria.secao)
    escolha = (mensagem_usuaria.modelo, mensagem_usuaria.raciocinio) if mensagem_usuaria.raciocinio else None
    insercao = mensagem_usuaria.insercao or None
    try:
        texto = _pedido_insercao(secao, insercao, mensagem_usuaria.texto) if insercao else mensagem_usuaria.texto
        sistema, conteudo, aprendido = preparar(
            laudo, secao, texto, mensagem_usuaria.id, tema_novo=insercao["tema"] if insercao else None
        )
        resposta, avisos = executar(laudo, secao, sistema, conteudo, escolha=escolha, insercao=insercao)
        _conexao_fresca()
        with transaction.atomic():
            if not _liberar(mensagem_usuaria):
                # Passou do prazo e já virou erro na tela; ela pode ter mandado de novo. Não aplica.
                logger.warning("Resposta da mensagem %s chegou depois do prazo e foi descartada", mensagem_usuaria.id)
                return None
            mensagem_ia = Mensagem.objects.create(
                laudo=laudo, secao=secao.chave, papel=Mensagem.IA, texto=resposta.mensagem.strip(),
                modelo=_rotulo_escolha(mensagem_usuaria), aprendido=aprendido,
            )
            if insercao:
                avisos = _criar_inserido(laudo, secao, resposta, avisos, insercao)
            _aplicar(laudo, secao, resposta, avisos, mensagem_ia)
        return mensagem_ia
    except gemini.ErroGemini as erro:
        erro_texto = str(erro)
    except Exception:
        # Qualquer falha inesperada também vira mensagem, para ela nunca ficar sem resposta.
        logger.exception("Falha inesperada ao responder a mensagem %s", mensagem_usuaria.id)
        erro_texto = "Algo deu errado ao gerar o texto. Envie a mensagem de novo e, se continuar, avise o responsável pelo sistema."
    _conexao_fresca()
    if not _liberar(mensagem_usuaria):
        return None
    return Mensagem.objects.create(laudo=laudo, secao=secao.chave, papel=Mensagem.IA, erro=erro_texto)


def _conexao_fresca():
    """Descarta a conexão com o banco se ela caiu enquanto a IA pensava (o Neon fecha conexões paradas).

    Dentro de uma transação aberta (testes, chamada direta) não mexe: fechar ali perderia a transação.
    """
    if not connection.in_atomic_block:
        close_old_connections()


def _registrar(laudo, texto_usuaria, secao, pendente, escolha=None, insercao=None):
    texto_usuaria = (texto_usuaria or "").strip() or secao.pedido_inicial
    modelo, raciocinio = escolha or ("", "")
    return Mensagem.objects.create(
        laudo=laudo, secao=secao.chave, papel=Mensagem.USUARIA, texto=texto_usuaria, pendente=pendente,
        modelo=modelo, raciocinio=raciocinio, vivo_em=timezone.now() if pendente else None,
        tentativas=1 if pendente else 0, insercao=insercao or {},
    )


def processar_mensagem(laudo, texto_usuaria, chave_secao="4.2", escolha=None, insercao=None):
    """Fluxo completo na hora, sem thread. Devolve a mensagem da IA."""
    secao = secoes.secao(chave_secao)
    return responder(_registrar(laudo, texto_usuaria, secao, pendente=True, escolha=escolha, insercao=insercao))


def _bater(mensagem_id, parar):
    """Grava o sinal de vida da geração até `parar` ser acionado."""
    usou_o_banco = False
    try:
        while not parar.wait(BATIMENTO.total_seconds()):
            try:
                close_old_connections()
                usou_o_banco = True
                Mensagem.objects.filter(id=mensagem_id, pendente=True).update(vivo_em=timezone.now())
            except Exception:
                # Uma falha passageira do banco não derruba a geração; o próximo batimento tenta de novo.
                logger.warning("Não deu para gravar o sinal de vida da mensagem %s", mensagem_id, exc_info=True)
    finally:
        if usou_o_banco:
            connections.close_all()


def _responder_em_thread(mensagem_id):
    parar = threading.Event()
    threading.Thread(target=_bater, args=(mensagem_id, parar), daemon=True).start()
    try:
        responder(Mensagem.objects.select_related("laudo").get(id=mensagem_id))
    except Exception:
        logger.exception("Falha ao responder a mensagem %s em segundo plano", mensagem_id)
    finally:
        parar.set()
        connections.close_all()  # a thread abre conexões próprias com o banco


def _disparar(mensagem):
    threading.Thread(target=_responder_em_thread, args=(mensagem.id,), daemon=True).start()


def _retomar(laudo, chave_secao, pendente):
    """Retoma uma geração que parou de dar sinal de vida (o servidor reiniciou no meio)."""
    ultimo_sinal = pendente.vivo_em or pendente.criado_em
    agora = timezone.now()
    if ultimo_sinal >= agora - SEM_SINAL:
        return
    if pendente.tentativas >= TENTATIVAS_MAXIMAS:
        if _liberar(pendente):
            logger.error("Geração da mensagem %s parou %d vezes; desistindo", pendente.id, pendente.tentativas)
            Mensagem.objects.create(laudo=laudo, secao=chave_secao, papel=Mensagem.IA, erro=ERRO_INTERROMPIDA)
        return
    # Só quem conseguir trocar o sinal de vida retoma: várias abas consultando ao mesmo tempo não disparam duas.
    retomou = Mensagem.objects.filter(
        id=pendente.id, pendente=True, vivo_em=pendente.vivo_em, tentativas=pendente.tentativas
    ).update(vivo_em=agora, tentativas=pendente.tentativas + 1)
    if retomou:
        logger.warning("Retomando a geração da mensagem %s (tentativa %d)", pendente.id, pendente.tentativas + 1)
        _disparar(pendente)


def em_andamento(laudo, chave_secao):
    """A mensagem pendente desta seção, se houver. Pendências velhas viram erro; paradas são retomadas."""
    pendentes = laudo.mensagens.filter(secao=chave_secao, papel=Mensagem.USUARIA, pendente=True)
    limite = timezone.now() - PRAZO_DA_GERACAO
    for velha in pendentes.filter(criado_em__lt=limite):
        # Só quem tirar a pendência grava o erro: várias abas consultando ao mesmo tempo não duplicam.
        if _liberar(velha):
            Mensagem.objects.create(laudo=laudo, secao=chave_secao, papel=Mensagem.IA, erro=ERRO_INTERROMPIDA)
    pendente = pendentes.filter(criado_em__gte=limite).order_by("-criado_em").first()
    if pendente and settings.IA_EM_SEGUNDO_PLANO:
        _retomar(laudo, chave_secao, pendente)
        if not Mensagem.objects.filter(id=pendente.id, pendente=True).exists():
            return None
    return pendente


def iniciar_mensagem(laudo, texto_usuaria, chave_secao="4.2", escolha=None, insercao=None):
    """Grava a mensagem e começa a responder. Devolve None se já houver uma geração em andamento.

    `insercao` = {tema, titulo, depois_de}: ela pediu pela tela um tema novo; a IA escreve só esse bloco.
    """
    secao = secoes.secao(chave_secao)
    with transaction.atomic():
        # Trava o laudo: dois envios ao mesmo tempo (duas abas, clique duplo) não começam duas gerações.
        Laudo.objects.select_for_update().filter(id=laudo.id).first()
        if em_andamento(laudo, secao.chave):
            return None
        mensagem = _registrar(laudo, texto_usuaria, secao, pendente=True, escolha=escolha, insercao=insercao)
    if settings.IA_EM_SEGUNDO_PLANO:
        _disparar(mensagem)
    else:
        responder(mensagem)
    return mensagem


def avaliar_versao(versao, tipo, motivos=(), comentario="", autor=None):
    """Like ou deslike de um gestor. O like vira par few-shot; o deslike desliga o par da versão.

    `autor` é quem avaliou (sem ele, a dona do laudo): o gestor pode avaliar o laudo de um
    analista, e o exemplo fica em nome de quem aprovou. Quem chama confere se o autor é gestor.
    """
    motivos = list(motivos)
    autor = autor or versao.paragrafo.laudo.dono
    # A tela reenvia quando a conexão cai no meio; a mesma avaliação repetida em seguida não conta duas vezes.
    repetida = Avaliacao.objects.filter(
        versao=versao, tipo=tipo, motivos=motivos, comentario=comentario, autor=autor,
        criado_em__gte=timezone.now() - timedelta(minutes=2),
    ).exists()
    if not repetida:
        Avaliacao.objects.create(versao=versao, tipo=tipo, motivos=motivos, comentario=comentario, autor=autor)
        if tipo == Avaliacao.DESLIKE:
            # Só depois de tudo gravado (inclusive a edição que vem junto) a IA procura a preferência por trás da correção.
            transaction.on_commit(aprendizado.agendar)
    if tipo == Avaliacao.LIKE:
        Exemplo.objects.update_or_create(
            versao=versao,
            defaults={
                "tema": versao.paragrafo.tema,
                "secao": versao.paragrafo.secao,
                "trecho_origem": "\n".join(versao.trechos_origem),
                "texto": versao.texto,
                "fonte": Exemplo.LIKE,
                "dono": autor,
                "ativo": True,
            },
        )
    else:
        Exemplo.objects.filter(versao=versao).update(ativo=False)


class VersaoDesatualizada(Exception):
    """O bloco ganhou outra versão depois que a pessoa abriu a tela: dona e gestor podem editar o mesmo bloco."""


def editar_versao(versao, texto, motivos=(), comentario="", autor=None):
    """Edição feita na tela, sem passar pela IA, por `autor` (sem ele, a dona do laudo).

    Para gestor, editar é avaliar: o texto dele vira bom exemplo (like) e o texto da IA que
    ele substituiu ganha deslike com os motivos que marcar (podem ser nenhum). Reeditar um
    texto que já era de uma pessoa só troca o exemplo, sem deslike.
    Para analista, a edição só cria a nova versão: analista não avalia.
    Texto igual ao da versão atual não cria outra: a tela reenvia quando a conexão cai no meio.
    Se o bloco mudou desde que a tela foi aberta, levanta VersaoDesatualizada em vez de passar
    por cima do que a outra pessoa (ou a IA) escreveu.
    """
    autor = autor or versao.paragrafo.laudo.dono
    with transaction.atomic():
        # Trava o parágrafo: duas edições ao mesmo tempo não disputam o mesmo número de versão.
        paragrafo = Paragrafo.objects.select_for_update().get(id=versao.paragrafo_id)
        atual = paragrafo.versao_atual()
        if atual and atual.texto == texto.strip():
            return atual
        if atual and atual.id != versao.id:
            raise VersaoDesatualizada
        numero = (atual.numero if atual else 0) + 1
        nova = Versao.objects.create(
            paragrafo=paragrafo,
            numero=numero,
            texto=texto.strip(),
            trechos_origem=versao.trechos_origem,
            origem=Versao.EDICAO,
            autor=autor,
        )
        if not papeis.eh_gestor(autor):
            return nova
        if versao.origem == Versao.EDICAO:
            Exemplo.objects.filter(versao=versao).update(ativo=False)
        else:
            avaliar_versao(versao, Avaliacao.DESLIKE, motivos, comentario, autor)
        avaliar_versao(nova, Avaliacao.LIKE, autor=autor)
    return nova


def excluir_paragrafo(paragrafo):
    """Tira o bloco da seção. Ele fica no banco, desativado, para o Desfazer da tela."""
    paragrafo.ativo = False
    paragrafo.save(update_fields=["ativo"])


def restaurar_paragrafo(paragrafo):
    paragrafo.ativo = True
    paragrafo.save(update_fields=["ativo"])


def contradicoes(laudo):
    """Contradições entre as seções escritas, apontadas pela IA. Devolve [(títulos das seções, descrição)]."""
    escritas = [(s, laudo.texto_secao(s.chave)) for s in secoes.SECOES]
    conteudo = f"# Anamnese\n{laudo.anamnese}\n\n" + "\n\n".join(f"# {s.titulo}\n{texto}" for s, texto in escritas if texto)
    resposta = gemini.contradicoes(prompt.CONTRADICOES, conteudo, laudo.id)
    return [
        ([secoes.POR_CHAVE[c].titulo if c in secoes.POR_CHAVE else c for c in item.secoes], item.descricao.strip())
        for item in resposta.contradicoes if item.descricao.strip()
    ]


def situacao_das_secoes(laudo):
    """Para a visão geral: quantos blocos cada seção tem e o que falta das seções de base."""
    contagem = {s.chave: 0 for s in secoes.SECOES}
    for p in laudo.paragrafos.filter(ativo=True).values("secao"):
        contagem[p["secao"]] = contagem.get(p["secao"], 0) + 1
    resultado = []
    for s in secoes.SECOES:
        faltando = [
            base.titulo for base in map(secoes.secao, s.contexto) if not contagem[base.chave] and not base.opcional
        ]
        resultado.append({"secao": s, "blocos": contagem[s.chave], "faltando": faltando})
    return resultado
