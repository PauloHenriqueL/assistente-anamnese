import io
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from . import aprendizado, conferencia, exemplos, gemini, papeis, prompt, secoes, servico
from .extracao import ArquivoInvalido, texto_do_arquivo
from .models import Avaliacao, ChamadaIA, Exemplo, Laudo, Mensagem, Papel, Paragrafo, RegraAprendida, Versao

class _SemRede:
    def __init__(self, *a, **k):
        raise AssertionError("Um teste tentou chamar a IA de verdade.")


def setUpModule():
    global _travas
    _travas = [mock.patch("openai.OpenAI", _SemRede), mock.patch("google.genai.Client", _SemRede)]
    for trava in _travas:
        trava.start()


def tearDownModule():
    for trava in _travas:
        trava.stop()


def usuaria(nome="ana", admin=False, gestor=True, gestor_dela=None):
    """Por padrão é gestora, que avalia os próprios laudos. `gestor=False` cria analista, vinculada a `gestor_dela`."""
    User = get_user_model()
    criar = User.objects.create_superuser if admin else User.objects.create_user
    pessoa = criar(username=nome, password="Senha-forte-123")
    Papel.objects.create(usuario=pessoa, tipo=Papel.GESTOR if gestor else Papel.ANALISTA, gestor=gestor_dela)
    return pessoa


TEXTO_LONGO = " ".join(["palavra"] * 100)


def par(id_, tema, texto=TEXTO_LONGO, modo="geracao", base="", acrescimo=False, trechos=None):
    return gemini.ParagrafoIA(
        id=id_, tema=tema, texto=texto, trechos_origem=trechos or ["nota"], modo=modo,
        texto_base_usuaria=base, pediu_acrescimo=acrescimo,
    )


def resposta(*paragrafos, mensagem="", remover=None):
    return gemini.RespostaIA(mensagem=mensagem, paragrafos=list(paragrafos), remover=remover or [])


def verificacao(*itens):
    return gemini.RespostaVerificacao(itens=[gemini.ItemVerificacao(id=i, faltou=f, sem_apoio=s) for i, f, s in itens])


class FluxoTestes(TestCase):
    def setUp(self):
        self.dona = usuaria()
        self.laudo = Laudo.objects.create(dono=self.dona, paciente="Ana", anamnese="Sono: insônia. Social: poucos amigos.")

    def test_primeira_geracao_cria_paragrafos_ordenados(self):
        # Os temas seguem a ordem da resposta (a das anotações); abertura antes e linhas de dados depois.
        blocos = resposta(par("novo", "sono"), par("novo", "saude"), par("novo", "gestacao"), par("novo", "social"))
        with mock.patch.object(gemini, "gerar", return_value=blocos), \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            msg = servico.processar_mensagem(self.laudo, "")
        self.assertEqual(msg.erro, "")
        self.assertEqual([p.tema for p in self.laudo.paragrafos_atuais()], ["gestacao", "sono", "social", "saude"])
        self.assertEqual(Versao.objects.count(), 4)
        self.assertEqual(self.laudo.mensagens.first().texto, servico.PEDIDO_INICIAL)
        self.assertFalse(self.laudo.mensagens.first().pendente)

    def test_bloco_novo_num_ajuste_vai_para_o_fim_dos_temas(self):
        with mock.patch.object(gemini, "gerar", return_value=resposta(par("novo", "sono"), par("novo", "social"), par("novo", "saude"))), \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            servico.processar_mensagem(self.laudo, "")
        with mock.patch.object(gemini, "gerar", return_value=resposta(par("novo", "ansiedade", modo="ajuste"))), \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            servico.processar_mensagem(self.laudo, "inclua a ansiedade")
        self.assertEqual([p.tema for p in self.laudo.paragrafos_atuais()], ["sono", "social", "ansiedade", "saude"])

    def test_resposta_com_todos_os_blocos_reorganiza_a_secao(self):
        with mock.patch.object(gemini, "gerar", return_value=resposta(par("novo", "sono"), par("novo", "social"))), \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            servico.processar_mensagem(self.laudo, "")
        sono, social = (Paragrafo.objects.get(tema=t) for t in ("sono", "social"))
        # Um ajuste que toca todos os blocos não mexe na ordem.
        invertida = resposta(par(f"P{social.id}", "social", modo="ajuste"), par(f"P{sono.id}", "sono", modo="ajuste"))
        with mock.patch.object(gemini, "gerar", return_value=invertida), \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            servico.processar_mensagem(self.laudo, "corrija a gramática de tudo")
        self.assertEqual([p.tema for p in self.laudo.paragrafos_atuais()], ["sono", "social"])
        # Reescrever a seção inteira em modo geracao define a ordem de novo.
        regerada = resposta(par(f"P{social.id}", "social"), par(f"P{sono.id}", "sono"))
        with mock.patch.object(gemini, "gerar", return_value=regerada), \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            servico.processar_mensagem(self.laudo, "refaça começando pelo social")
        self.assertEqual([p.tema for p in self.laudo.paragrafos_atuais()], ["social", "sono"])

    def test_falha_inesperada_vira_mensagem_de_erro_e_libera_a_secao(self):
        with mock.patch.object(gemini, "gerar", side_effect=RuntimeError("quebrou")):
            msg = servico.processar_mensagem(self.laudo, "")
        self.assertIn("Algo deu errado", msg.erro)
        self.assertIsNone(servico.em_andamento(self.laudo, "4.2"))

    def test_secao_fixa_continua_na_ordem_dos_tipos(self):
        with mock.patch.object(gemini, "gerar", return_value=resposta(par("novo", "fechamento"), par("novo", "abertura"))), \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            servico.processar_mensagem(self.laudo, "", "5.2")
        self.assertEqual([p.tema for p in self.laudo.paragrafos_atuais("5.2")], ["abertura", "fechamento"])

    def test_problema_da_verificacao_gera_uma_reescrita(self):
        primeira = resposta(par("novo", "sono", texto="curto"))
        reescrita = resposta(par("N1", "sono", texto=TEXTO_LONGO + " insônia"))
        with mock.patch.object(gemini, "gerar", side_effect=[primeira, reescrita]) as gerar, \
             mock.patch.object(gemini, "verificar", side_effect=[verificacao(("N1", ["insônia"], [])), verificacao()]):
            servico.processar_mensagem(self.laudo, "")
        self.assertEqual(gerar.call_count, 2)
        versao = Versao.objects.get()
        self.assertIn("insônia", versao.texto)
        self.assertEqual(versao.faltou, [])

    def test_problema_que_sobra_vira_aviso(self):
        primeira = resposta(par("novo", "sono"))
        with mock.patch.object(gemini, "gerar", side_effect=[primeira, primeira]), \
             mock.patch.object(gemini, "verificar", side_effect=[
                 verificacao(("N1", [], ["dorme 3 horas"])), verificacao(("N1", [], ["dorme 3 horas"]))]):
            servico.processar_mensagem(self.laudo, "")
        self.assertEqual(Versao.objects.get().sem_apoio, ["dorme 3 horas"])

    def test_ajuste_cria_nova_versao_so_do_paragrafo_pedido(self):
        with mock.patch.object(gemini, "gerar", return_value=resposta(par("novo", "sono"), par("novo", "social"))), \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            servico.processar_mensagem(self.laudo, "")
        sono = Paragrafo.objects.get(tema="sono")
        with mock.patch.object(gemini, "gerar", return_value=resposta(par(f"P{sono.id}", "sono", texto="novo texto", modo="ajuste"))), \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            servico.processar_mensagem(self.laudo, "suaviza o sono")
        self.assertEqual(sono.versao_atual().numero, 2)
        self.assertEqual(sono.versao_atual().origem, Versao.AJUSTE)
        self.assertEqual(Paragrafo.objects.get(tema="social").versoes.count(), 1)

    def test_revisao_que_muda_demais_o_texto_dela_e_refeita(self):
        base = "Ana relata que dorme mal desde a adolescência e acorda cedo."
        mudou = resposta(par("novo", "sono", texto="A avaliada evidencia severa perturbação do repouso noturno.", modo="revisao", base=base))
        refeito = resposta(par("N1", "sono", texto=base, modo="revisao", base=base))
        with mock.patch.object(gemini, "gerar", side_effect=[mudou, refeito]) as gerar, \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            servico.processar_mensagem(self.laudo, "arruma a escrita: " + base)
        self.assertEqual(gerar.call_count, 2)
        self.assertIn("mudou demais", gerar.call_args_list[1].args[1])
        self.assertEqual(Versao.objects.get().texto, base)

    def test_remover_desativa_paragrafo(self):
        with mock.patch.object(gemini, "gerar", return_value=resposta(par("novo", "sono"), par("novo", "social"))), \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            servico.processar_mensagem(self.laudo, "")
        social = Paragrafo.objects.get(tema="social")
        with mock.patch.object(gemini, "gerar", return_value=resposta(remover=[f"P{social.id}"])):
            servico.processar_mensagem(self.laudo, "tira o social")
        self.assertEqual([p.tema for p in self.laudo.paragrafos_atuais()], ["sono"])

    def test_erro_do_gemini_vira_mensagem_de_erro(self):
        with mock.patch.object(gemini, "gerar", side_effect=gemini.ErroGemini("sem chave")):
            msg = servico.processar_mensagem(self.laudo, "")
        self.assertEqual(msg.erro, "sem chave")
        self.assertEqual(Paragrafo.objects.count(), 0)

    @override_settings(IA_PROVEDOR="openai", OPENAI_API_KEY="")
    def test_sem_chave_explica_como_configurar(self):
        msg = servico.processar_mensagem(self.laudo, "")
        self.assertIn("OPENAI_API_KEY", msg.erro)
        self.assertNotIn("OpenAI", msg.erro)


class AvaliacaoTestes(TestCase):
    def setUp(self):
        self.dona = usuaria()
        self.client.force_login(self.dona)
        laudo = Laudo.objects.create(dono=self.dona, paciente="Ana", anamnese="notas")
        p = Paragrafo.objects.create(laudo=laudo, tema="sono")
        self.versao = Versao.objects.create(paragrafo=p, numero=1, texto="texto aprovado", trechos_origem=["insônia"], origem=Versao.GERACAO)

    def test_like_vira_par_de_exemplo(self):
        r = self.client.post(f"/versoes/{self.versao.id}/avaliar/", {"tipo": "like"}, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        ex = Exemplo.objects.get()
        self.assertEqual((ex.fonte, ex.tema, ex.trecho_origem, ex.texto), (Exemplo.LIKE, "sono", "insônia", "texto aprovado"))
        self.assertEqual(exemplos.pares([self.dona], "4.2", ["sono"])[0]["texto"], "texto aprovado")

    def test_deslike_guarda_motivos_e_desativa_exemplo(self):
        self.client.post(f"/versoes/{self.versao.id}/avaliar/", {"tipo": "like"}, content_type="application/json")
        self.client.post(
            f"/versoes/{self.versao.id}/avaliar/",
            {"tipo": "deslike", "motivos": ["curto", "inexistente"], "comentario": "faltou coisa"},
            content_type="application/json",
        )
        av = Avaliacao.objects.filter(tipo="deslike").get()
        self.assertEqual(av.motivos, ["curto"])
        self.assertFalse(Exemplo.objects.get().ativo)

    def test_reforco_aparece_quando_motivo_se_repete(self):
        for _ in range(3):
            Avaliacao.objects.create(versao=self.versao, tipo="deslike", motivos=["curto"], autor=self.dona)
        self.assertIn("curtos", exemplos.reforcos([self.dona]))
        self.assertIn("curtos", prompt.instrucao_sistema(secoes.ANAMNESE, {}, [], exemplos.reforcos([self.dona])))

    def test_edicao_da_usuaria_vira_nova_versao(self):
        self.client.post(f"/versoes/{self.versao.id}/editar/", {"texto": "minha versão"}, content_type="application/json")
        atual = self.versao.paragrafo.versao_atual()
        self.assertEqual((atual.numero, atual.origem, atual.texto), (2, Versao.EDICAO, "minha versão"))

    def _editar(self, versao, texto, **extra):
        return self.client.post(f"/versoes/{versao.id}/editar/", {"texto": texto, **extra}, content_type="application/json")

    def test_editar_texto_da_ia_e_deslike_no_antigo_e_like_no_novo(self):
        self._editar(self.versao, "minha versão", motivos=["rebuscado", "inexistente"], comentario="palavras difíceis")
        nova = self.versao.paragrafo.versao_atual()
        deslike = Avaliacao.objects.get(versao=self.versao)
        self.assertEqual((deslike.tipo, deslike.motivos, deslike.comentario), ("deslike", ["rebuscado"], "palavras difíceis"))
        self.assertEqual(Avaliacao.objects.get(versao=nova).tipo, "like")
        ex = Exemplo.objects.get()
        self.assertEqual((ex.versao, ex.fonte, ex.trecho_origem, ex.texto, ex.dono, ex.ativo), (nova, Exemplo.LIKE, "insônia", "minha versão", self.dona, True))
        self.assertEqual(exemplos.pares([self.dona], "4.2", ["sono"])[0]["texto"], "minha versão")

    def test_editar_sem_motivo_nao_dilui_os_reforcos(self):
        for _ in range(3):
            Avaliacao.objects.create(versao=self.versao, tipo="deslike", motivos=["curto"], autor=self.dona)
        self._editar(self.versao, "minha versão")
        self.assertTrue(Avaliacao.objects.filter(versao=self.versao, tipo="deslike", motivos=[]).exists())
        for _ in range(10):  # sem o filtro, 3 em 14 ficaria abaixo dos 30% e o reforço sumiria
            Avaliacao.objects.create(versao=self.versao, tipo="deslike", motivos=[], autor=self.dona)
        contagem, total = exemplos.contagem_motivos([self.dona])
        self.assertEqual((contagem["curto"], total), (3, 3))
        self.assertIn("curtos", exemplos.reforcos([self.dona]))

    def test_reeditar_texto_dela_troca_o_exemplo_sem_deslike(self):
        self._editar(self.versao, "primeira edição")
        primeira = self.versao.paragrafo.versao_atual()
        self._editar(primeira, "segunda edição", motivos=["curto"])
        segunda = self.versao.paragrafo.versao_atual()
        self.assertFalse(Avaliacao.objects.filter(versao=primeira, tipo="deslike").exists())
        self.assertEqual(list(Exemplo.objects.filter(ativo=True).values_list("versao", flat=True)), [segunda.id])
        self.assertEqual(Avaliacao.objects.filter(tipo="deslike").count(), 1)  # só o do texto da IA

    def test_edicao_reenviada_nao_duplica_avaliacoes(self):
        for _ in range(2):
            self._editar(self.versao, "minha versão", motivos=["curto"])
        self.assertEqual(self.versao.paragrafo.versoes.count(), 2)
        self.assertEqual(Avaliacao.objects.count(), 2)
        self.assertEqual(Exemplo.objects.count(), 1)


class TelasEExemplosTestes(TestCase):
    def setUp(self):
        self.dona = usuaria("paulo", admin=True)
        self.client.force_login(self.dona)

    def test_carregar_exemplos_sem_arquivo_real_usa_o_ficticio(self):
        from pathlib import Path
        from laudos.management.commands import carregar_exemplos

        with mock.patch.object(carregar_exemplos, "ARQUIVO_REAL", Path("/nao/existe.json")):
            call_command("carregar_exemplos", stdout=io.StringIO())
            call_command("carregar_exemplos", stdout=io.StringIO())
        estilo = exemplos.estilo()
        self.assertEqual(set(estilo), {"Laudo fictício de demonstração"})
        self.assertIn("Bruno", estilo["Laudo fictício de demonstração"][0])

    def test_criar_demo_monta_laudo_sem_chamar_a_ia(self):
        call_command("criar_demo", usuario="paulo", stdout=io.StringIO())
        laudo = Laudo.objects.get()
        self.assertEqual(len(laudo.paragrafos_atuais()), 9)
        self.assertEqual(self.client.get(f"/laudos/{laudo.id}/").status_code, 200)

    def test_telas_abrem(self):
        laudo = Laudo.objects.create(dono=self.dona, paciente="Ana", anamnese="notas")
        for url in ["/", f"/laudos/{laudo.id}/", "/estatisticas/", f"/laudos/{laudo.id}/texto/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_novo_laudo_com_texto_colado(self):
        r = self.client.post("/laudos/novo/", {"paciente": "Ana", "anamnese": "notas da anamnese"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Laudo.objects.get().anamnese, "notas da anamnese")

    def test_arquivo_de_formato_errado(self):
        arquivo = io.BytesIO(b"x")
        arquivo.name = "foto.png"
        with self.assertRaises(ArquivoInvalido):
            texto_do_arquivo(arquivo)

    def test_esquema_do_gemini_aceita_todos_os_temas(self):
        from . import temas
        for chave in temas.CHAVES:
            gemini.ParagrafoIA(id="novo", tema=chave, texto="t", trechos_origem=[], modo="geracao", texto_base_usuaria="", pediu_acrescimo=False)


@override_settings(IA_PROVEDOR="gemini", GEMINI_API_KEY="teste")
class TentativasTestes(TestCase):
    def _cliente(self, efeitos):
        cliente = mock.MagicMock()
        cliente.models.generate_content.side_effect = efeitos
        return mock.patch("google.genai.Client", return_value=cliente), cliente

    def test_sobrecarga_passageira_tenta_de_novo(self):
        ok = mock.MagicMock(text='{"itens": []}')
        patch, cliente = self._cliente([Exception("503 UNAVAILABLE"), ok])
        with patch, mock.patch("time.sleep") as dormir:
            r = gemini.verificar("s", "c")
        self.assertEqual(r.itens, [])
        self.assertEqual(cliente.models.generate_content.call_count, 2)
        dormir.assert_called_once_with(5)

    def test_sobrecarga_persistente_desiste_com_mensagem_clara(self):
        patch, cliente = self._cliente([Exception("503 UNAVAILABLE")] * 4)
        with patch, mock.patch("time.sleep"), self.assertRaises(gemini.ErroGemini) as ctx:
            gemini.verificar("s", "c")
        self.assertEqual(cliente.models.generate_content.call_count, 4)
        self.assertIn("sobrecarregada", str(ctx.exception))

    def test_sem_cota_nao_tenta_de_novo(self):
        patch, cliente = self._cliente([Exception("429 RESOURCE_EXHAUSTED limit: 0")])
        with patch, mock.patch("time.sleep"), self.assertRaises(gemini.ErroGemini) as ctx:
            gemini.verificar("s", "c")
        self.assertEqual(cliente.models.generate_content.call_count, 1)
        self.assertIn("crédito ou de cota", str(ctx.exception))
        self.assertNotIn("Gemini", str(ctx.exception))


@override_settings(
    IA_PROVEDOR="openai", OPENAI_API_KEY="teste", OPENAI_MODEL="gpt-teste", OPENAI_MODEL_VERIFICACAO="gpt-confere",
    OPENAI_RACIOCINIO="medium", OPENAI_RACIOCINIO_VERIFICACAO="low",
)
class OpenAITestes(TestCase):
    def _resposta(self, conteudo):
        mensagem = mock.MagicMock(content=conteudo, refusal=None)
        uso = mock.MagicMock(prompt_tokens=1200, completion_tokens=80)
        return mock.MagicMock(choices=[mock.MagicMock(message=mensagem)], usage=uso)

    def test_D009_CA1_cada_chamada_fica_registrada_sem_texto_do_paciente(self):
        from .models import ChamadaIA

        dona = usuaria()
        laudo = Laudo.objects.create(dono=dona, paciente="Ana", anamnese="notas secretas da paciente")
        cliente = mock.MagicMock()
        cliente.chat.completions.parse.return_value = self._resposta('{"itens": []}')
        with mock.patch("openai.OpenAI", return_value=cliente), mock.patch.dict("os.environ", {"RENDER_GIT_COMMIT": "abc1234def5678"}):
            gemini.verificar("sistema", "notas secretas da paciente", "4.2", laudo.id)
        c = ChamadaIA.objects.get()
        self.assertEqual(
            (c.etapa, c.secao, c.laudo, c.modelo, c.raciocinio, c.tokens_entrada, c.tokens_saida, c.versao, c.erro),
            ("conferir", "4.2", laudo, "gpt-confere", "low", 1200, 80, "abc1234def56", ""),
        )
        self.assertNotIn("secretas", str(vars(c)))
        # A falha também fica registrada, com o erro, e a mensagem amigável continua indo para a tela.
        cliente.chat.completions.parse.side_effect = RuntimeError("401 invalid_api_key")
        with mock.patch("openai.OpenAI", return_value=cliente), self.assertRaises(gemini.ErroGemini):
            gemini.gerar("sistema", "conteúdo", "4.2", laudo_id=laudo.id)
        falha = ChamadaIA.objects.first()
        self.assertEqual((falha.etapa, falha.tokens_entrada), ("gerar", 0))
        self.assertTrue(falha.erro.startswith("RuntimeError: A IA não conseguiu responder."))
        self.assertNotIn("invalid_api_key", falha.erro)  # sem o texto cru do SDK, que pode repetir o enviado
        # O uso aparece por mês e etapa na tela de Avaliações do gestor.
        self.client.force_login(dona)
        tela = self.client.get("/estatisticas/")
        self.assertEqual({(x["etapa"], x["n"], x["erros"], x["entrada"]) for x in tela.context["uso_da_ia"]},
                         {("Conferir", 1, 0, 1200), ("Escrever ou reescrever", 1, 1, 0)})
        self.assertContains(tela, "Uso da IA")

    def test_D009_CA1_registro_que_falha_nao_derruba_a_geracao(self):
        cliente = mock.MagicMock()
        cliente.chat.completions.parse.return_value = self._resposta('{"itens": []}')
        with mock.patch("openai.OpenAI", return_value=cliente), \
             mock.patch("laudos.models.ChamadaIA.objects.create", side_effect=RuntimeError("banco fora")):
            self.assertEqual(gemini.verificar("sistema", "conteúdo").itens, [])

    def test_openai_devolve_resposta_no_formato(self):
        cliente = mock.MagicMock()
        cliente.chat.completions.parse.return_value = self._resposta('{"itens": []}')
        with mock.patch("openai.OpenAI", return_value=cliente):
            r = gemini.verificar("sistema", "conteúdo")
        self.assertEqual(r.itens, [])
        kwargs = cliente.chat.completions.parse.call_args.kwargs
        self.assertEqual(kwargs["model"], "gpt-confere")
        self.assertEqual(kwargs["reasoning_effort"], "low")
        self.assertNotIn("temperature", kwargs)
        self.assertIs(kwargs["response_format"], gemini.RespostaVerificacao)
        self.assertEqual(kwargs["messages"][0], {"role": "system", "content": "sistema"})

    def test_geracao_usa_o_modelo_principal_pensando(self):
        cliente = mock.MagicMock()
        cliente.chat.completions.parse.return_value = self._resposta('{"mensagem": "", "paragrafos": [], "remover": []}')
        with mock.patch("openai.OpenAI", return_value=cliente):
            gemini.gerar("sistema", "conteúdo", "4.2")
        kwargs = cliente.chat.completions.parse.call_args.kwargs
        self.assertEqual((kwargs["model"], kwargs["reasoning_effort"]), ("gpt-teste", "medium"))
        self.assertNotIn("temperature", kwargs)

    @override_settings(OPENAI_RACIOCINIO="")
    def test_sem_raciocinio_manda_temperatura(self):
        cliente = mock.MagicMock()
        cliente.chat.completions.parse.return_value = self._resposta('{"mensagem": "", "paragrafos": [], "remover": []}')
        with mock.patch("openai.OpenAI", return_value=cliente):
            gemini.gerar("sistema", "conteúdo", "4.2")
        kwargs = cliente.chat.completions.parse.call_args.kwargs
        self.assertIn("temperature", kwargs)
        self.assertNotIn("reasoning_effort", kwargs)

    @override_settings(OPENAI_RACIOCINIO_VERIFICACAO="")
    def test_modelo_sem_temperatura_tenta_sem_ela(self):
        import httpx2 as httpx  # o openai 3.x usa httpx2
        from openai import BadRequestError

        erro = BadRequestError("temperature not supported", response=httpx.Response(400, request=httpx.Request("POST", "http://x")), body=None)
        cliente = mock.MagicMock()
        cliente.chat.completions.parse.side_effect = [erro, self._resposta('{"itens": []}')]
        with mock.patch("openai.OpenAI", return_value=cliente):
            gemini.verificar("s", "c")
        self.assertNotIn("temperature", cliente.chat.completions.parse.call_args.kwargs)

    @override_settings(OPENAI_API_KEY="")
    def test_sem_chave_da_openai(self):
        with self.assertRaises(gemini.ErroGemini) as ctx:
            gemini.verificar("s", "c")
        self.assertIn("OPENAI_API_KEY", str(ctx.exception))



class AcessoTestes(TestCase):
    def setUp(self):
        self.ana = usuaria("ana")
        self.bia = usuaria("bia")
        self.laudo_ana = Laudo.objects.create(dono=self.ana, paciente="Paciente da Ana", anamnese="notas")
        p = Paragrafo.objects.create(laudo=self.laudo_ana, tema="sono")
        self.versao_ana = Versao.objects.create(paragrafo=p, numero=1, texto="texto", origem=Versao.GERACAO)

    def test_sem_login_toda_pagina_manda_para_a_entrada(self):
        for url in ["/", f"/laudos/{self.laudo_ana.id}/", "/estatisticas/", f"/laudos/{self.laudo_ana.id}/texto/", "/senha/"]:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertTrue(r["Location"].startswith("/entrar/"), url)
        r = self.client.post(f"/laudos/{self.laudo_ana.id}/secao/4.2/mensagem/", {"texto": "x"}, content_type="application/json")
        self.assertEqual(r.status_code, 302)

    def test_tela_de_entrada_e_admin_sao_publicos(self):
        self.assertEqual(self.client.get("/entrar/").status_code, 200)
        self.assertEqual(self.client.get("/admin/login/").status_code, 200)

    def test_login_certo_entra_e_sair_encerra(self):
        r = self.client.post("/entrar/", {"username": "ana", "password": "Senha-forte-123"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.client.get("/").status_code, 200)
        self.client.post("/sair/")
        self.assertEqual(self.client.get("/").status_code, 302)

    def test_bloqueia_depois_de_cinco_senhas_erradas(self):
        for _ in range(5):
            r = self.client.post("/entrar/", {"username": "ana", "password": "errada"})
            self.assertContains(r, "incorretos")
        r = self.client.post("/entrar/", {"username": "ana", "password": "Senha-forte-123"})
        self.assertContains(r, "Muitas tentativas")
        self.assertEqual(self.client.get("/").status_code, 302)

    def test_uma_usuaria_nao_ve_os_laudos_da_outra(self):
        self.client.force_login(self.bia)
        self.assertNotContains(self.client.get("/"), "Paciente da Ana")
        self.assertEqual(self.client.get(f"/laudos/{self.laudo_ana.id}/").status_code, 404)
        self.assertEqual(self.client.get(f"/laudos/{self.laudo_ana.id}/texto/").status_code, 404)
        r = self.client.post(f"/versoes/{self.versao_ana.id}/avaliar/", {"tipo": "like"}, content_type="application/json")
        self.assertEqual(r.status_code, 404)
        r = self.client.post(f"/versoes/{self.versao_ana.id}/editar/", {"texto": "invasão"}, content_type="application/json")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.versao_ana.paragrafo.versoes.count(), 1)

    def test_exemplo_aprovado_so_entra_no_prompt_de_quem_aprovou(self):
        self.client.force_login(self.ana)
        self.versao_ana.trechos_origem = ["insônia"]
        self.versao_ana.save()
        self.client.post(f"/versoes/{self.versao_ana.id}/avaliar/", {"tipo": "like"}, content_type="application/json")
        self.assertEqual(len(exemplos.pares([self.ana])), 1)
        self.assertEqual(exemplos.pares([self.bia]), [])

    def test_novo_laudo_pertence_a_quem_criou(self):
        self.client.force_login(self.bia)
        self.client.post("/laudos/novo/", {"paciente": "Paciente da Bia", "anamnese": "notas"})
        self.assertEqual(Laudo.objects.get(paciente="Paciente da Bia").dono, self.bia)


class AdminTestes(TestCase):
    def _rodar(self, senha="DYw90088!x", **kw):
        with mock.patch.dict("os.environ", {"ADMIN_USUARIO": "Paulo", "ADMIN_SENHA": senha}):
            call_command("garantir_admin", stdout=io.StringIO(), **kw)

    def test_cria_superusuario_e_e_idempotente(self):
        Laudo.objects.create(paciente="sem dono", anamnese="x")
        self._rodar()
        self._rodar()
        User = get_user_model()
        admin = User.objects.get(username="Paulo")
        self.assertTrue(admin.is_superuser and admin.is_staff)
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(Laudo.objects.get().dono, admin)
        self.assertTrue(papeis.eh_gestor(admin))  # numa instalação nova, é o administrador quem avalia

    def test_admin_que_ja_existia_fica_com_o_papel_que_tem(self):
        usuaria("Paulo", admin=True, gestor=False)
        self._rodar()
        self.assertFalse(papeis.eh_gestor(get_user_model().objects.get(username="Paulo")))

    def test_pagina_do_usuario_no_admin_traz_o_papel(self):
        admin = usuaria("Paulo", admin=True)
        bia = usuaria("bia", gestor=False, gestor_dela=admin)
        self.client.force_login(admin)
        self.assertContains(self.client.get("/admin/auth/user/"), "Analista")
        self.assertContains(self.client.get(f"/admin/auth/user/{bia.id}/change/"), "Gestor responsável")
        self.assertEqual(self.client.get("/admin/auth/user/add/").status_code, 200)

    def test_nao_troca_senha_sem_pedir(self):
        self._rodar()
        self._rodar(senha="Outra-senha-forte-9")
        self.assertTrue(get_user_model().objects.get(username="Paulo").check_password("DYw90088!x"))
        self._rodar(senha="Outra-senha-forte-9", redefinir_senha=True)
        self.assertTrue(get_user_model().objects.get(username="Paulo").check_password("Outra-senha-forte-9"))

    def test_recusa_senha_fraca(self):
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            self._rodar(senha="123")



class SecoesTestes(TestCase):
    def setUp(self):
        self.dona = usuaria()
        self.client.force_login(self.dona)
        self.laudo = Laudo.objects.create(dono=self.dona, paciente="Ligia", anamnese="Queixa: esquece tudo. Sono: dorme mal.")

    def _gerar(self, chave, *blocos, mensagem="", texto=""):
        with mock.patch.object(gemini, "gerar", return_value=resposta(*blocos, mensagem=mensagem)) as gerar, \
             mock.patch.object(gemini, "verificar", return_value=verificacao()) as self.verificar:
            servico.processar_mensagem(self.laudo, texto, chave)
        return gerar

    def test_visao_geral_lista_as_secoes_em_ordem(self):
        r = self.client.get(f"/laudos/{self.laudo.id}/")
        conteudo = r.content.decode()
        posicoes = [conteudo.index(f'<span class="titulo-secao">{s.rotulo}</span>') for s in secoes.SECOES]
        self.assertEqual(posicoes, sorted(posicoes))

    def test_cada_secao_abre_e_secao_inexistente_da_404(self):
        for s in secoes.SECOES:
            self.assertEqual(self.client.get(f"/laudos/{self.laudo.id}/secao/{s.chave}/").status_code, 200, s.chave)
        self.assertEqual(self.client.get(f"/laudos/{self.laudo.id}/secao/9/").status_code, 404)

    def test_blocos_e_conversas_ficam_separados_por_secao(self):
        self._gerar("2", par("novo", "demanda"))
        self._gerar("4.2", par("novo", "sono"))
        self.assertEqual([p.tema for p in self.laudo.paragrafos_atuais("2")], ["demanda"])
        self.assertEqual([p.tema for p in self.laudo.paragrafos_atuais("4.2")], ["sono"])
        self.assertEqual(self.laudo.mensagens.filter(secao="2").count(), 2)

    def test_secao_recebe_as_anteriores_como_contexto(self):
        self._gerar("2", par("novo", "demanda", texto="Demanda aprovada sobre esquecimentos."))
        self._gerar("4.2", par("novo", "sono", texto="Sono aprovado, dorme mal."))
        gerar = self._gerar("5.1", par("novo", "abertura"))
        sistema, conteudo = gerar.call_args.args[0], gerar.call_args.args[1]
        self.assertIn("Demanda aprovada sobre esquecimentos.", conteudo)
        self.assertIn("Sono aprovado, dorme mal.", conteudo)
        self.assertIn(secoes.RELACAO.titulo, sistema)
        self.assertEqual(gerar.call_args.args[2], "5.1")

    def test_exemplos_de_estilo_sao_da_secao_certa(self):
        Exemplo.objects.create(fonte=Exemplo.LAUDO_BASE, secao="5.2", tema="diagnostico", texto="EXEMPLO DE HIPOTESE", grupo="g")
        Exemplo.objects.create(fonte=Exemplo.LAUDO_BASE, secao="4.2", tema="sono", texto="EXEMPLO DE ANAMNESE", grupo="g")
        gerar = self._gerar("5.2", par("novo", "diagnostico"))
        sistema = gerar.call_args.args[0]
        self.assertIn("EXEMPLO DE HIPOTESE", sistema)
        self.assertNotIn("EXEMPLO DE ANAMNESE", sistema)

    def test_like_numa_secao_so_ensina_aquela_secao(self):
        self._gerar("2", par("novo", "demanda", trechos=["queixa"]))
        versao = Versao.objects.get()
        self.client.post(f"/versoes/{versao.id}/avaliar/", {"tipo": "like"}, content_type="application/json")
        self.assertEqual(len(exemplos.pares([self.dona], "2")), 1)
        self.assertEqual(exemplos.pares([self.dona], "4.2"), [])

    def test_tipo_de_bloco_de_outra_secao_vira_tipo_valido(self):
        self._gerar("5.1", par("novo", "sono"))
        self.assertEqual(Paragrafo.objects.get().tema, "outro")

    def test_esquema_de_cada_secao_so_aceita_os_tipos_dela(self):
        from pydantic import ValidationError

        Esquema = gemini.esquema_resposta("5.2")
        base = {"mensagem": "", "remover": [], "paragrafos": [{"id": "novo", "tema": "diagnostico", "texto": "t",
                "trechos_origem": [], "modo": "geracao", "texto_base_usuaria": "", "pediu_acrescimo": False}]}
        Esquema.model_validate(base)
        base["paragrafos"][0]["tema"] = "sono"
        with self.assertRaises(ValidationError):
            Esquema.model_validate(base)

    def test_copiar_laudo_junta_as_secoes_em_ordem(self):
        self._gerar("5.1", par("novo", "abertura", texto="Texto da 5.1."))
        self._gerar("2", par("novo", "demanda", texto="Texto da 2."))
        texto = self.client.get(f"/laudos/{self.laudo.id}/texto/").content.decode()
        self.assertLess(texto.index("2. DESCRIÇÃO DA DEMANDA"), texto.index("5.1 CONCLUSÃO"))
        self.assertLess(texto.index("Texto da 2."), texto.index("Texto da 5.1."))

    def test_aviso_quando_falta_a_secao_de_base(self):
        r = self.client.get(f"/laudos/{self.laudo.id}/secao/6/")
        self.assertContains(r, "ainda não foi escrita")
        self._gerar("5.2", par("novo", "diagnostico"))
        self._gerar("4.2", par("novo", "sono"))
        self._gerar("5.1", par("novo", "abertura"))
        self.assertNotContains(self.client.get(f"/laudos/{self.laudo.id}/secao/6/"), "ainda não foi escrita")

    def test_D004_CA1_entrevista_complementar_vira_um_bloco_por_fonte(self):
        vazia = self.client.get(f"/laudos/{self.laudo.id}/secao/4.3/")
        self.assertContains(vazia, "Cole as anotações da conversa com o familiar")
        self.assertContains(vazia, 'placeholder="Cole as anotações da entrevista ou o texto do relatório"')
        notas = "Conversa com a mãe: sempre foi distraído. Relatório da escola: participativo. Relatório da fono: trocas na fala."
        gerar = self._gerar(
            "4.3",
            par("novo", "relatorio", texto="- Relatório Escolar: A escola o descreve como participativo."),
            par("novo", "familiar", texto="- Entrevista com a mãe: A mãe relata distração desde a infância."),
            par("novo", "relatorio", texto="- Relatório Fonoaudiológico: Os relatórios indicam trocas na fala."),
            texto=notas,
        )
        sistema, conteudo = gerar.call_args.args[:2]
        self.assertIn(secoes.COMPLEMENTARES.titulo, sistema)
        self.assertIn("Um bloco por fonte", sistema)
        self.assertIn(notas, conteudo)
        # A entrevista vem antes dos relatórios, e dois relatórios continuam em blocos separados.
        self.assertEqual([p.tema for p in self.laudo.paragrafos_atuais("4.3")], ["familiar", "relatorio", "relatorio"])
        self.assertContains(self.client.get(f"/laudos/{self.laudo.id}/secao/4.3/"), "- Relatório Fonoaudiológico")
        # No laudo, a seção fica entre a 4.2 e a 4.4.
        self._gerar("4.4", par("novo", "observacao_clinica", texto="Texto da observação."))
        self._gerar("4.2", par("novo", "sono", texto="Texto da anamnese."))
        self.assertEqual(secoes.CHAVES, ["2", "4.2", "4.3", "4.4", "5.1", "5.2", "6"])
        texto = self.client.get(f"/laudos/{self.laudo.id}/texto/").content.decode()
        trechos = ["Texto da anamnese.", secoes.COMPLEMENTARES.titulo, "- Entrevista com a mãe", "- Relatório Escolar",
                   "- Relatório Fonoaudiológico", secoes.OBSERVACAO.titulo, "Texto da observação."]
        posicoes = [texto.index(t) for t in trechos]
        self.assertEqual(posicoes, sorted(posicoes))

    def test_D004_CA2_observacao_sem_anotacoes_pede_o_texto_padrao(self):
        self.assertContains(self.client.get(f"/laudos/{self.laudo.id}/secao/4.4/"), "a IA usa o seu texto padrão")
        padrao = "Ao longo das sessões, Ligia apresentou uma postura colaborativa."
        gerar = self._gerar("4.4", par("novo", "observacao_clinica", texto=padrao))
        sistema, conteudo = gerar.call_args.args[:2]
        self.assertIn("Ao longo das sessões, [nome] apresentou uma postura colaborativa", sistema)
        self.assertIn("Anamnese anotada de Ligia", conteudo)  # de onde sai o nome que entra no lugar de [nome]
        # A mensagem vazia vira o pedido da seção, que fica na conversa e chega à IA e à conferência.
        pedido = self.laudo.mensagens.get(secao="4.4", papel=Mensagem.USUARIA).texto
        self.assertEqual(pedido, "Escreva a observação clínica com o que eu contei nesta conversa. Se a seção ainda não tem texto e eu não contei nada, use o texto padrão.")
        self.assertIn(pedido, conteudo)
        instrucao, material = self.verificar.call_args.args[:2]
        self.assertIn("não precisa de apoio quando a psicóloga pediu o padrão", instrucao)
        self.assertIn(pedido, material)
        tela = self.client.get(f"/laudos/{self.laudo.id}/secao/4.4/")
        self.assertContains(tela, padrao)
        self.assertNotContains(tela, "Bloco com menos de")  # o padrão é curto e não é resumo excessivo

    def test_D004_CA2_observacao_com_anotacoes_leva_o_que_ela_contou(self):
        notas = "Chegou agitado, precisou de pausas e falou de forma acelerada."
        gerar = self._gerar("4.4", par("novo", "observacao_clinica", texto="Texto com a agitação."), texto=notas)
        self.assertIn(notas, gerar.call_args.args[1])
        self.assertIn(notas, self.verificar.call_args.args[1])
        self.assertNotIn(secoes.OBSERVACAO.pedido_inicial, gerar.call_args.args[1])

    def test_D004_CA3_secoes_novas_viram_base_das_seguintes_sem_aviso_quando_faltam(self):
        self._gerar("2", par("novo", "demanda"))
        self._gerar("4.2", par("novo", "sono"))
        # Sem a 4.3 e a 4.4, a 5.1 não avisa que falta base nem fala delas à IA.
        self.assertNotContains(self.client.get(f"/laudos/{self.laudo.id}/secao/5.1/"), "ainda não foi escrita")
        conteudo = self._gerar("5.1", par("novo", "abertura")).call_args.args[1]
        self.assertNotIn(secoes.COMPLEMENTARES.titulo, conteudo)
        self.assertNotIn(secoes.OBSERVACAO.titulo, conteudo)
        self.assertNotIn("Ainda não escrita", conteudo)
        # Escritas, viram base da 5.1, da 5.2 e da 6, para a IA e para a conferência.
        self._gerar("4.3", par("novo", "escola", texto="A escola o descreve como participativo."), texto="notas da escola")
        self._gerar("4.4", par("novo", "observacao_clinica", texto="Mostrou-se colaborativa nas sessões."))
        for chave, tipo in (("5.1", "contraste"), ("5.2", "diagnostico"), ("6", "psicologia")):
            gerar = self._gerar(chave, par("novo", tipo))
            for recebido in (gerar.call_args.args[1], self.verificar.call_args.args[1]):
                self.assertIn("A escola o descreve como participativo.", recebido, chave)
                self.assertIn("Mostrou-se colaborativa nas sessões.", recebido, chave)

    def test_dados_antigos_ficam_na_4_2(self):
        p = Paragrafo.objects.create(laudo=self.laudo, tema="sono")
        self.assertEqual(p.secao, "4.2")

    def test_esquemas_das_secoes_sao_aceitos_no_modo_estrito(self):
        from openai.lib._pydantic import to_strict_json_schema

        for s in secoes.SECOES:
            esquema = to_strict_json_schema(gemini.esquema_resposta(s.chave))
            self.assertEqual(set(esquema["properties"]), {"mensagem", "paragrafos", "remover"})


class SegundoPlanoTestes(TestCase):
    def setUp(self):
        self.dona = usuaria()
        self.client.force_login(self.dona)
        self.laudo = Laudo.objects.create(dono=self.dona, paciente="Ana", anamnese="Sono: insônia.")
        self.url = f"/laudos/{self.laudo.id}/secao/4.2/"

    @override_settings(IA_EM_SEGUNDO_PLANO=True)
    def test_envio_responde_na_hora_e_roda_numa_thread(self):
        with mock.patch("threading.Thread") as Thread:
            r = self.client.post(self.url + "mensagem/", {"texto": ""}, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        msg = self.laudo.mensagens.get()
        self.assertTrue(msg.pendente)
        self.assertEqual(Thread.call_args.kwargs["args"], (msg.id,))
        Thread.return_value.start.assert_called_once()
        self.assertEqual(self.client.get(self.url + "andamento/").json()["pendente"], True)
        self.assertContains(self.client.get(self.url), 'data-pendente="1"')

    @override_settings(IA_EM_SEGUNDO_PLANO=True)
    def test_segundo_envio_durante_a_geracao_e_recusado(self):
        Mensagem.objects.create(laudo=self.laudo, secao="4.2", papel=Mensagem.USUARIA, texto="gere", pendente=True)
        with mock.patch("threading.Thread") as Thread:
            r = self.client.post(self.url + "mensagem/", {"texto": "de novo"}, content_type="application/json")
        self.assertEqual(r.status_code, 409)
        Thread.assert_not_called()
        self.assertEqual(self.laudo.mensagens.count(), 1)

    def test_geracao_interrompida_vira_erro_depois_do_prazo(self):
        from django.utils import timezone

        velha = Mensagem.objects.create(laudo=self.laudo, secao="4.2", papel=Mensagem.USUARIA, texto="gere", pendente=True)
        Mensagem.objects.filter(id=velha.id).update(criado_em=timezone.now() - servico.PRAZO_DA_GERACAO * 2)
        self.assertEqual(self.client.get(self.url + "andamento/").json()["pendente"], False)
        self.assertEqual(self.laudo.mensagens.get(papel=Mensagem.IA).erro, servico.ERRO_INTERROMPIDA)

    @override_settings(IA_EM_SEGUNDO_PLANO=True)
    def test_thread_responde_e_libera_a_mensagem(self):
        msg = Mensagem.objects.create(laudo=self.laudo, secao="4.2", papel=Mensagem.USUARIA, texto="gere", pendente=True)
        with mock.patch.object(gemini, "gerar", return_value=resposta(par("novo", "sono"))), \
             mock.patch.object(gemini, "verificar", return_value=verificacao()), \
             mock.patch("django.db.connections.close_all"):
            servico._responder_em_thread(msg.id)
        msg.refresh_from_db()
        self.assertFalse(msg.pendente)
        self.assertEqual([p.tema for p in self.laudo.paragrafos_atuais()], ["sono"])


class RetomadaTestes(TestCase):
    """Geração que parou de dar sinal de vida (servidor reiniciou no meio) é retomada pela consulta da tela."""

    def setUp(self):
        self.dona = usuaria()
        self.client.force_login(self.dona)
        self.laudo = Laudo.objects.create(dono=self.dona, paciente="Ana", anamnese="Sono: insônia.")
        self.url = f"/laudos/{self.laudo.id}/secao/4.2/andamento/"

    def pendente(self, sem_sinal_ha, tentativas=1):
        from django.utils import timezone

        msg = Mensagem.objects.create(laudo=self.laudo, secao="4.2", papel=Mensagem.USUARIA, texto="gere", pendente=True)
        Mensagem.objects.filter(id=msg.id).update(vivo_em=timezone.now() - sem_sinal_ha, tentativas=tentativas)
        return msg

    @override_settings(IA_EM_SEGUNDO_PLANO=True)
    def test_geracao_parada_e_retomada(self):
        msg = self.pendente(servico.SEM_SINAL * 2)
        with mock.patch("threading.Thread") as Thread:
            self.assertEqual(self.client.get(self.url).json()["pendente"], True)
            self.client.get(self.url)  # a segunda consulta vê o sinal novo e não dispara de novo
        Thread.assert_called_once()
        self.assertEqual(Thread.call_args.kwargs["args"], (msg.id,))
        msg.refresh_from_db()
        self.assertEqual(msg.tentativas, 2)
        self.assertTrue(msg.pendente)

    @override_settings(IA_EM_SEGUNDO_PLANO=True)
    def test_geracao_com_sinal_recente_nao_e_retomada(self):
        self.pendente(servico.BATIMENTO)
        with mock.patch("threading.Thread") as Thread:
            self.assertEqual(self.client.get(self.url).json()["pendente"], True)
        Thread.assert_not_called()

    @override_settings(IA_EM_SEGUNDO_PLANO=True)
    def test_depois_das_tentativas_vira_erro(self):
        self.pendente(servico.SEM_SINAL * 2, tentativas=servico.TENTATIVAS_MAXIMAS)
        with mock.patch("threading.Thread") as Thread:
            self.assertEqual(self.client.get(self.url).json()["pendente"], False)
        Thread.assert_not_called()
        self.assertEqual(self.laudo.mensagens.get(papel=Mensagem.IA).erro, servico.ERRO_INTERROMPIDA)

    @override_settings(IA_EM_SEGUNDO_PLANO=True)
    def test_mensagem_nova_ja_nasce_com_sinal_de_vida(self):
        with mock.patch("threading.Thread"):
            self.client.post(f"/laudos/{self.laudo.id}/secao/4.2/mensagem/", {"texto": ""}, content_type="application/json")
        msg = self.laudo.mensagens.get()
        self.assertIsNotNone(msg.vivo_em)
        self.assertEqual(msg.tentativas, 1)


class ResistenciaTestes(TestCase):
    def setUp(self):
        self.dona = usuaria()
        self.client.force_login(self.dona)
        self.laudo = Laudo.objects.create(dono=self.dona, paciente="Ana", anamnese="Sono: insônia.")
        p = Paragrafo.objects.create(laudo=self.laudo, secao="4.2", tema="sono")
        self.versao = Versao.objects.create(paragrafo=p, numero=1, texto="Texto.", origem=Versao.GERACAO)

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=True, ALLOWED_HOSTS=["site.exemplo"])
    def test_saude_responde_sem_login_https_nem_host(self):
        self.client.logout()
        r = self.client.get("/saude/", HTTP_HOST="10.0.0.5:10000")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"ok": True})

    def test_saude_nao_consulta_o_banco(self):
        # O Render bate aqui o dia inteiro; uma consulta por batida não deixa o Neon dormir.
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        self.client.logout()
        with CaptureQueriesContext(connection) as consultas:
            self.client.get("/saude/")
        self.assertEqual(len(consultas), 0)

    def test_edicao_reenviada_nao_cria_outra_versao(self):
        for _ in range(2):
            r = self.client.post(f"/versoes/{self.versao.id}/editar/", {"texto": "Novo."}, content_type="application/json")
            self.assertEqual(r.status_code, 200)
        self.assertEqual(self.versao.paragrafo.versoes.count(), 2)

    def test_avaliacao_reenviada_conta_uma_vez(self):
        for _ in range(2):
            self.client.post(
                f"/versoes/{self.versao.id}/avaliar/", {"tipo": "deslike", "motivos": ["curto"]}, content_type="application/json"
            )
        self.assertEqual(Avaliacao.objects.count(), 1)

    def test_queda_de_conexao_com_a_ia_e_passageira(self):
        class APIConnectionError(Exception):
            pass

        class APITimeoutError(APIConnectionError):
            pass

        self.assertEqual(gemini._classificar(APIConnectionError("Connection error.")), (False, True))
        self.assertEqual(gemini._classificar(APITimeoutError("Request timed out.")), (False, False))


class PerfilEExemplosTestes(TestCase):
    def test_faixa_e_queixas(self):
        from . import perfil

        self.assertEqual(perfil.faixa("Idade: 9 anos. A professora relata..."), "crianca")
        self.assertEqual(perfil.faixa("Trabalha e faz faculdade; a esposa conta..."), "adulto")
        self.assertEqual(perfil.queixas("Suspeita de TEA e sintomas ansiosos"), ["ansiedade", "tea"])

    def test_estilo_escolhe_seccoes_inteiras_dos_casos_mais_parecidos(self):
        perfis = {
            "Criança TDAH": {"faixa": "crianca", "queixas": ["tdah"]},
            "Adulto TEA": {"faixa": "adulto", "queixas": ["tea"]},
            "Adulto TEA e ansiedade": {"faixa": "adulto", "queixas": ["ansiedade", "tea"]},
            "Adulto humor": {"faixa": "adulto", "queixas": ["humor"]},
            "Criança aprendizagem": {"faixa": "crianca", "queixas": ["aprendizagem"]},
        }
        for grupo, p in perfis.items():
            Exemplo.objects.create(fonte=Exemplo.LAUDO_BASE, secao="4.2", tema="", texto=f"texto {grupo}", grupo=grupo, perfil=p)
        escolhidos = exemplos.estilo("4.2", {"faixa": "adulto", "queixas": ["tea", "ansiedade"]})
        self.assertEqual(len(escolhidos), exemplos.MAXIMO_LAUDOS_BASE)
        self.assertEqual(list(escolhidos)[:2], ["Adulto TEA e ansiedade", "Adulto TEA"])
        self.assertNotIn("Criança aprendizagem", escolhidos)

    def test_pares_do_gemini_entram_e_a_mesma_faixa_vem_primeiro(self):
        dona = usuaria()
        Exemplo.objects.create(fonte=Exemplo.GEMINI, dono=dona, secao="4.2", tema="sono", trecho_origem="n",
                               texto="adulto", perfil={"faixa": "adulto"})
        Exemplo.objects.create(fonte=Exemplo.GEMINI, dono=dona, secao="4.2", tema="sono", trecho_origem="n",
                               texto="criança", perfil={"faixa": "crianca"})
        Exemplo.objects.create(fonte=Exemplo.GEMINI, dono=dona, secao="4.2", tema="sono", trecho_origem="n",
                               texto="criança 2", perfil={"faixa": "crianca"})
        textos = [p["texto"] for p in exemplos.pares([dona], "4.2", ["sono"], "adulto")]
        self.assertEqual(textos[0], "adulto")
        self.assertEqual(len(textos), exemplos.configuracao().por_tema)
        self.assertEqual(exemplos.pares([usuaria("bia")], "4.2"), [])

    def test_carregar_exemplos_no_formato_novo(self):
        import json
        import tempfile
        from pathlib import Path
        from laudos.management.commands import carregar_exemplos

        dados = {"laudo_01": {"nome": "Laudo 1 (adulto)", "perfil": {"faixa": "adulto", "queixas": ["tea"]},
                              "secoes": {"4.2": [{"tema": "", "texto": "seção inteira"}], "2": [{"texto": "demanda"}]}}}
        with tempfile.TemporaryDirectory() as pasta:
            arquivo = Path(pasta) / "laudos_base.json"
            arquivo.write_text(json.dumps(dados), encoding="utf-8")
            with mock.patch.object(carregar_exemplos, "ARQUIVO_REAL", arquivo):
                call_command("carregar_exemplos", stdout=io.StringIO())
        ex = Exemplo.objects.get(secao="4.2")
        self.assertEqual((ex.grupo, ex.texto, ex.perfil["faixa"]), ("Laudo 1 (adulto)", "seção inteira", "adulto"))
        self.assertEqual(Exemplo.objects.count(), 2)


class LaudosBaseTestes(TestCase):
    def test_secao_e_achada_pelo_titulo_e_nao_pelo_numero(self):
        from . import laudos_base

        self.assertEqual(laudos_base.secao_do_titulo("4.1 HISTÓRIA CLÍNICA"), "4.2")
        self.assertIsNone(laudos_base.secao_do_titulo("4.2 OBSERVAÇÕES DO COMPORTAMENTO"))
        # Títulos do modelo novo de laudo, em que a anamnese já é a 4.2.
        self.assertEqual(laudos_base.secao_do_titulo("4.2 DADOS DA ENTREVISTA DE ANAMNESE"), "4.2")
        self.assertEqual(laudos_base.secao_do_titulo("4.3 DADOS COMPLEMENTARES E ENTREVISTAS CLÍNICAS"), "4.3")
        self.assertEqual(laudos_base.secao_do_titulo("4.4 DADOS DA OBSERVAÇÃO CLÍNICA"), "4.4")
        self.assertEqual(laudos_base.secao_do_titulo("2. DESCRIÇÃO DA DEMANDA"), "2")
        self.assertEqual(laudos_base.secao_do_titulo("6. RECOMENDAÇÕES E ENCAMINHAMENTOS"), "6")

    def test_secoes_divide_a_conclusao_e_ignora_rodape(self):
        from . import laudos_base

        paginas = [[
            "2. DESCRIÇÃO DA DEMANDA",
            "A avaliação foi solicitada pela mãe.",
            "4.1 HISTÓRIA CLÍNICA",
            "▪ Gestação/Parto: sem intercorrências.",
            "▪ Queixas principais: No que se refere ao sono, relata",
            " insônia desde a infância.",
            "      Quanto à rotina, menciona atrasos.",
            "4.2 OBSERVAÇÕES DO COMPORTAMENTO",
            "Colaborou bem.",
            "5. CONCLUSÃO",
            "Com base nos testes, a atenção ficou preservada.",
            "      Levando-se em conta os critérios diagnósticos do DSM-5-TR, fica estabelecido.",
            "3 de 18",
        ]]
        secoes_ = laudos_base.secoes(paginas)
        self.assertEqual(secoes_["2"], ["A avaliação foi solicitada pela mãe."])
        self.assertEqual(secoes_["4.2"], [
            "- Gestação/Parto: sem intercorrências.",
            "- Queixas principais: No que se refere ao sono, relata insônia desde a infância.",
            "Quanto à rotina, menciona atrasos.",
        ])
        self.assertEqual(secoes_["5.1"], ["Com base nos testes, a atenção ficou preservada."])
        self.assertIn("DSM-5-TR", secoes_["5.2"][0])
        self.assertNotIn("Colaborou", " ".join(sum(secoes_.values(), [])))

    def test_anonimizacao_troca_paciente_familiar_e_profissional(self):
        from . import laudos_base

        ident = {"nome": "Joana Pereira da Costa", "sexo": "F", "idade": 30}
        textos = [
            "Rosa Maria, mãe de Joana, relata que Joana Pereira dorme mal. A adaptação foi considerada boa por Rosa Maria.",
            "- Profissional que acompanha: Psiquiatra Carlos Alberto Souza – CRM 12345 (cerca de 2 anos).",
        ]
        anonimos, trocas = laudos_base.anonimizar(textos, ident, "Helena")
        self.assertEqual(anonimos[0], "A mãe relata que Helena dorme mal. A adaptação foi considerada boa pela mãe.")
        self.assertEqual(anonimos[1], "- Profissional que acompanha: Psiquiatra (cerca de 2 anos).")
        for nome in ("Joana", "Rosa", "Carlos", "12345"):
            self.assertNotIn(nome, " ".join(anonimos))

    def test_paciente_nao_vira_parente_por_aposto(self):
        from . import laudos_base

        ident = {"nome": "Pedro Alves", "sexo": "M", "idade": 30}
        anonimos, _ = laudos_base.anonimizar(["Segundo o irmão, Pedro dorme mal. Pedro estuda."], ident, "Bruno")
        self.assertEqual(anonimos[0], "Segundo o irmão, Bruno dorme mal. Bruno estuda.")


class ImportarGeminiTestes(TestCase):
    def test_importa_so_os_aprovados_na_revisao_e_e_idempotente(self):
        import json
        import tempfile
        from pathlib import Path

        dona = usuaria()
        linhas = [
            {"id": "c1", "secao": "4.2", "tema": "sono", "faixa": "adulto", "texto": "Texto bom.", "trecho_origem": "nota", "decisao": "manter"},
            {"id": "c2", "secao": "6", "tema": "psicologia", "faixa": "crianca", "texto": "Outro.", "trecho_origem": "", "decisao": "corrigir"},
            {"id": "c3", "secao": "4.2", "tema": "sono", "faixa": "adulto", "texto": "Ruim.", "trecho_origem": "x", "decisao": "descartar"},
        ]
        with tempfile.TemporaryDirectory() as pasta:
            arquivo = Path(pasta) / "revisados.jsonl"
            arquivo.write_text("\n".join(json.dumps(l) for l in linhas), encoding="utf-8")
            for _ in range(2):
                call_command("importar_gemini", str(arquivo), usuario="ana", stdout=io.StringIO())
        self.assertEqual(sorted(Exemplo.objects.values_list("grupo", flat=True)), ["c1", "c2"])
        self.assertEqual(exemplos.pares([dona], "4.2", ["sono"], "adulto")[0]["texto"], "Texto bom.")


class EscolhaDoModeloTestes(TestCase):
    def setUp(self):
        self.dona = usuaria()
        self.client.force_login(self.dona)
        self.laudo = Laudo.objects.create(dono=self.dona, paciente="Ana", anamnese="Sono: insônia.")
        self.url = f"/laudos/{self.laudo.id}/secao/4.2/"

    @override_settings(IA_MODELOS=[("gpt-6-sol", "Melhor"), ("gpt-6-luna", "Barato")], OPENAI_RACIOCINIO="medium")
    def test_tela_mostra_os_modelos_e_a_escolha_chega_na_ia(self):
        self.assertContains(self.client.get(self.url), '<option value="gpt-6-luna">')
        with mock.patch.object(gemini, "gerar", return_value=resposta(par("novo", "sono"))) as gerar, \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            r = self.client.post(self.url + "mensagem/", {"texto": "", "modelo": "gpt-6-luna", "pensar": False},
                                 content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(gerar.call_args.args[3], ("gpt-6-luna", "none"))
        ia = self.laudo.mensagens.get(papel=Mensagem.IA)
        self.assertEqual(ia.modelo, "gpt-6-luna, sem pensar")
        self.assertContains(self.client.get(self.url), "Escrito com gpt-6-luna, sem pensar")

    @override_settings(IA_MODELOS=[("gpt-6-sol", "Melhor")], OPENAI_RACIOCINIO="high")
    def test_modelo_fora_da_lista_cai_no_padrao(self):
        self.assertEqual(gemini.escolha_valida("gpt-qualquer", True), ("", "high"))
        self.assertEqual(gemini.escolha_valida("gpt-6-sol", False), ("gpt-6-sol", "none"))

    @override_settings(IA_PROVEDOR="openai", OPENAI_API_KEY="teste", OPENAI_MODEL="gpt-4o-mini", OPENAI_RACIOCINIO="medium")
    def test_modelo_sem_raciocinio_tenta_de_novo_com_temperatura(self):
        import httpx2 as httpx  # o openai 3.x usa httpx2
        from openai import BadRequestError

        erro = BadRequestError("Unsupported parameter: 'reasoning_effort'",
                               response=httpx.Response(400, request=httpx.Request("POST", "http://x")), body=None)
        ok = mock.MagicMock(choices=[mock.MagicMock(message=mock.MagicMock(
            content='{"mensagem": "", "paragrafos": [], "remover": []}', refusal=None))])
        cliente = mock.MagicMock()
        cliente.chat.completions.parse.side_effect = [erro, ok]
        with mock.patch("openai.OpenAI", return_value=cliente):
            gemini.gerar("s", "c", "4.2")
        kwargs = cliente.chat.completions.parse.call_args.kwargs
        self.assertIn("temperature", kwargs)
        self.assertNotIn("reasoning_effort", kwargs)

    def test_resposta_que_chega_depois_do_prazo_e_descartada(self):
        msg = Mensagem.objects.create(laudo=self.laudo, secao="4.2", papel=Mensagem.USUARIA, texto="gere", pendente=True)
        Mensagem.objects.filter(id=msg.id).update(pendente=False)  # o prazo venceu e a tela já mostrou o erro
        with mock.patch.object(gemini, "gerar", return_value=resposta(par("novo", "sono"))), \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            self.assertIsNone(servico.responder(msg))
        self.assertEqual(Paragrafo.objects.count(), 0)

    def test_pendencia_vencida_gera_um_erro_so(self):
        from django.utils import timezone

        velha = Mensagem.objects.create(laudo=self.laudo, secao="4.2", papel=Mensagem.USUARIA, texto="gere", pendente=True)
        Mensagem.objects.filter(id=velha.id).update(criado_em=timezone.now() - servico.PRAZO_DA_GERACAO * 2)
        servico.em_andamento(self.laudo, "4.2")
        servico.em_andamento(self.laudo, "4.2")
        self.assertEqual(self.laudo.mensagens.filter(erro=servico.ERRO_INTERROMPIDA).count(), 1)


class ConferenciaNoCodigoTestes(TestCase):
    def setUp(self):
        self.dona = usuaria()
        self.laudo = Laudo.objects.create(dono=self.dona, paciente="Ana", anamnese="Social: poucos amigos. Sono: dorme mal.")

    def _rodar(self, *respostas, texto=""):
        with mock.patch.object(gemini, "gerar", side_effect=list(respostas)) as gerar, \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            servico.processar_mensagem(self.laudo, texto)
        return gerar

    def test_tema_repetido_na_resposta_vira_um_paragrafo_e_e_costurado(self):
        primeira = resposta(par("novo", "social", texto="Ana tem poucos amigos."), par("novo", "sono"),
                            par("novo", "social", texto="Prefere ficar em casa."))
        costurada = resposta(par("N1", "social", texto="Ana tem poucos amigos e prefere ficar em casa."))
        gerar = self._rodar(primeira, costurada)
        self.assertEqual([p.tema for p in self.laudo.paragrafos_atuais()], ["social", "sono"])
        self.assertIn("juntou parágrafos do mesmo tema", gerar.call_args_list[1].args[1])
        self.assertIn("Ana tem poucos amigos. Prefere ficar em casa.", gerar.call_args_list[1].args[1])
        self.assertEqual(Paragrafo.objects.get(tema="social").versao_atual().texto, "Ana tem poucos amigos e prefere ficar em casa.")

    def test_bloco_novo_de_tema_existente_entra_no_paragrafo_que_ja_existe(self):
        self._rodar(resposta(par("novo", "social", texto="Ana tem poucos amigos."), par("novo", "sono")))
        social = Paragrafo.objects.get(tema="social")
        costurada = resposta(par(f"P{social.id}", "social", texto="Ana tem poucos amigos e evita festas.", modo="ajuste"))
        self._rodar(resposta(par("novo", "social", texto="Evita festas.", modo="ajuste")), costurada, texto="inclua as festas")
        self.assertEqual(Paragrafo.objects.filter(tema="social", ativo=True).count(), 1)
        self.assertEqual(social.versao_atual().texto, "Ana tem poucos amigos e evita festas.")

    def test_palavra_proibida_pede_reescrita_e_o_que_sobra_vira_aviso(self):
        ruim = resposta(par("novo", "sono", texto="Ana tem paixão por dormir tarde. " + TEXTO_LONGO))
        gerar = self._rodar(ruim, ruim)
        self.assertIn("Não use paixão", gerar.call_args_list[1].args[1])
        self.assertTrue(any("paixão" in e for e in Versao.objects.get().estilo))

    def test_aspas_que_sobram_saem_pelo_codigo(self):
        com_aspas = resposta(par("novo", "sono", texto='Ana diz "durmo mal" desde sempre. ' + TEXTO_LONGO))
        self._rodar(com_aspas, com_aspas)
        versao = Versao.objects.get()
        self.assertNotIn('"', versao.texto)
        self.assertFalse(any("aspas" in e for e in versao.estilo))

    def test_verbo_repetido_e_voz_da_avaliadora_sao_apontados(self):
        from . import conferencia

        bloco = par("N1", "social", texto="Ana relata poucos amigos. Relata também timidez, o que sugere ansiedade.")
        pedidos = conferencia.problemas_de_estilo(secoes.ANAMNESE, [bloco], "")["N1"]
        self.assertTrue(any("relata" in p for p in pedidos))
        self.assertTrue(any("o que sugere" in p for p in pedidos))

    def test_paragrafo_picotado_pede_frases_encadeadas(self):
        from . import conferencia

        picotado = par("N1", "social", texto=(
            "No que se refere à socialização, Ana teve poucos amigos na infância. Brincava sozinha no recreio. "
            "Informa que tentou brincar com uma vizinha. Não conseguia criar diálogos. "
            "Refere que o primeiro grupo surgiu no ensino médio. Sentia-se acolhida ali. Relata que o grupo se desfez."
        ))
        pedidos = conferencia.problemas_de_estilo(secoes.ANAMNESE, [picotado], "")["N1"]
        self.assertTrue(any("picotado" in p for p in pedidos))

    def test_paragrafo_encadeado_como_o_dela_passa(self):
        from . import conferencia

        encadeado = par("N1", "social", texto=(
            "No que se refere à socialização, relatos de Ana e de sua mãe indicam desafios vivenciados desde a infância, "
            "fase em que exibia comportamento retraído e demonstrava reduzido interesse por interações entre pares. "
            "A paciente recorda tentativas de atividades lúdicas com uma vizinha, embora sem sucesso na formulação de "
            "diálogos imaginários nas brincadeiras. Informa que a primeira aproximação com colegas ocorreu apenas no ensino "
            "médio, inserida em um grupo no qual se sentia acolhida pela ausência de julgamentos, relação sem manutenção "
            "posterior. Em decorrência dessas características, menciona que a mãe procurou atendimento psiquiátrico, "
            "resultando na prescrição de medicações."
        ))
        self.assertEqual(conferencia.problemas_de_estilo(secoes.ANAMNESE, [encadeado], ""), {})

    def test_linhas_de_dados_curtas_nao_contam_como_picotadas(self):
        from . import conferencia

        dados = par("N1", "saude", texto="- Saúde: Asma. Rinite. Dorme mal. Sem cirurgias.")
        self.assertEqual(conferencia.problemas_de_estilo(secoes.ANAMNESE, [dados], ""), {})

    def test_intensificador_so_passa_se_estiver_nas_anotacoes(self):
        from . import conferencia

        bloco = par("N1", "sono", texto="Ana tem insônia severa.")
        self.assertIn("N1", conferencia.problemas_de_estilo(secoes.ANAMNESE, [bloco], "dorme mal"))
        self.assertEqual(conferencia.problemas_de_estilo(secoes.ANAMNESE, [bloco], "insônia severa"), {})

    def test_texto_que_ela_mandou_revisar_nao_passa_pelas_regras(self):
        from . import conferencia

        dela = par("N1", "sono", texto="Ana tem paixão por dormir.", modo="revisao", base="Ana tem paixão por dormir.")
        self.assertEqual(conferencia.problemas_de_estilo(secoes.ANAMNESE, [dela], ""), {})


def palavras(prefixo, n=100):
    return " ".join(f"{prefixo}{i}" for i in range(n))


class AprendizadoTestes(TestCase):
    def setUp(self):
        self.dona = usuaria()
        self.laudo = Laudo.objects.create(dono=self.dona, paciente="Ana", anamnese="Sono: insônia.")
        self.outro = Laudo.objects.create(dono=self.dona, paciente="Bia", anamnese="Sono: insônia.")

    def _par(self, tema, texto, minutos=0, laudo=None):
        versao = None
        if laudo:
            p = Paragrafo.objects.create(laudo=laudo, tema=tema)
            versao = Versao.objects.create(paragrafo=p, numero=1, texto=texto, origem=Versao.GERACAO)
        ex = Exemplo.objects.create(
            fonte=Exemplo.LIKE if versao else Exemplo.GEMINI, dono=self.dona, secao="4.2", tema=tema,
            trecho_origem="nota", texto=texto, versao=versao,
        )
        Exemplo.objects.filter(id=ex.id).update(criado_em=timezone.now() - timedelta(minutes=minutos))

    def _corrigido(self, laudo, tema, ia, ela, motivos=(), minutos=0, reedicao=None):
        p = Paragrafo.objects.create(laudo=laudo, tema=tema)
        v1 = Versao.objects.create(paragrafo=p, numero=1, texto=ia, origem=Versao.GERACAO)
        if motivos:
            Avaliacao.objects.create(versao=v1, tipo="deslike", motivos=list(motivos), autor=self.dona)
        v2 = Versao.objects.create(paragrafo=p, numero=2, texto=ela, origem=Versao.EDICAO, autor=self.dona)
        ultima = v2
        if reedicao:
            ultima = Versao.objects.create(paragrafo=p, numero=3, texto=reedicao, origem=Versao.EDICAO, autor=self.dona)
        Versao.objects.filter(id=ultima.id).update(criado_em=timezone.now() - timedelta(minutes=minutos))
        return p

    def test_rodizio_cobre_todos_os_temas_antes_de_repetir(self):
        for i in range(4):
            self._par("sono", f"sono {i}", minutos=i)
        self._par("social", "social", minutos=10)
        self._par("escola", "escola", minutos=20)
        com_rodizio = exemplos.Configuracao(por_tema=3, maximo=4, rodizio=True, correcoes=0)
        sem_rodizio = exemplos.Configuracao(por_tema=3, maximo=4, rodizio=False, correcoes=0)
        self.assertEqual([p["texto"] for p in exemplos.pares([self.dona], config=com_rodizio)], ["sono 0", "social", "escola", "sono 1"])
        self.assertEqual([p["texto"] for p in exemplos.pares([self.dona], config=sem_rodizio)], ["sono 0", "sono 1", "sono 2", "social"])

    def test_configuracao_vem_do_ambiente_e_o_padrao_e_o_original(self):
        self.assertEqual(exemplos.configuracao(), exemplos.CONFIGURACOES["A"])
        self.assertEqual(exemplos.CONFIGURACOES["A"], exemplos.Configuracao(por_tema=2, maximo=16, rodizio=False, correcoes=0))
        with override_settings(EXEMPLOS_CONFIG="C"):
            self.assertEqual(exemplos.configuracao().correcoes, 8)

    def test_o_proprio_laudo_nao_serve_de_exemplo(self):
        self._par("sono", "deste laudo", laudo=self.laudo)
        self._par("sono", "de outro laudo", laudo=self.outro)
        self._par("sono", "do gemini")
        textos = {p["texto"] for p in exemplos.pares([self.dona], laudo=self.laudo)}
        self.assertEqual(textos, {"de outro laudo", "do gemini"})
        self._corrigido(self.laudo, "sono", palavras("a"), palavras("b"))
        self.assertEqual(exemplos.correcoes([self.dona], laudo=self.laudo), [])
        self.assertEqual(len(exemplos.correcoes([self.dona], laudo=self.outro)), 1)

    def test_correcoes_uma_por_tema_sem_edicao_pequena_e_com_motivos(self):
        self._corrigido(self.outro, "sono", palavras("a"), palavras("b"), motivos=["rebuscado", "curto"], minutos=1)
        self._corrigido(self.outro, "sono", palavras("c"), palavras("d"), minutos=30)  # mais antiga do mesmo tema
        quase_igual = palavras("e", 97) + " x y z"
        self._corrigido(self.outro, "social", palavras("e"), quase_igual)  # mudou 3%: fica de fora
        self._corrigido(self.outro, "escola", palavras("f"), palavras("g"), reedicao=palavras("h"), minutos=5)
        resultado = exemplos.correcoes([self.dona], maximo=8)
        self.assertEqual([c["tema"] for c in resultado], ["sono", "escola"])
        self.assertEqual(resultado[0]["ia"], palavras("a"))
        self.assertEqual(resultado[0]["motivos"], ["Rebuscado", "Ficou curto"])
        self.assertEqual((resultado[1]["ia"], resultado[1]["ela"]), (palavras("f"), palavras("h")))
        self.assertEqual(len(exemplos.correcoes([self.dona], maximo=1)), 1)
        self.assertEqual([c["tema"] for c in exemplos.correcoes([self.dona], temas_presentes=["escola"])], ["escola"])

    def test_prompt_so_traz_correcoes_quando_ha(self):
        sem = prompt.instrucao_sistema(secoes.ANAMNESE, {}, [])
        self.assertNotIn("Correções que ela fez", sem)
        com = prompt.instrucao_sistema(
            secoes.ANAMNESE, {}, [], correcoes=[{"tema": "sono", "ia": "antes", "ela": "depois", "motivos": ["Rebuscado"]}]
        )
        self.assertIn("Correções que ela fez", com)
        self.assertIn("O que ela achou ruim: rebuscado", com)
        self.assertIn("A IA escreveu:\nantes\n\nEla corrigiu para:\ndepois", com)

    def test_preparar_usa_a_configuracao_escolhida(self):
        self._corrigido(self.outro, "sono", palavras("a"), palavras("b"))
        padrao, *_ = servico.preparar(self.laudo, secoes.ANAMNESE, "Escreva.", do_zero=True)
        self.assertNotIn("Correções que ela fez", padrao)
        com, *_ = servico.preparar(self.laudo, secoes.ANAMNESE, "Escreva.", do_zero=True, config="C")
        self.assertIn("Correções que ela fez", com)
        self.assertIn(palavras("b"), com)

    def test_edicoes_por_mes_mede_quanto_ela_corrigiu(self):
        self._corrigido(self.laudo, "sono", palavras("a"), palavras("b"))  # reescreveu tudo
        self._corrigido(self.laudo, "social", palavras("c"), palavras("c", 90) + " " + palavras("z", 10))  # mudou 10%
        p = Paragrafo.objects.create(laudo=self.laudo, tema="escola")
        Versao.objects.create(paragrafo=p, numero=1, texto="aprovado sem editar", origem=Versao.GERACAO)
        Paragrafo.objects.create(laudo=self.outro, tema="lazer").versoes.create(numero=1, texto="só dela", origem=Versao.EDICAO)
        mes = timezone.now().strftime("%Y-%m")
        self.assertEqual(exemplos.edicoes_por_mes(self.dona), [(mes, 3, 2, 67, 55)])
        self.client.force_login(self.dona)
        self.assertContains(self.client.get("/estatisticas/"), "55% do texto")

    def test_avaliar_geracao_compara_configuracoes(self):
        import tempfile
        from pathlib import Path

        p = Paragrafo.objects.create(laudo=self.laudo, tema="sono")
        Versao.objects.create(paragrafo=p, numero=1, texto=TEXTO_LONGO, origem=Versao.EDICAO)
        self._corrigido(self.outro, "sono", palavras("a"), palavras("b"))
        with tempfile.TemporaryDirectory() as pasta, \
                mock.patch.object(gemini, "gerar", return_value=resposta(par("N1", "sono"))) as gerar, \
                mock.patch.object(gemini, "verificar", return_value=verificacao()):
            saida = Path(pasta) / "rel.md"
            call_command(
                "avaliar_geracao", "--laudo", str(self.laudo.id), "--config", "A", "--config", "C",
                "--rodadas", "2", "--exemplos", "", "--saida", str(saida), stdout=io.StringIO(),
            )
            relatorio = saida.read_text(encoding="utf-8")
        self.assertIn("| A | 2 | 0 | 1.000 |", relatorio)
        self.assertIn("| C | 2 | 0 | 1.000 |", relatorio)
        self.assertIn("(config C, rodada 2)", relatorio)
        prompts = [chamada.args[0] for chamada in gerar.call_args_list]
        self.assertTrue(any("Correções que ela fez" in s for s in prompts))
        self.assertFalse(all("Correções que ela fez" in s for s in prompts))

    def test_avaliar_geracao_segue_quando_uma_geracao_falha(self):
        import tempfile
        from pathlib import Path

        p = Paragrafo.objects.create(laudo=self.laudo, tema="sono")
        Versao.objects.create(paragrafo=p, numero=1, texto=TEXTO_LONGO, origem=Versao.EDICAO)
        efeitos = [gemini.ErroGemini("tempo esgotado"), resposta(par("N1", "sono"))]
        with tempfile.TemporaryDirectory() as pasta, \
                mock.patch.object(gemini, "gerar", side_effect=efeitos), \
                mock.patch.object(gemini, "verificar", return_value=verificacao()):
            saida = Path(pasta) / "rel.md"
            call_command(
                "avaliar_geracao", "--laudo", str(self.laudo.id), "--config", "A", "--rodadas", "2",
                "--exemplos", "", "--saida", str(saida), stdout=io.StringIO(),
            )
            relatorio = saida.read_text(encoding="utf-8")
        self.assertIn("| A | 1 | 1 | 1.000 |", relatorio)
        self.assertIn("(config A, rodada 1): falhou", relatorio)


class InserirExcluirTestes(TestCase):
    def setUp(self):
        self.dona = usuaria()
        self.client.force_login(self.dona)
        self.laudo = Laudo.objects.create(dono=self.dona, paciente="Ana", anamnese="Sono: insônia. Irmãos: briga com a irmã.")
        self.p = {}
        for tema, posicao in [("gestacao", 0), ("sono", 0), ("ansiedade", 1), ("saude", 0)]:
            par_ = Paragrafo.objects.create(laudo=self.laudo, secao="4.2", tema=tema, posicao=posicao)
            Versao.objects.create(paragrafo=par_, numero=1, texto=f"Texto de {tema}.", origem=Versao.GERACAO)
            self.p[tema] = par_
        self.url = f"/laudos/{self.laudo.id}/secao/4.2/mensagem/"

    def _ordem(self):
        return [p.rotulo for p in self.laudo.paragrafos_atuais("4.2")]

    def _inserir(self, insercao, texto="", blocos=None, remover=None, chave="4.2"):
        blocos = blocos or (lambda: [par("N1", insercao.get("tema") or "outro", texto="Texto novo do tema.")])
        with mock.patch.object(gemini, "gerar", side_effect=lambda *a, **k: resposta(*blocos(), remover=remover)) as gerar, \
                mock.patch.object(gemini, "verificar", return_value=verificacao()):
            r = self.client.post(
                f"/laudos/{self.laudo.id}/secao/{chave}/mensagem/", {"texto": texto, "insercao": insercao},
                content_type="application/json",
            )
        return r, gerar

    def test_excluir_e_desfazer(self):
        sono = self.p["sono"]
        self.assertEqual(self.client.post(f"/paragrafos/{sono.id}/excluir/").status_code, 200)
        self.assertNotIn("Sono", self._ordem())
        self.assertNotIn("Texto de sono.", self.laudo.texto_secao("4.2"))
        self.client.post(f"/paragrafos/{sono.id}/restaurar/")
        self.assertIn("Sono", self._ordem())
        self.assertFalse(Avaliacao.objects.exists())  # excluir não é deslike

    def test_excluir_de_outra_usuaria_ou_com_ia_escrevendo(self):
        self.client.force_login(usuaria("bia"))
        self.assertEqual(self.client.post(f"/paragrafos/{self.p['sono'].id}/excluir/").status_code, 404)
        self.client.force_login(self.dona)
        Mensagem.objects.create(laudo=self.laudo, secao="4.2", papel=Mensagem.USUARIA, texto="ajuste", pendente=True,
                                vivo_em=timezone.now())
        self.assertEqual(self.client.post(f"/paragrafos/{self.p['sono'].id}/excluir/").status_code, 409)
        self.assertTrue(Paragrafo.objects.get(id=self.p["sono"].id).ativo)

    def test_inserir_tema_da_lista_na_posicao_sem_mexer_nos_outros(self):
        ansiedade = self.p["ansiedade"]
        r, gerar = self._inserir(
            {"tema": "social", "depois_de": self.p["sono"].id}, texto="use o que anotei sobre amigos",
            blocos=lambda: [par(f"P{ansiedade.id}", "ansiedade", texto="mexido"), par("N1", "social", texto="Vida social nova.")],
            remover=[f"P{self.p['sono'].id}"],
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._ordem(), ["- Gestação/Parto", "Sono", "Vida social", "Ansiedade", "- Saúde"])
        self.assertEqual(ansiedade.versoes.count(), 1)
        social = Paragrafo.objects.get(tema="social")
        self.assertEqual(social.versao_atual().texto, "Vida social nova.")
        pedida = Mensagem.objects.filter(papel=Mensagem.USUARIA).latest("id")
        self.assertEqual(pedida.texto, "Inserir o tema «Vida social» depois de «Sono». use o que anotei sobre amigos")
        self.assertIn("Ela inseriu pela tela um tema novo nesta seção: «Vida social»", gerar.call_args.args[1])

    def test_inserir_com_nome_proprio_no_inicio(self):
        r, _ = self._inserir({"tema": "", "titulo": "Relação com os irmãos"})
        self.assertEqual(r.status_code, 200)
        novo = Paragrafo.objects.get(titulo="Relação com os irmãos")
        self.assertEqual(novo.tema, "outro")
        self.assertEqual(self._ordem(), ["- Gestação/Parto", "Relação com os irmãos", "Sono", "Ansiedade", "- Saúde"])
        self.assertIn("assunto «Relação com os irmãos»", servico._estado_atual(self.laudo, secoes.ANAMNESE))
        self.assertContains(self.client.get(f"/laudos/{self.laudo.id}/secao/4.2/"), "Relação com os irmãos")
        # Um segundo tema com nome próprio também entra: outro pode repetir.
        r, _ = self._inserir({"titulo": "Relação com os avós", "depois_de": self.p["ansiedade"].id})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._ordem()[-2:], ["Relação com os avós", "- Saúde"])

    def test_inserir_abaixo_da_abertura_vai_para_o_inicio_e_abaixo_da_linha_vai_para_o_fim(self):
        self._inserir({"tema": "social", "depois_de": self.p["gestacao"].id})
        self.assertEqual(self._ordem()[1], "Vida social")
        self.assertIn("no início dos temas", Mensagem.objects.filter(papel=Mensagem.USUARIA).latest("id").texto)
        self._inserir({"tema": "humor", "depois_de": self.p["saude"].id})
        self.assertEqual(self._ordem()[-2:], ["Humor e regulação emocional", "- Saúde"])

    def test_inserir_recusa_tema_repetido_e_posicao_invalida(self):
        r, gerar = self._inserir({"tema": "sono"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Já existe um parágrafo de Sono", r.json()["erro"])
        outro = Laudo.objects.create(dono=self.dona, paciente="Bia", anamnese="x")
        alheio = Paragrafo.objects.create(laudo=outro, secao="4.2", tema="sono")
        r, _ = self._inserir({"tema": "social", "depois_de": alheio.id})
        self.assertEqual(r.status_code, 400)
        r, _ = self._inserir({"tema": "inexistente"})
        self.assertEqual(r.status_code, 400)
        gerar.assert_not_called()
        self.assertFalse(Paragrafo.objects.filter(tema="social").exists())

    def test_tela_desabilita_tema_que_ja_existe(self):
        tela = self.client.get(f"/laudos/{self.laudo.id}/secao/4.2/").content.decode()
        self.assertIn('<option value="sono" disabled>Sono (já existe)</option>', tela)
        self.assertIn('<option value="social">Vida social</option>', tela)
        self.assertIn(f'<option value="{self.p["sono"].id}">Depois de «Sono»</option>', tela)
        self.assertNotIn(f'<option value="{self.p["saude"].id}">', tela)

    def test_inserir_em_secao_de_ordem_fixa_vai_para_o_lugar_do_tipo(self):
        for tipo in ("psiquiatria", "escola"):
            par_ = Paragrafo.objects.create(laudo=self.laudo, secao="6", tema=tipo)
            Versao.objects.create(paragrafo=par_, numero=1, texto=f"Texto {tipo}.", origem=Versao.GERACAO)
        r, _ = self._inserir({"tema": "psicologia"}, chave="6")
        self.assertEqual(r.status_code, 200)
        self.assertEqual([p.tema for p in self.laudo.paragrafos_atuais("6")], ["psiquiatria", "psicologia", "escola"])

    def test_ia_que_nao_escreve_o_tema_novo_vira_erro(self):
        r, _ = self._inserir({"tema": "social"}, blocos=lambda: [par(f"P{self.p['sono'].id}", "sono", texto="mexido")])
        self.assertEqual(r.status_code, 200)
        self.assertIn("não escreveu o tema novo", Mensagem.objects.filter(papel=Mensagem.IA).latest("id").erro)
        self.assertEqual(self.p["sono"].versoes.count(), 1)


class PapeisTestes(TestCase):
    """Gestor avalia e forma o padrão; analista só escreve. O gestor alcança os laudos dos analistas dele."""

    def setUp(self):
        self.gestora = usuaria("amanda")
        self.analista = usuaria("bia", gestor=False, gestor_dela=self.gestora)
        self.outra_gestora = usuaria("carla")
        self.solto = usuaria("davi", gestor=False)  # analista sem gestor
        self.laudo = Laudo.objects.create(dono=self.analista, paciente="Paciente da Bia", anamnese="Sono: insônia.")
        self.paragrafo = Paragrafo.objects.create(laudo=self.laudo, tema="sono")
        self.versao = Versao.objects.create(
            paragrafo=self.paragrafo, numero=1, texto=palavras("ia"), trechos_origem=["insônia"], origem=Versao.GERACAO
        )
        self.url_secao = f"/laudos/{self.laudo.id}/secao/4.2/"

    def _post(self, url, **dados):
        return self.client.post(url, dados, content_type="application/json")

    def _prompt(self, laudo, config=None):
        return servico.preparar(laudo, secoes.ANAMNESE, "Escreva.", do_zero=True, config=config)[0]

    def test_quem_nao_tem_papel_e_analista(self):
        sem_papel = get_user_model().objects.create_user(username="eva", password="Senha-forte-123")
        self.assertFalse(papeis.eh_gestor(sem_papel))
        self.assertEqual(list(papeis.analistas_de(sem_papel)), [])
        self.assertEqual(set(papeis.gestores()), {self.gestora, self.outra_gestora})

    def test_analista_nao_avalia_nem_ve_os_botoes(self):
        self.client.force_login(self.analista)
        for tipo in ("like", "deslike"):
            r = self._post(f"/versoes/{self.versao.id}/avaliar/", tipo=tipo, motivos=["curto"])
            self.assertEqual(r.status_code, 403)
            self.assertIn("gestores", r.json()["erro"])
        self.assertEqual((Avaliacao.objects.count(), Exemplo.objects.count()), (0, 0))
        tela = self.client.get(self.url_secao)
        self.assertContains(tela, 'data-acao="editar"')
        self.assertContains(tela, 'id="caixa"')
        for ausente in ('data-acao="like"', 'data-acao="deslike"', "dialogo-deslike", "motivos-anteriores", "/estatisticas/"):
            self.assertNotContains(tela, ausente)
        self.assertRedirects(self.client.get("/estatisticas/"), "/")

    def test_edicao_de_analista_so_cria_a_versao(self):
        self.client.force_login(self.analista)
        r = self._post(f"/versoes/{self.versao.id}/editar/", texto=palavras("dela"), motivos=["curto"], comentario="x")
        self.assertEqual(r.status_code, 200)
        atual = self.paragrafo.versao_atual()
        self.assertEqual((atual.numero, atual.origem, atual.autor), (2, Versao.EDICAO, self.analista))
        self.assertEqual((Avaliacao.objects.count(), Exemplo.objects.count()), (0, 0))
        self.assertEqual(exemplos.correcoes(papeis.gestores()), [])

    def test_gestor_abre_os_laudos_dos_analistas_dele(self):
        self.client.force_login(self.gestora)
        self.assertContains(self.client.get("/"), "Paciente da Bia")
        for url in (f"/laudos/{self.laudo.id}/", self.url_secao, f"/laudos/{self.laudo.id}/texto/", f"/laudos/{self.laudo.id}/secao/4.2/texto/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        tela = self.client.get(self.url_secao)
        self.assertContains(tela, "nota-equipe")
        for presente in ('data-acao="like"', 'data-acao="deslike"', 'data-acao="editar"'):
            self.assertContains(tela, presente)
        # Conversar com a IA e montar a seção é só de quem escreve o laudo.
        for ausente in ('id="caixa"', 'data-acao="excluir"', 'data-acao="inserir"', "dialogo-inserir"):
            self.assertNotContains(tela, ausente)

    def test_gestor_nao_conversa_nem_monta_o_laudo_do_analista(self):
        self.client.force_login(self.gestora)
        self.assertEqual(self._post(f"{self.url_secao}mensagem/", texto="refaça").status_code, 404)
        self.assertEqual(self.client.get(f"{self.url_secao}andamento/").status_code, 404)
        self.assertEqual(self._post(f"/paragrafos/{self.paragrafo.id}/excluir/").status_code, 404)
        self.assertEqual(self._post(f"/paragrafos/{self.paragrafo.id}/restaurar/").status_code, 404)
        self.assertEqual(Mensagem.objects.count(), 0)
        self.assertTrue(Paragrafo.objects.get().ativo)

    def test_laudo_de_analista_de_outro_gestor_responde_404(self):
        for pessoa in (self.outra_gestora, self.solto):
            self.client.force_login(pessoa)
            self.assertNotContains(self.client.get("/"), "Paciente da Bia")
            self.assertEqual(self.client.get(f"/laudos/{self.laudo.id}/").status_code, 404)
            self.assertEqual(self.client.get(self.url_secao).status_code, 404)
            self.assertEqual(self._post(f"/versoes/{self.versao.id}/avaliar/", tipo="like").status_code, 404)
            self.assertEqual(self._post(f"/versoes/{self.versao.id}/editar/", texto="invasão").status_code, 404)
        self.assertEqual(self.paragrafo.versoes.count(), 1)

    def test_analista_nao_abre_laudo_do_gestor(self):
        laudo = Laudo.objects.create(dono=self.gestora, paciente="Paciente da Amanda", anamnese="notas")
        self.client.force_login(self.analista)
        self.assertNotContains(self.client.get("/"), "Paciente da Amanda")
        self.assertEqual(self.client.get(f"/laudos/{laudo.id}/").status_code, 404)

    def test_quem_deixa_de_ser_gestor_perde_o_alcance(self):
        Papel.objects.filter(usuario=self.gestora).update(tipo=Papel.ANALISTA)
        self.client.force_login(self.gestora)
        self.assertEqual(self.client.get(f"/laudos/{self.laudo.id}/").status_code, 404)
        self.assertEqual(self._post(f"/versoes/{self.versao.id}/editar/", texto="x").status_code, 404)

    def test_like_do_gestor_no_laudo_do_analista_vira_padrao_de_todos(self):
        self.client.force_login(self.gestora)
        self.assertEqual(self._post(f"/versoes/{self.versao.id}/avaliar/", tipo="like").status_code, 200)
        self.assertEqual(Avaliacao.objects.get().autor, self.gestora)
        self.assertEqual(Exemplo.objects.get().dono, self.gestora)  # em nome de quem aprovou, não de quem escreveu
        # Entra no prompt de qualquer pessoa, menos no do próprio laudo de onde saiu.
        de_outro = Laudo.objects.create(dono=self.solto, paciente="Paciente do Davi", anamnese="Sono: insônia.")
        self.assertIn(palavras("ia"), self._prompt(de_outro))
        self.assertNotIn(palavras("ia"), self._prompt(self.laudo))

    def test_edicao_do_gestor_no_laudo_do_analista_avalia_e_vira_correcao(self):
        self.client.force_login(self.gestora)
        r = self._post(f"/versoes/{self.versao.id}/editar/", texto=palavras("gestora"), motivos=["rebuscado"])
        self.assertEqual(r.status_code, 200)
        nova = self.paragrafo.versao_atual()
        self.assertEqual((nova.origem, nova.autor), (Versao.EDICAO, self.gestora))
        deslike = Avaliacao.objects.get(versao=self.versao)
        self.assertEqual((deslike.tipo, deslike.motivos, deslike.autor), ("deslike", ["rebuscado"], self.gestora))
        self.assertEqual(Exemplo.objects.get().dono, self.gestora)
        correcao = exemplos.correcoes(papeis.gestores())[0]
        self.assertEqual((correcao["ia"], correcao["ela"], correcao["motivos"]), (palavras("ia"), palavras("gestora"), ["Rebuscado"]))
        # A analista vê quem mexeu no texto dela.
        self.client.force_login(self.analista)
        self.assertContains(self.client.get(self.url_secao), "Editado por amanda")

    def test_edicao_do_analista_depois_do_gestor_nao_apaga_a_correcao(self):
        servico.editar_versao(self.versao, palavras("gestora"), autor=self.gestora)
        servico.editar_versao(self.paragrafo.versao_atual(), palavras("analista"), autor=self.analista)
        self.assertEqual(self.paragrafo.versao_atual().texto, palavras("analista"))
        self.assertEqual([c["ela"] for c in exemplos.correcoes(papeis.gestores())], [palavras("gestora")])

    def test_edicao_sobre_versao_desatualizada_nao_passa_por_cima_da_outra_pessoa(self):
        servico.editar_versao(self.versao, palavras("analista"), autor=self.analista)
        self.client.force_login(self.gestora)  # ela ainda está com a versão 1 na tela
        r = self._post(f"/versoes/{self.versao.id}/editar/", texto=palavras("gestora"))
        self.assertEqual(r.status_code, 409)
        self.assertIn("Recarregue", r.json()["erro"])
        self.assertEqual(self.paragrafo.versao_atual().texto, palavras("analista"))
        self.assertEqual(Avaliacao.objects.count(), 0)

    def test_padrao_ignora_o_que_veio_de_quem_nao_e_gestor(self):
        # Avaliações antigas de alguém que hoje é analista continuam no banco, mas não entram no prompt.
        outro = Laudo.objects.create(dono=self.solto, paciente="Paciente do Davi", anamnese="Sono: insônia.")
        for autor, texto in ((self.analista, "aprovado pela analista"), (self.gestora, "aprovado pela gestora")):
            Exemplo.objects.create(fonte=Exemplo.LIKE, dono=autor, secao="4.2", tema="sono", trecho_origem="nota", texto=texto)
        for _ in range(3):
            Avaliacao.objects.create(versao=self.versao, tipo="deslike", motivos=["curto"], autor=self.analista)
        sistema = self._prompt(outro)
        self.assertIn("aprovado pela gestora", sistema)
        self.assertNotIn("aprovado pela analista", sistema)
        self.assertNotIn("parágrafos curtos", sistema)
        for _ in range(3):
            Avaliacao.objects.create(versao=self.versao, tipo="deslike", motivos=["curto"], autor=self.outra_gestora)
        self.assertIn("parágrafos curtos", self._prompt(outro))

    def test_estatisticas_mostram_o_padrao_dos_gestores(self):
        Avaliacao.objects.create(versao=self.versao, tipo="like", autor=self.gestora)
        Avaliacao.objects.create(versao=self.versao, tipo="like", autor=self.analista)  # antiga, de quem virou analista
        self.client.force_login(self.outra_gestora)
        r = self.client.get("/estatisticas/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["total_likes"], 1)

    def test_papel_recusa_gestor_com_gestor_e_gestor_de_si_mesmo(self):
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            Papel(usuario=self.outra_gestora, tipo=Papel.GESTOR, gestor=self.gestora).full_clean()
        with self.assertRaises(ValidationError):
            Papel(usuario=self.solto, tipo=Papel.ANALISTA, gestor=self.solto).full_clean()
        with self.assertRaises(ValidationError):  # só gestor pode ser gestor responsável
            Papel(usuario=self.solto, tipo=Papel.ANALISTA, gestor=self.analista).full_clean()

    def test_migracao_mantem_quem_ja_usava_como_gestor(self):
        import importlib

        from django.apps import apps

        antiga = get_user_model().objects.create_user(username="antiga", password="Senha-forte-123")
        laudo = Laudo.objects.create(dono=antiga, paciente="Antigo", anamnese="notas")
        p = Paragrafo.objects.create(laudo=laudo, tema="sono")
        v1 = Versao.objects.create(paragrafo=p, numero=1, texto="ia", origem=Versao.GERACAO)
        v2 = Versao.objects.create(paragrafo=p, numero=2, texto="dela", origem=Versao.EDICAO)
        av = Avaliacao.objects.create(versao=v1, tipo="deslike", motivos=["curto"])
        importlib.import_module("laudos.migrations.0009_quem_ja_usava_vira_gestor").preencher(apps, None)
        self.assertTrue(papeis.eh_gestor(get_user_model().objects.get(id=antiga.id)))
        self.assertFalse(papeis.eh_gestor(get_user_model().objects.get(id=self.analista.id)))  # quem já tinha papel não muda
        v1.refresh_from_db(); v2.refresh_from_db(); av.refresh_from_db()
        self.assertEqual((v1.autor, v2.autor, av.autor), (None, antiga, antiga))


class RegrasAprendidasTestes(TestCase):
    """As correções de gestor viram propostas de regra, e só as aprovadas entram no prompt."""

    def setUp(self):
        self.gestora = usuaria("amanda")
        self.analista = usuaria("bia", gestor=False, gestor_dela=self.gestora)
        self.laudo = Laudo.objects.create(dono=self.gestora, paciente="Ana", anamnese="Sono: insônia.")
        self.paragrafo = Paragrafo.objects.create(laudo=self.laudo, tema="sono")
        self.versao = Versao.objects.create(
            paragrafo=self.paragrafo, numero=1, texto=palavras("ia"), trechos_origem=["insônia"], origem=Versao.GERACAO
        )
        self.client.force_login(self.gestora)

    def _enviar(self, acao, dados, proposta=None, falha=None, versao=None):
        """Edita ou avalia pela tela, com a análise rodando ao fim, como em produção depois do commit."""
        proposta = proposta or gemini.RegraProposta(
            regra="Prefira a mãe a genitora.", justificativa="Ela trocou a palavra rebuscada.", alcance="laudo"
        )
        with mock.patch.object(gemini, "propor_regra", return_value=proposta, side_effect=falha) as propor, \
             self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(f"/versoes/{(versao or self.versao).id}/{acao}/", dados, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        return propor

    def _prompt(self, secao=secoes.ANAMNESE, laudo=None, do_zero=True):
        return servico.preparar(laudo or self.laudo, secao, "Escreva.", do_zero=do_zero)[0]

    def test_D006_CA1_edicao_de_gestor_vira_regra_proposta(self):
        propor = self._enviar("editar", {"texto": palavras("dela"), "motivos": ["rebuscado"], "comentario": "prefiro palavras simples"})
        regra, deslike = RegraAprendida.objects.get(), Avaliacao.objects.get(tipo="deslike")
        self.assertEqual(
            (regra.estado, regra.secao, regra.tema, regra.alcance, regra.texto, regra.origem),
            ("ativa", "4.2", "sono", "laudo", "Prefira a mãe a genitora.", deslike),
        )
        self.assertIsNotNone(deslike.analisada_em)
        recebido = propor.call_args.args[1]
        for trecho in (palavras("ia"), palavras("dela"), "Rebuscado", "prefiro palavras simples", "Tipo de bloco: Sono"):
            self.assertIn(trecho, recebido)
        # D-014: já vale no próximo texto, sem ela aprovar, e aparece em Avaliações para corrigir se quiser.
        tela = self.client.get("/estatisticas/")
        self.assertContains(tela, "Prefira a mãe a genitora.")
        self.assertContains(tela, "Ela trocou a palavra rebuscada.")
        self.assertIn("- Prefira a mãe a genitora.", self._prompt())

    def test_D006_CA1_nao_gostei_com_comentario_tambem_ensina(self):
        propor = self._enviar("avaliar", {"tipo": "deslike", "motivos": ["curto"], "comentario": "sempre diga quem informou"})
        self.assertEqual(RegraAprendida.objects.get().estado, "ativa")
        for trecho in ("Ela não reescreveu.", "Ficou curto", "sempre diga quem informou"):
            self.assertIn(trecho, propor.call_args.args[1])

    def test_D006_CA1_o_que_nao_ensina_nao_chama_a_ia(self):
        self._enviar("avaliar", {"tipo": "deslike", "motivos": ["curto"]}).assert_not_called()  # sem comentário nem edição
        self.assertIsNotNone(Avaliacao.objects.get().analisada_em)  # foi olhada, não fica pendente
        self._enviar("avaliar", {"tipo": "like"}).assert_not_called()
        self._enviar("editar", {"texto": palavras("ia", 99) + " outra"}).assert_not_called()  # mudou 1%
        self.assertEqual(RegraAprendida.objects.count(), 0)
        # A edição da analista não é avaliação: nem chega a ser candidata.
        da_analista = Laudo.objects.create(dono=self.analista, paciente="Bia", anamnese="notas")
        bloco = Paragrafo.objects.create(laudo=da_analista, tema="sono")
        v = Versao.objects.create(paragrafo=bloco, numero=1, texto=palavras("ia"), origem=Versao.GERACAO)
        self.client.force_login(self.analista)
        self._enviar("editar", {"texto": palavras("da analista")}, versao=v).assert_not_called()
        self.assertEqual(list(aprendizado.pendentes()), [])

    def test_D006_CA1_reenvio_e_ia_sem_regra_nao_criam_proposta(self):
        # As aspas saem da regra antes de ela ser guardada: no prompt do laudo, aspas são proibidas.
        com_aspas = gemini.RegraProposta(regra='Escreva “a mãe”, e não "genitora".', justificativa="Trocou a palavra.", alcance="laudo")
        outro = Paragrafo.objects.create(laudo=self.laudo, tema="social")
        v = Versao.objects.create(paragrafo=outro, numero=1, texto=palavras("ia"), origem=Versao.GERACAO)
        self._enviar("avaliar", {"tipo": "deslike", "comentario": "palavra difícil"}, proposta=com_aspas, versao=v)
        self.assertEqual(RegraAprendida.objects.get().texto, "Escreva a mãe, e não genitora.")
        RegraAprendida.objects.all().delete()
        vazia = gemini.RegraProposta(regra="  ", justificativa="Só acertou um fato do caso.", alcance="secao")
        self._enviar("editar", {"texto": palavras("dela")}, proposta=vazia).assert_called_once()
        self.assertEqual(RegraAprendida.objects.count(), 0)
        self.assertIsNotNone(Avaliacao.objects.get(tipo="deslike", versao=self.versao).analisada_em)
        # A tela reenvia a mesma edição quando a conexão cai: não há avaliação nova para analisar.
        self._enviar("editar", {"texto": palavras("dela")}).assert_not_called()

    def test_D006_CA1_ia_fora_do_ar_nao_derruba_a_edicao_e_o_comando_recupera(self):
        self._enviar("editar", {"texto": palavras("dela")}, falha=gemini.ErroGemini("fora do ar"))
        self.assertEqual(self.paragrafo.versao_atual().texto, palavras("dela"))
        self.assertEqual([a.tipo for a in aprendizado.pendentes()], ["deslike"])
        saida = io.StringIO()
        with mock.patch.object(gemini, "propor_regra", return_value=gemini.RegraProposta(
            regra="Abra o parágrafo anunciando o tema.", justificativa="Ela mudou a abertura.", alcance="tema",
        )):
            call_command("aprender_regras", limite=5, stdout=saida)
        self.assertIn("1 avaliações analisadas, 1 regras propostas. Faltam 0.", saida.getvalue())
        self.assertEqual(RegraAprendida.objects.get().alcance, "tema")

    @override_settings(IA_EM_SEGUNDO_PLANO=True)
    def test_analise_roda_numa_thread_sem_segurar_a_tela(self):
        with mock.patch("threading.Thread") as Thread, self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/versoes/{self.versao.id}/avaliar/", {"tipo": "deslike", "comentario": "x"}, content_type="application/json")
        Thread.return_value.start.assert_called_once()
        self.assertEqual(RegraAprendida.objects.count(), 0)  # a análise ficou para a thread

    def test_gatilho_retoma_a_avaliacao_que_ficou_pendente(self):
        # A primeira análise falha (IA fora do ar); a correção seguinte analisa as duas.
        self._enviar("avaliar", {"tipo": "deslike", "comentario": "primeiro"}, falha=gemini.ErroGemini("fora do ar"))
        self.assertEqual(aprendizado.pendentes().count(), 1)
        propor = self._enviar("avaliar", {"tipo": "deslike", "comentario": "segundo"})
        self.assertEqual(propor.call_count, 2)
        self.assertEqual(aprendizado.pendentes().count(), 0)
        # Aspas que a gestora escrever ao corrigir a regra também saem.
        regra = RegraAprendida.objects.first()
        self.client.post(f"/regras/{regra.id}/", {"acao": "usar", "texto": 'Escreva "a mãe".', "alcance": "laudo"})
        regra.refresh_from_db()
        self.assertEqual(regra.texto, "Escreva a mãe.")

    def test_D006_CA2_regra_aprovada_entra_no_prompt_conforme_o_alcance(self):
        regras = [RegraAprendida.objects.create(secao="4.2", tema="sono", texto=f"Proposta {i}") for i in range(4)]
        # Ao aprovar, ela corrige o texto e escolhe até onde a regra vale. A quarta fica só proposta.
        for regra, alcance, texto in zip(regras, ("laudo", "secao", "tema"), ("Regra do laudo", "Regra da seção", "Regra do sono")):
            r = self.client.post(f"/regras/{regra.id}/", {"acao": "usar", "texto": texto, "alcance": alcance})
            self.assertRedirects(r, "/estatisticas/")
        de_outra_pessoa = Laudo.objects.create(dono=self.analista, paciente="Bia", anamnese="Sono: insônia.")
        na_anamnese = self._prompt(laudo=de_outra_pessoa)
        for linha in ("- Regra do laudo", "- Regra da seção", "- Nos blocos de Sono: Regra do sono"):
            self.assertIn(linha, na_anamnese)
        self.assertNotIn("Proposta", na_anamnese)
        na_conclusao = self._prompt(secoes.RELACAO, de_outra_pessoa)
        self.assertIn("- Regra do laudo", na_conclusao)
        self.assertNotIn("Regra da seção", na_conclusao)
        self.assertNotIn("Regra do sono", na_conclusao)
        # Num ajuste, a regra de um tipo de bloco só entra se a seção tem esse bloco.
        Paragrafo.objects.create(laudo=de_outra_pessoa, tema="social").versoes.create(numero=1, texto="t", origem=Versao.GERACAO)
        no_ajuste = self._prompt(laudo=de_outra_pessoa, do_zero=False)
        self.assertIn("- Regra da seção", no_ajuste)
        self.assertNotIn("Regra do sono", no_ajuste)

    def test_D006_CA3_corrigir_e_parar_de_usar_mudam_o_prompt(self):
        regra = RegraAprendida.objects.create(secao="4.2", tema="sono", texto="Regra antiga", estado="ativa")
        self.client.post(f"/regras/{regra.id}/", {"acao": "usar", "texto": "Regra corrigida", "alcance": "secao"})
        self.assertIn("- Regra corrigida", self._prompt())
        self.assertNotIn("Regra antiga", self._prompt())
        # Regra sem texto não é aceita e fica como estava.
        self.client.post(f"/regras/{regra.id}/", {"acao": "usar", "texto": " ", "alcance": "secao"})
        self.assertIn("- Regra corrigida", self._prompt())
        self.client.post(f"/regras/{regra.id}/", {"acao": "descartar"})
        self.assertNotIn("Regra corrigida", self._prompt())
        self.assertNotContains(self.client.get("/estatisticas/"), "Regra corrigida")
        # A descartada é mostrada à IA, para ela não propor a mesma coisa de novo.
        propor = self._enviar("avaliar", {"tipo": "deslike", "comentario": "de novo"})
        self.assertIn("- (descartada) Regra corrigida", propor.call_args.args[1])

    def test_D006_CA4_analista_nao_ve_nem_decide_regras(self):
        regra = RegraAprendida.objects.create(secao="4.2", tema="sono", texto="Regra da gestora")
        self.client.force_login(self.analista)
        self.assertRedirects(self.client.get("/estatisticas/"), "/")
        r = self.client.post(f"/regras/{regra.id}/", {"acao": "usar", "texto": "invasão", "alcance": "laudo"})
        self.assertEqual(r.status_code, 404)
        regra.refresh_from_db()
        self.assertEqual((regra.estado, regra.texto), ("proposta", "Regra da gestora"))


class AprendizadoVisivelTestes(TestCase):
    """D-014: a gestora decide a regra sem sair da seção, todo Não gostei ensina e a resposta mostra o que a IA usou."""

    def setUp(self):
        self.gestora = usuaria("amanda")
        self.analista = usuaria("bia", gestor=False, gestor_dela=self.gestora)
        self.laudo = Laudo.objects.create(dono=self.gestora, paciente="Ana", anamnese="Sono: insônia.")
        self.versao = Paragrafo.objects.create(laudo=self.laudo, tema="sono").versoes.create(
            numero=1, texto=palavras("ia"), origem=Versao.GERACAO
        )
        self.url = f"/laudos/{self.laudo.id}/secao/4.2/"
        self.client.force_login(self.gestora)

    def test_D014_CA1_correcao_vira_regra_em_uso_mostrada_na_secao(self):
        with mock.patch.object(gemini, "propor_regra", return_value=gemini.RegraProposta(
            regra="Junte os fatos do sono.", justificativa="Ela juntou frases.", alcance="secao",
        )), self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/versoes/{self.versao.id}/avaliar/", {"tipo": "deslike", "comentario": "frases soltas"}, content_type="application/json")
        regra = RegraAprendida.objects.get()
        self.assertEqual(regra.estado, "ativa")  # sem aprovação: a gestora é uma só
        self.assertIn("- Junte os fatos do sono.", servico.preparar(self.laudo, secoes.ANAMNESE, "Escreva.", do_zero=True)[0])
        RegraAprendida.objects.create(secao="6", tema="escola", alcance="secao", texto="Regra de outra seção.", estado="ativa")
        tela = self.client.get(self.url)
        self.assertContains(tela, "A IA aprendeu com as suas correções")
        self.assertContains(tela, "Junte os fatos do sono.")
        self.assertNotContains(tela, "Regra de outra seção.")
        # Se a IA entendeu errado, ela para de usar ali mesmo e volta para a seção.
        r = self.client.post(f"/regras/{regra.id}/", {"acao": "descartar", "voltar": self.url})
        self.assertRedirects(r, self.url)
        self.assertNotContains(self.client.get(self.url), "Junte os fatos do sono.")
        # Endereço de fora não serve de volta: cai em Avaliações.
        r = self.client.post(f"/regras/{regra.id}/", {"acao": "descartar", "voltar": "https://exemplo.com/"})
        self.assertRedirects(r, "/estatisticas/")

    def test_D014_CA1_analista_nao_ve_as_regras_na_secao(self):
        RegraAprendida.objects.create(secao="4.2", tema="sono", alcance="laudo", texto="Regra da gestora", estado="ativa")
        laudo = Laudo.objects.create(dono=self.analista, paciente="Bia", anamnese="notas")
        self.client.force_login(self.analista)
        self.assertNotContains(self.client.get(f"/laudos/{laudo.id}/secao/4.2/"), "Regra da gestora")

    def test_D014_CA2_nao_gostei_sem_motivo_nem_comentario_e_recusado(self):
        r = self.client.post(f"/versoes/{self.versao.id}/avaliar/", {"tipo": "deslike"}, content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("motivo", r.json()["erro"])
        self.assertFalse(Avaliacao.objects.exists())
        for dados in ({"motivos": ["curto"]}, {"comentario": "quero mais ligação"}):
            r = self.client.post(f"/versoes/{self.versao.id}/avaliar/", {"tipo": "deslike", **dados}, content_type="application/json")
            self.assertEqual(r.status_code, 200)

    def test_D014_CA3_resposta_mostra_o_que_a_ia_usou(self):
        RegraAprendida.objects.create(secao="4.2", tema="sono", alcance="laudo", texto="Escreva a mãe.", estado="ativa")
        with mock.patch.object(gemini, "gerar", return_value=resposta(par("novo", "sono"))), \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            msg = servico.processar_mensagem(self.laudo, "refaça")
        self.assertEqual(msg.aprendido["regras"], ["Escreva a mãe."])
        tela = self.client.get(self.url)
        self.assertContains(tela, "Usou o que vocês ensinaram: 1 regra,")
        self.assertContains(tela, "<li>Escreva a mãe.</li>", html=True)


class FontesENumerosTestes(TestCase):
    """O código confere, sem gastar IA, os números do texto e os trechos de origem citados."""

    MATERIAL = "Bruno, 29a. Medicação: metilfenidato 10 mg pela manhã. Terapia há 8 meses. Toma café três vezes ao dia."

    def setUp(self):
        self.dona = usuaria()
        self.client.force_login(self.dona)
        self.laudo = Laudo.objects.create(dono=self.dona, paciente="Bruno", anamnese=self.MATERIAL)

    def _achados(self, texto, trechos=(), secao=secoes.ANAMNESE, modo="geracao"):
        bloco = par("N1", "outro", texto=texto, trechos=list(trechos), modo=modo)
        return conferencia.sem_apoio_no_material(secao, [bloco], self.MATERIAL).get("N1", [])

    def test_D007_CA1_numero_fora_do_material_pede_reescrita_e_vira_aviso(self):
        errado = "- Uso de Medicação: Faz uso de metilfenidato 20 mg pela manhã."
        certo = "- Uso de Medicação: Faz uso de metilfenidato 10 mg pela manhã."
        respostas = [resposta(par("novo", "medicacao", texto=errado)), resposta(par("N1", "medicacao", texto=certo))]
        with mock.patch.object(gemini, "gerar", side_effect=respostas) as gerar, \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            servico.processar_mensagem(self.laudo, "")
        self.assertIn("Retire ou corrija o que não está no material: o número 20", gerar.call_args_list[1].args[1])
        versao = Versao.objects.get()
        self.assertEqual((versao.texto, versao.sem_apoio), (certo, []))
        # Se a reescrita insistir no número, o bloco fica com o aviso na tela.
        outro = Laudo.objects.create(dono=self.dona, paciente="Bruno", anamnese=self.MATERIAL)
        respostas = [resposta(par("novo", "medicacao", texto=errado)), resposta(par("N1", "medicacao", texto=errado))]
        with mock.patch.object(gemini, "gerar", side_effect=respostas), \
             mock.patch.object(gemini, "verificar", return_value=verificacao()):
            servico.processar_mensagem(outro, "")
        self.assertEqual(outro.paragrafos.get().versao_atual().sem_apoio, ["o número 20"])
        self.assertContains(self.client.get(f"/laudos/{outro.id}/secao/4.2/"), "Sem apoio no material do caso: o número 20")

    def test_D007_CA1_numero_por_extenso_e_em_algarismo_se_equivalem(self):
        self.assertEqual(self._achados("Aos 29 anos, faz terapia há oito meses e toma café 3 vezes ao dia, com dose de 10 mg."), [])
        self.assertEqual(self._achados("Faz terapia há doze meses e tem dois irmãos."), ["o número 12", "o número 2"])
        self.assertEqual(self._achados("Relata que um amigo e uma colega o ajudam."), [])  # um e uma são artigos

    def test_D007_CA2_trecho_de_origem_precisa_existir_no_material(self):
        inventado = "O paciente toca violino desde a infância com dedicação"
        self.assertEqual(self._achados("Texto.", [inventado]), [f"a fonte citada «{inventado}»"])
        # Copiado do material, mesmo com outra caixa, acento ou pontuação, passa.
        self.assertEqual(self._achados("Texto.", ["MEDICACAO: Metilfenidato 10 mg, pela manhã", "terapia há 8 meses"]), [])

    def test_D007_CA3_secoes_de_texto_padrao_e_revisao_dela_ficam_de_fora(self):
        codigo = "Transtorno do Déficit de Atenção (DSM-5-TR 314.01, CID-11 6A05.2), com reavaliação em 2 anos."
        self.assertEqual(self._achados(codigo, ["trecho que não existe no material do caso"], secao=secoes.HIPOTESES), [])
        self.assertEqual(self._achados(codigo, secao=secoes.RECOMENDACOES), [])
        self.assertEqual(self._achados("Ela escreveu 45 no próprio texto.", modo="revisao"), [])
        self.assertTrue(self._achados("Ela escreveu 45 no próprio texto."))


class ReguaTestes(TestCase):
    def test_D009_CA3_regua_roda_os_casos_e_nao_deixa_nada_no_banco(self):
        import tempfile

        from .models import ChamadaIA

        def gerar(sistema, conteudo, chave="4.2", escolha=None, laudo_id=None):
            ChamadaIA.objects.create(etapa="gerar", laudo_id=laudo_id, secao=chave, modelo="m", tokens_entrada=1000, tokens_saida=50, segundos=2)
            return resposta(par("novo", secoes.secao(chave).chaves_tipos[0], texto="Texto curto sem número algum " * 5))

        with tempfile.NamedTemporaryFile(suffix=".md", delete=False) as arquivo:
            saida = arquivo.name
        with mock.patch.object(gemini, "gerar", side_effect=gerar), \
             mock.patch.object(gemini, "verificar", return_value=verificacao(("N1", [], ["frase inventada"]))):
            call_command("regua", caso=["adulto_tdah", "crianca_tea"], secao=["2", "4.4"], saida=saida, stdout=io.StringIO())
        with open(saida, encoding="utf-8") as arquivo:
            relatorio = arquivo.read()
        self.assertIn("| 2 | 2 | 2 | 50 | 0 | 2 | 0 | 0 | 4 | 4000 | 200 | 8 |", relatorio)  # 2 casos, um bloco cada, reescrito uma vez
        self.assertIn("| crianca_tea | 4.4 |", relatorio)
        self.assertIn("### adulto_tdah · 2", relatorio)
        self.assertEqual((Laudo.objects.count(), ChamadaIA.objects.count()), (0, 0))
        with self.assertRaises(CommandError):
            call_command("regua", caso=["nao_existe"], stdout=io.StringIO())


class ChecagemFinalTestes(TestCase):
    def setUp(self):
        self.dona = usuaria()
        self.client.force_login(self.dona)
        self.laudo = Laudo.objects.create(dono=self.dona, paciente="Ana", anamnese="Medicação: sertralina 50 mg.")

    def _bloco(self, secao, tema, texto, **avisos):
        p = Paragrafo.objects.create(laudo=self.laudo, secao=secao, tema=tema)
        return Versao.objects.create(paragrafo=p, numero=1, texto=texto, origem=Versao.GERACAO, **avisos)

    def test_D010_CA1_copiar_mostra_antes_os_blocos_com_aviso(self):
        limpo = self._bloco("4.2", "sono", "Dorme bem.")
        self.assertNotContains(self.client.get(f"/laudos/{self.laudo.id}/"), "dialogo-pendencias")  # sem aviso, copia direto
        com_aviso = self._bloco("4.2", "medicacao", "- Uso de Medicação: sertralina 100 mg.", sem_apoio=["o número 100"])
        self._bloco("5.1", "abertura", "Texto.", estilo=["Tire as aspas."])
        geral = self.client.get(f"/laudos/{self.laudo.id}/")
        self.assertContains(geral, "dialogo-pendencias")
        self.assertContains(geral, "2 blocos ainda com aviso")
        self.assertContains(geral, f"/laudos/{self.laudo.id}/secao/4.2/#p{com_aviso.paragrafo_id}")
        self.assertContains(geral, "Copiar mesmo assim")
        # Na seção, só os blocos dela; e o bloco ganha a âncora do link.
        secao = self.client.get(f"/laudos/{self.laudo.id}/secao/4.2/")
        self.assertContains(secao, "1 bloco ainda com aviso")
        self.assertContains(secao, f'id="p{com_aviso.paragrafo_id}"')
        self.assertNotContains(self.client.get(f"/laudos/{self.laudo.id}/secao/2/"), "dialogo-pendencias")
        # A versão nova sem aviso tira o bloco da lista.
        Versao.objects.create(paragrafo=com_aviso.paragrafo, numero=2, texto="- Uso de Medicação: sertralina 50 mg.", origem=Versao.EDICAO)
        self.assertEqual([p.tema for _, p, _ in self.laudo.pendencias()], ["abertura"])
        self.assertTrue(limpo)

    def test_D010_CA2_checagem_aponta_contradicoes_entre_secoes(self):
        self._bloco("4.2", "medicacao", "- Uso de Medicação: sertralina 50 mg.")
        self._bloco("5.2", "diagnostico", "Transtorno de ansiedade.")
        achado = gemini.RespostaContradicoes(contradicoes=[
            gemini.Contradicao(secoes=["4.2", "5.2"], descricao="A 4.2 diz 50 mg e a 5.2 cita 100 mg."),
        ])
        with mock.patch.object(gemini, "contradicoes", return_value=achado) as checar:
            r = self.client.post(f"/laudos/{self.laudo.id}/checar/")
        self.assertEqual(r.json()["contradicoes"], [{
            "secoes": [secoes.ANAMNESE.titulo, secoes.HIPOTESES.titulo], "descricao": "A 4.2 diz 50 mg e a 5.2 cita 100 mg.",
        }])
        sistema, conteudo = checar.call_args.args[:2]
        self.assertIn("aponte só contradições", sistema)
        self.assertIn(f"# {secoes.HIPOTESES.titulo}\nTranstorno de ansiedade.", conteudo)
        self.assertNotIn(secoes.RECOMENDACOES.titulo, conteudo)  # seção vazia não vai
        self.assertContains(self.client.get(f"/laudos/{self.laudo.id}/"), "Checar o laudo")
        with mock.patch.object(gemini, "contradicoes", side_effect=gemini.ErroGemini("IA fora do ar")):
            r = self.client.post(f"/laudos/{self.laudo.id}/checar/")
        self.assertEqual((r.status_code, r.json()["erro"]), (503, "IA fora do ar"))

    def test_D010_CA2_laudo_vazio_ou_de_outra_pessoa(self):
        with mock.patch.object(gemini, "contradicoes") as checar:
            self.assertEqual(self.client.post(f"/laudos/{self.laudo.id}/checar/").status_code, 400)
            self.client.force_login(usuaria("bia"))
            self.assertEqual(self.client.post(f"/laudos/{self.laudo.id}/checar/").status_code, 404)
        checar.assert_not_called()


class AjustesTestes(TestCase):
    def test_B003_favicon_responde_sem_login(self):
        r = self.client.get("/favicon.ico")
        self.assertEqual(r.status_code, 301)
        self.assertTrue(r["Location"].endswith("laudos/icone.svg"))


class AprenderMaisTestes(TestCase):
    def setUp(self):
        self.gestora = usuaria("amanda")
        self.client.force_login(self.gestora)
        self.laudo = Laudo.objects.create(dono=self.gestora, paciente="Ana", anamnese="notas")

    def _bloco(self, tema, origem=Versao.GERACAO, laudo=None, **avisos):
        p = Paragrafo.objects.create(laudo=laudo or self.laudo, tema=tema)
        return Versao.objects.create(paragrafo=p, numero=1, texto=f"texto {tema}", trechos_origem=["nota"], origem=origem, **avisos)

    def test_D011_texto_reescrito_por_ela_vem_antes_dos_likes(self):
        outro = Laudo.objects.create(dono=self.gestora, paciente="Bia", anamnese="notas")
        curtido = self._bloco("sono", laudo=outro)
        servico.avaliar_versao(curtido, Avaliacao.LIKE, autor=self.gestora)  # mais recente
        editado = Paragrafo.objects.create(laudo=outro, tema="sono")
        v_ia = Versao.objects.create(paragrafo=editado, numero=1, texto=palavras("ia"), trechos_origem=["nota"], origem=Versao.GERACAO)
        servico.editar_versao(v_ia, palavras("dela"), autor=self.gestora)
        Exemplo.objects.filter(versao=curtido).update(criado_em=timezone.now() + timedelta(minutes=5))
        config = exemplos.Configuracao(por_tema=1, maximo=5, rodizio=False, correcoes=0)
        self.assertEqual([p["texto"] for p in exemplos.pares([self.gestora], config=config)], [palavras("dela")])

    def test_D011_copiar_secao_oferece_aprovar_os_blocos_sem_avaliacao(self):
        limpo = self._bloco("sono")
        ja_avaliado = self._bloco("social")
        servico.avaliar_versao(ja_avaliado, Avaliacao.DESLIKE, autor=self.gestora)
        self._bloco("humor", sem_apoio=["frase"])  # com aviso: não entra
        tela = self.client.get(f"/laudos/{self.laudo.id}/secao/4.2/")
        self.assertContains(tela, 'data-sem-avaliacao="1"')
        r = self.client.post(f"/laudos/{self.laudo.id}/secao/4.2/aprovar/")
        self.assertEqual(r.json(), {"ok": True, "aprovados": 1})
        self.assertEqual(limpo.avaliacao().tipo, "like")
        self.assertEqual(Exemplo.objects.get(versao=limpo).dono, self.gestora)
        self.assertEqual(ja_avaliado.avaliacao().tipo, "deslike")
        self.assertNotContains(self.client.get(f"/laudos/{self.laudo.id}/secao/4.2/"), "data-aprovar")

    def test_D011_analista_nao_aprova_nem_ve_a_oferta(self):
        bloco = self._bloco("sono")
        analista = usuaria("bia", gestor=False, gestor_dela=self.gestora)
        laudo_dela = Laudo.objects.create(dono=analista, paciente="X", anamnese="notas")
        self._bloco("sono", laudo=laudo_dela)
        self.client.force_login(analista)
        self.assertNotContains(self.client.get(f"/laudos/{laudo_dela.id}/secao/4.2/"), "data-aprovar")
        self.assertEqual(self.client.post(f"/laudos/{laudo_dela.id}/secao/4.2/aprovar/").status_code, 403)
        self.assertEqual(self.client.post(f"/laudos/{self.laudo.id}/secao/4.2/aprovar/").status_code, 404)
        self.assertIsNone(bloco.avaliacao())


def _vetor_por_assunto(textos, laudo_id=None):
    """IA de vetores simulada: o vetor diz se o texto fala de sono, de escola ou de nenhum dos dois."""
    return [[float("sono" in t), float("escola" in t), 0.1] for t in textos]


@override_settings(IA_PROVEDOR="openai", OPENAI_API_KEY="chave-de-teste")
class SemelhancaTestes(TestCase):
    """D-003: os pares de cada tema vêm na ordem da semelhança com as anotações do caso."""

    UM_POR_TEMA = exemplos.Configuracao(por_tema=1, maximo=16, rodizio=False, correcoes=0, semelhanca=True)

    def setUp(self):
        self.dona = usuaria()
        self.laudo = Laudo.objects.create(dono=self.dona, paciente="Ana", anamnese="Queixa: dificuldade na escola.")
        dimensoes = mock.patch.object(gemini, "DIMENSOES", 3)  # o tamanho dos vetores de _vetor_por_assunto
        dimensoes.start()
        self.addCleanup(dimensoes.stop)

    def _par(self, trecho, texto, minutos=0, editado=False):
        versao = None
        if editado:
            outro = Laudo.objects.create(dono=self.dona, paciente="Bia", anamnese="n")
            p = Paragrafo.objects.create(laudo=outro, tema="sono")
            versao = Versao.objects.create(paragrafo=p, numero=2, texto=texto, origem=Versao.EDICAO, autor=self.dona)
        ex = Exemplo.objects.create(
            fonte=Exemplo.LIKE if versao else Exemplo.GEMINI, dono=self.dona, secao="4.2", tema="sono",
            trecho_origem=trecho, texto=texto, versao=versao,
        )
        Exemplo.objects.filter(id=ex.id).update(criado_em=timezone.now() - timedelta(minutes=minutos))

    def _textos(self, config=UM_POR_TEMA):
        return [p["texto"] for p in exemplos.pares([self.dona], laudo=self.laudo, config=config)]

    def test_D003_par_mais_parecido_com_as_anotacoes_vem_primeiro(self):
        self._par("acorda de madrugada, sono agitado", "recente sobre sono")
        self._par("notas baixas na escola", "antigo sobre escola", minutos=60)
        with mock.patch.object(gemini, "embutir", side_effect=_vetor_por_assunto):
            self.assertEqual(self._textos(), ["antigo sobre escola"])
        self.assertEqual(self._textos(exemplos.CONFIGURACOES["A"]), ["recente sobre sono", "antigo sobre escola"])

    def test_D003_vetor_do_exemplo_e_calculado_uma_vez(self):
        self._par("notas baixas na escola", "escola")
        with mock.patch.object(gemini, "embutir", side_effect=_vetor_por_assunto) as embutir:
            self._textos()
            self._textos()
        self.assertEqual(len(embutir.call_args_list[0].args[0]), 2)
        self.assertEqual(embutir.call_args_list[1].args[0], [self.laudo.anamnese])
        self.assertEqual(Exemplo.objects.get().vetor_modelo, "text-embedding-3-small")

    def test_D003_vetor_de_outro_tamanho_e_calculado_de_novo(self):
        self._par("notas baixas na escola", "escola")
        Exemplo.objects.update(vetor=[1.0] * 7, vetor_modelo="text-embedding-3-small")
        with mock.patch.object(gemini, "embutir", side_effect=_vetor_por_assunto) as embutir:
            self._textos()
        self.assertEqual(len(embutir.call_args.args[0]), 2)
        self.assertEqual(len(Exemplo.objects.get().vetor), 3)

    def test_D003_falha_da_ia_de_vetores_mantem_a_ordem_atual(self):
        self._par("acorda de madrugada, sono agitado", "recente sobre sono")
        self._par("notas baixas na escola", "antigo sobre escola", minutos=60)
        with mock.patch.object(gemini, "embutir", side_effect=gemini.ErroGemini("fora do ar")):
            self.assertEqual(self._textos(), ["recente sobre sono"])

    def test_D003_texto_reescrito_por_ela_continua_na_frente(self):
        self._par("notas baixas na escola", "like parecido")
        self._par("acorda de madrugada, sono agitado", "reescrito por ela", minutos=60, editado=True)
        with mock.patch.object(gemini, "embutir", side_effect=_vetor_por_assunto):
            self.assertEqual(self._textos(), ["reescrito por ela"])

    def test_D003_embutir_divide_em_lotes_e_registra_a_chamada(self):
        lotes = []

        def falso(textos):
            lotes.append(len(textos))
            return [[1.0]] * len(textos), 7

        with mock.patch.object(gemini, "_embutir_openai", side_effect=falso):
            vetores = gemini.embutir(["t"] * 150, self.laudo.id)
        self.assertEqual((lotes, len(vetores)), ([100, 50], 150))
        chamada = ChamadaIA.objects.get()
        self.assertEqual((chamada.etapa, chamada.tokens_entrada, chamada.erro), ("semelhanca", 14, ""))

    def test_D003_falha_ao_embutir_vira_erro_amigavel_e_fica_registrada(self):
        with mock.patch.object(gemini, "_embutir_openai", side_effect=RuntimeError("caiu")), self.assertRaises(gemini.ErroGemini):
            gemini.embutir(["t"], self.laudo.id)
        self.assertEqual(ChamadaIA.objects.get().erro, "RuntimeError")
