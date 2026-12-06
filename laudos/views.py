import json

from django.conf import settings
from django.contrib import messages
from django.db.models import Avg, Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import aprendizado, conferencia, exemplos, gemini, papeis, secoes, servico
from .extracao import ArquivoInvalido, texto_do_arquivo
from .models import Avaliacao, ChamadaIA, Exemplo, Laudo, Paragrafo, RegraAprendida, Versao


# Laudo que a pessoa não alcança responde 404, para não revelar nem que ele existe.
# Há dois alcances: conversar com a IA e montar a seção é só da dona do laudo (`_da_usuaria`);
# abrir, avaliar e editar os blocos vale também para o gestor dela (`_ao_alcance`).


def _laudo_da_usuaria(request, laudo_id):
    return get_object_or_404(Laudo, id=laudo_id, dono=request.user)


def _paragrafo_da_usuaria(request, paragrafo_id):
    return get_object_or_404(Paragrafo, id=paragrafo_id, laudo__dono=request.user)


def _laudo_ao_alcance(request, laudo_id):
    return get_object_or_404(Laudo.objects.select_related("dono"), papeis.alcanca(request.user), id=laudo_id)


def _versao_ao_alcance(request, versao_id):
    return get_object_or_404(Versao, papeis.alcanca(request.user, "paragrafo__laudo__"), id=versao_id)


def _permissoes(request, laudo):
    """O que a tela oferece a quem está olhando este laudo."""
    return {"dona_do_laudo": laudo.dono_id == request.user.id, "pode_avaliar": papeis.eh_gestor(request.user)}


def lista(request):
    equipe = (
        Laudo.objects.filter(dono__in=papeis.analistas_de(request.user))
        .select_related("dono")
        .order_by("dono__first_name", "dono__username", "-criado_em")
    )
    return render(
        request,
        "laudos/lista.html",
        {
            "laudos": Laudo.objects.filter(dono=request.user),
            "laudos_da_equipe": equipe,
            "sem_exemplos": not Exemplo.objects.filter(fonte=Exemplo.LAUDO_BASE).exists(),
        },
    )


@require_POST
def novo(request):
    paciente = request.POST.get("paciente", "").strip()
    texto = request.POST.get("anamnese", "").strip()
    arquivo = request.FILES.get("arquivo")
    nome_arquivo = ""
    if arquivo:
        try:
            texto = texto_do_arquivo(arquivo)
            nome_arquivo = arquivo.name
        except ArquivoInvalido as erro:
            messages.error(request, str(erro))
            return redirect("lista")
    if not paciente or not texto:
        messages.error(request, "Preencha o nome do paciente e envie a anamnese, em arquivo ou colada no campo.")
        return redirect("lista")
    laudo = Laudo.objects.create(dono=request.user, paciente=paciente, anamnese=texto, arquivo_nome=nome_arquivo)
    return redirect("laudo", laudo.id)


def _secao(chave):
    try:
        return secoes.secao(chave)
    except KeyError:
        raise Http404("Seção inexistente.")


def laudo(request, laudo_id):
    """Visão geral do laudo: a lista de seções para ela escolher onde entrar."""
    laudo = _laudo_ao_alcance(request, laudo_id)
    return render(
        request,
        "laudos/laudo.html",
        {
            "laudo": laudo, "situacao": servico.situacao_das_secoes(laudo), "secoes": secoes.SECOES,
            "pendencias": laudo.pendencias(), **_permissoes(request, laudo),
        },
    )


@require_POST
def aprovar_secao(request, laudo_id, chave):
    """Gestor aprova de uma vez, ao copiar, os blocos da seção que ainda não avaliou e que não têm aviso."""
    laudo = _laudo_ao_alcance(request, laudo_id)
    if not papeis.eh_gestor(request.user):
        return JsonResponse({"ok": False, "erro": "Só gestores avaliam os textos."}, status=403)
    versoes = laudo.sem_avaliacao(_secao(chave).chave)
    for versao in versoes:
        servico.avaliar_versao(versao, Avaliacao.LIKE, autor=request.user)
    return JsonResponse({"ok": True, "aprovados": len(versoes)})


@require_POST
def checar_laudo(request, laudo_id):
    """A IA lê o laudo inteiro e aponta contradições entre as seções."""
    laudo = _laudo_ao_alcance(request, laudo_id)
    if not any(laudo.texto_secao(s.chave) for s in secoes.SECOES):
        return JsonResponse({"ok": False, "erro": "O laudo ainda não tem seções escritas."}, status=400)
    try:
        achados = servico.contradicoes(laudo)
    except gemini.ErroGemini as erro:
        return JsonResponse({"ok": False, "erro": str(erro)}, status=503)
    return JsonResponse({"ok": True, "contradicoes": [{"secoes": t, "descricao": d} for t, d in achados]})


def secao(request, laudo_id, chave):
    laudo = _laudo_ao_alcance(request, laudo_id)
    s = _secao(chave)
    mensagens = laudo.mensagens.filter(secao=s.chave).prefetch_related("versoes__paragrafo", "versoes__avaliacoes")
    pendente = servico.em_andamento(laudo, s.chave)
    paragrafos = [(p, p.versao_atual()) for p in laudo.paragrafos_atuais(s.chave)]
    situacao = {item["secao"].chave: item for item in servico.situacao_das_secoes(laudo)}
    # Para o pop-up de inserir: na ordem livre, tema já presente não pode ser escolhido de novo.
    presentes = {p.tema for p, _ in paragrafos} if s.ordem_livre else set()
    fixos = s.tipos_abertura | s.tipos_finais
    tipos_para_inserir = [(chave, rotulo, chave in presentes and chave != "outro") for chave, rotulo in s.tipos]
    return render(
        request,
        "laudos/secao.html",
        {
            "laudo": laudo,
            "secao": s,
            "secoes": secoes.SECOES,
            "situacao": situacao,
            "faltando": situacao[s.chave]["faltando"],
            "mensagens": mensagens,
            "paragrafos": paragrafos,
            "motivos": Avaliacao.MOTIVOS,
            "pendente": pendente,
            "modelos": settings.IA_MODELOS,
            "tipos_para_inserir": tipos_para_inserir,
            "temas_do_meio": [(p.id, p.rotulo) for p, _ in paragrafos if p.tema not in fixos] if s.ordem_livre else [],
            "pendencias": laudo.pendencias(s.chave),
            "sem_avaliacao": len(laudo.sem_avaliacao(s.chave)) if papeis.eh_gestor(request.user) else 0,
            "regras_recentes": aprendizado.recentes(s) if papeis.eh_gestor(request.user) else (),
            **_permissoes(request, laudo),
        },
    )


def _json(request):
    try:
        return json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return {}


def _insercao(laudo, s, pedido):
    """(insercao, texto que aparece na conversa) do tema que ela mandou inserir pela tela, ou (None, erro)."""
    titulo = str(pedido.get("titulo", "")).strip()[:80]
    tema = "outro" if titulo and "outro" in s.chaves_tipos else str(pedido.get("tema", ""))
    if tema not in s.chaves_tipos:
        return None, "Escolha um tema da lista ou escreva um nome para o tema."
    ativos = laudo.paragrafos.filter(secao=s.chave, ativo=True)
    if s.ordem_livre and tema != "outro" and ativos.filter(tema=tema).exists():
        return None, f"Já existe um parágrafo de {s.rotulo_tipo(tema)}. Para separar um assunto, dê um nome próprio ao tema."
    depois = None
    if s.ordem_livre and pedido.get("depois_de"):
        depois = ativos.filter(id=pedido["depois_de"]).first() if str(pedido["depois_de"]).isdigit() else None
        if depois is None:
            return None, "O parágrafo escolhido como posição não existe mais. Recarregue a página."
    if depois and depois.tema in s.tipos_abertura:
        depois = None  # depois da abertura = antes do primeiro tema
    insercao = {"tema": tema, "titulo": titulo, "depois_de": depois.id if depois else None}
    texto = f"Inserir o tema «{servico.rotulo_insercao(s, insercao)}»"
    if s.ordem_livre and tema not in s.tipos_abertura | s.tipos_finais:
        if depois is None:
            texto += " no início dos temas"
        elif depois.tema in s.tipos_finais:
            texto += " no fim dos temas"
        else:
            texto += f" depois de «{depois.rotulo}»"
    return insercao, texto + "."


@require_POST
def mensagem(request, laudo_id, chave):
    """Começa a responder e devolve na hora. A tela acompanha pelo andamento."""
    laudo = _laudo_da_usuaria(request, laudo_id)
    s = _secao(chave)
    dados = _json(request)
    escolha = gemini.escolha_valida(dados.get("modelo", ""), dados.get("pensar", True) is not False)
    texto, insercao = dados.get("texto", ""), None
    if isinstance(dados.get("insercao"), dict):
        insercao, visivel = _insercao(laudo, s, dados["insercao"])
        if insercao is None:
            return JsonResponse({"ok": False, "erro": visivel}, status=400)
        texto = f"{visivel} {texto.strip()}".strip()
    if servico.iniciar_mensagem(laudo, texto, s.chave, escolha, insercao) is None:
        return JsonResponse(
            {"ok": False, "erro": "A IA ainda está escrevendo a resposta anterior. Espere ela terminar."}, status=409
        )
    return JsonResponse({"ok": True})


def andamento(request, laudo_id, chave):
    laudo = _laudo_da_usuaria(request, laudo_id)
    s = _secao(chave)
    return JsonResponse({"ok": True, "pendente": servico.em_andamento(laudo, s.chave) is not None})


def _motivos(dados):
    validos = {chave for chave, _ in Avaliacao.MOTIVOS}
    return [m for m in dados.get("motivos", []) if m in validos]


@require_POST
def avaliar(request, versao_id):
    versao = _versao_ao_alcance(request, versao_id)
    if not papeis.eh_gestor(request.user):
        return JsonResponse({"ok": False, "erro": "Só gestores avaliam os textos."}, status=403)
    dados = _json(request)
    tipo = dados.get("tipo")
    if tipo not in (Avaliacao.LIKE, Avaliacao.DESLIKE):
        return JsonResponse({"ok": False, "erro": "Tipo de avaliação inválido."}, status=400)
    motivos = _motivos(dados) if tipo == Avaliacao.DESLIKE else []
    comentario = dados.get("comentario", "").strip()
    if tipo == Avaliacao.DESLIKE and not motivos and not comentario:
        return JsonResponse({"ok": False, "erro": "Marque um motivo ou escreva o que quer diferente."}, status=400)
    servico.avaliar_versao(versao, tipo, motivos, comentario, autor=request.user)
    return JsonResponse({"ok": True})


@require_POST
def editar(request, versao_id):
    versao = _versao_ao_alcance(request, versao_id)
    dados = _json(request)
    texto = dados.get("texto", "").strip()
    if not texto:
        return JsonResponse({"ok": False, "erro": "O texto não pode ficar vazio."}, status=400)
    try:
        servico.editar_versao(versao, texto, _motivos(dados), dados.get("comentario", "").strip(), autor=request.user)
    except servico.VersaoDesatualizada:
        return JsonResponse(
            {"ok": False, "erro": "Este bloco mudou depois que você abriu a página. Recarregue para ver a versão atual."},
            status=409,
        )
    return JsonResponse({"ok": True})


def _ocupado(paragrafo):
    if servico.em_andamento(paragrafo.laudo, paragrafo.secao):
        return JsonResponse(
            {"ok": False, "erro": "A IA está escrevendo nesta seção. Espere ela terminar para excluir."}, status=409
        )
    return None


@require_POST
def excluir(request, paragrafo_id):
    paragrafo = _paragrafo_da_usuaria(request, paragrafo_id)
    resposta = _ocupado(paragrafo)
    if resposta:
        return resposta
    servico.excluir_paragrafo(paragrafo)
    return JsonResponse({"ok": True})


@require_POST
def restaurar(request, paragrafo_id):
    paragrafo = _paragrafo_da_usuaria(request, paragrafo_id)
    resposta = _ocupado(paragrafo)
    if resposta:
        return resposta
    servico.restaurar_paragrafo(paragrafo)
    return JsonResponse({"ok": True})


def texto_secao(request, laudo_id, chave):
    laudo = _laudo_ao_alcance(request, laudo_id)
    s = _secao(chave)
    return HttpResponse(f"{s.titulo}\n\n{laudo.texto_secao(s.chave)}", content_type="text/plain; charset=utf-8")


def texto_completo(request, laudo_id):
    laudo = _laudo_ao_alcance(request, laudo_id)
    return HttpResponse(laudo.texto_completo(), content_type="text/plain; charset=utf-8")


def estatisticas(request):
    """O padrão que a IA segue: o que os gestores aprovaram e reprovaram. Analista não avalia e não vê."""
    if not papeis.eh_gestor(request.user):
        return redirect("lista")
    padrao = list(papeis.gestores().values_list("id", flat=True))
    contagem, total = exemplos.contagem_motivos(padrao)
    rotulos = dict(Avaliacao.MOTIVOS)
    motivos = [(rotulos.get(m, m), n, round(100 * n / total) if total else 0) for m, n in contagem.most_common()]
    reforcos = [(s.titulo, exemplos.reforcos(padrao, s.chave)) for s in secoes.SECOES]
    likes_por_tema = (
        Exemplo.objects.filter(fonte=Exemplo.LIKE, ativo=True, dono__in=padrao)
        .values("secao", "tema")
        .annotate(n=Count("id"))
        .order_by("-n")
    )
    return render(
        request,
        "laudos/estatisticas.html",
        {
            "motivos": motivos,
            "total_deslikes": total,
            "total_likes": Avaliacao.objects.filter(tipo=Avaliacao.LIKE, autor__in=padrao).count(),
            "likes_por_tema": [
                (secoes.secao(x["secao"]).titulo, secoes.secao(x["secao"]).rotulo_tipo(x["tema"]), x["n"]) for x in likes_por_tema
            ],
            "reforcos": [(titulo, texto) for titulo, texto in reforcos if texto],
            "edicoes_por_mes": exemplos.edicoes_por_mes(request.user),
            "regras_ativas": RegraAprendida.objects.filter(estado=RegraAprendida.ATIVA),
            "uso_da_ia": _uso_da_ia(),
        },
    )


def _uso_da_ia():
    """Por mês e etapa, dos últimos 6 meses: chamadas, erros, tokens e tempo médio."""
    rotulos = dict(ChamadaIA.ETAPAS)
    linhas = (
        ChamadaIA.objects.annotate(mes=TruncMonth("criado_em"))
        .values("mes", "etapa")
        .annotate(
            n=Count("id"), erros=Count("id", filter=~Q(erro="")), entrada=Sum("tokens_entrada"),
            saida=Sum("tokens_saida"), segundos=Avg("segundos"),
        )
        .order_by("-mes", "etapa")
    )
    meses = sorted({x["mes"] for x in linhas}, reverse=True)[:6]
    return [dict(x, etapa=rotulos.get(x["etapa"], x["etapa"])) for x in linhas if x["mes"] in meses]


@require_POST
def regra(request, regra_id):
    """O gestor decide uma regra aprendida: usa (com o texto e o alcance como estiverem no formulário) ou descarta."""
    if not papeis.eh_gestor(request.user):
        raise Http404("Só gestores decidem as regras.")
    aprendida = get_object_or_404(RegraAprendida, id=regra_id)
    # Decidida dentro da seção, a tela volta para a seção; senão, para Avaliações.
    voltar = request.POST.get("voltar", "")
    if not url_has_allowed_host_and_scheme(voltar, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        voltar = reverse("estatisticas")
    if request.POST.get("acao") == "descartar":
        aprendida.estado = RegraAprendida.DESCARTADA
    else:
        # Sem aspas, como a regra proposta pela IA: ela vai para o prompt do laudo.
        texto, alcance = conferencia.tirar_aspas(request.POST.get("texto", "")), request.POST.get("alcance")
        if not texto or alcance not in dict(RegraAprendida.ALCANCES):
            messages.error(request, "A regra precisa de um texto e de um alcance.")
            return redirect(voltar)
        aprendida.texto, aprendida.alcance, aprendida.estado = texto, alcance, RegraAprendida.ATIVA
        messages.success(request, "Regra salva: vale a partir do próximo texto da IA.")
    aprendida.save(update_fields=["texto", "alcance", "estado"])
    return redirect(voltar)
