from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from . import secoes

SECAO_CHOICES = [(s.chave, s.titulo) for s in secoes.SECOES]


class Papel(models.Model):
    """O que cada pessoa faz no sistema. Quem não tem registro é analista sem gestor.

    Gestor avalia (like, deslike e edição que vira exemplo) e forma o padrão que a IA
    segue para todo mundo. Analista só escreve os laudos; o gestor dele pode abrir,
    avaliar e editar esses laudos. As regras ficam em `papeis.py`.
    """

    GESTOR, ANALISTA = "gestor", "analista"
    TIPOS = [(GESTOR, "Gestor"), (ANALISTA, "Analista")]
    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="papel")
    tipo = models.CharField("papel", max_length=10, choices=TIPOS, default=ANALISTA)
    gestor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="vinculos",
        limit_choices_to={"papel__tipo": GESTOR}, verbose_name="gestor responsável",
        help_text="Só para analista: o gestor que pode abrir, avaliar e editar os laudos dele.",
    )

    class Meta:
        verbose_name = "papel"
        verbose_name_plural = "papel"

    def __str__(self):
        return self.get_tipo_display()

    def clean(self):
        if self.tipo == self.GESTOR and self.gestor_id:
            raise ValidationError({"gestor": "Gestor não tem gestor responsável. Deixe o campo vazio."})
        if self.gestor_id and self.gestor_id == self.usuario_id:
            raise ValidationError({"gestor": "A pessoa não pode ser gestora dela mesma."})


class Laudo(models.Model):
    dono = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="laudos", null=True)
    paciente = models.CharField(max_length=200)
    anamnese = models.TextField(help_text="Texto das anotações de anamnese enviadas pela psicóloga.")
    arquivo_nome = models.CharField(max_length=255, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em"]

    def __str__(self):
        return self.paciente

    def paragrafos_atuais(self, secao="4.2"):
        """Parágrafos ativos da seção, em ordem, cada um com a versão atual.

        Na maioria das seções, a ordem é a dos tipos de bloco. Nas de ordem livre,
        os blocos de abertura vêm primeiro, as linhas de dados por último e, no meio,
        os parágrafos seguem a ordem em que a IA os escreveu, que é a das anotações.
        """
        s = secoes.secao(secao)
        ativos = list(self.paragrafos.filter(ativo=True, secao=secao).prefetch_related("versoes"))
        ativos.sort(key=lambda p: s.chave_ordem(p.tema, p.posicao, p.id))
        return ativos

    def texto_secao(self, secao):
        return "\n\n".join(p.versao_atual().texto for p in self.paragrafos_atuais(secao) if p.versao_atual())

    def pendencias(self, secao=None):
        """(seção, parágrafo, versão) dos blocos cuja versão atual ainda tem aviso: faltou, sem apoio ou escrita."""
        chaves = [secao] if secao else [s.chave for s in secoes.SECOES]
        return [
            (secoes.secao(chave), p, v)
            for chave in chaves for p in self.paragrafos_atuais(chave)
            if (v := p.versao_atual()) and (v.faltou or v.sem_apoio or v.estilo)
        ]

    def sem_avaliacao(self, secao):
        """Versões atuais da seção ainda sem avaliação e sem aviso: as que ela pode aprovar de uma vez ao copiar."""
        return [
            v for p in self.paragrafos_atuais(secao)
            if (v := p.versao_atual()) and not (v.faltou or v.sem_apoio or v.estilo) and not v.avaliacoes.exists()
        ]

    def texto_completo(self):
        partes = []
        for s in secoes.SECOES:
            texto = self.texto_secao(s.chave)
            if texto:
                partes.append(f"{s.titulo}\n\n{texto}")
        return "\n\n\n".join(partes)


class Mensagem(models.Model):
    USUARIA, IA = "usuaria", "ia"
    laudo = models.ForeignKey(Laudo, on_delete=models.CASCADE, related_name="mensagens")
    secao = models.CharField(max_length=5, choices=SECAO_CHOICES, default="4.2")
    papel = models.CharField(max_length=10, choices=[(USUARIA, "Usuária"), (IA, "IA")])
    texto = models.TextField(blank=True)
    erro = models.TextField(blank=True)
    pendente = models.BooleanField(default=False, help_text="Mensagem da usuária que a IA ainda está respondendo.")
    modelo = models.CharField(max_length=60, blank=True, help_text="Modelo escolhido na tela; vazio = padrão do .env.")
    raciocinio = models.CharField(max_length=10, blank=True, help_text="Modo de pensar usado: none, low, medium...")
    vivo_em = models.DateTimeField(
        null=True, blank=True, help_text="Último sinal de vida da geração; parado há muito tempo, ela é retomada."
    )
    tentativas = models.PositiveSmallIntegerField(default=0, help_text="Quantas vezes a geração desta mensagem começou.")
    insercao = models.JSONField(
        default=dict, blank=True,
        help_text="Tema que ela mandou inserir pela tela: {tema, titulo, depois_de}. A IA escreve só esse bloco.",
    )
    aprendido = models.JSONField(
        default=dict, blank=True,
        help_text="Resposta da IA: o que ela recebeu do que os gestores ensinaram (regras, reforços, quantos exemplos).",
    )
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["criado_em", "id"]


class Paragrafo(models.Model):
    laudo = models.ForeignKey(Laudo, on_delete=models.CASCADE, related_name="paragrafos")
    secao = models.CharField(max_length=5, choices=SECAO_CHOICES, default="4.2")
    tema = models.CharField(max_length=40, choices=secoes.TODOS_OS_TIPOS)
    posicao = models.PositiveIntegerField(
        default=0, help_text="Ordem do parágrafo: entre os do mesmo tema ou, nas seções de ordem livre, na seção."
    )
    ativo = models.BooleanField(default=True)
    titulo = models.CharField(
        max_length=80, blank=True, help_text="Nome próprio do tema, dado por ela ao inserir; vazio = rótulo do tipo."
    )
    criado_em = models.DateTimeField(auto_now_add=True)

    @property
    def rotulo(self):
        return self.titulo or secoes.secao(self.secao).rotulo_tipo(self.tema)

    def versao_atual(self):
        versoes = list(self.versoes.all())
        return max(versoes, key=lambda v: v.numero) if versoes else None


class Versao(models.Model):
    GERACAO, AJUSTE, REVISAO, EDICAO = "geracao", "ajuste", "revisao", "edicao_usuaria"
    ORIGENS = [
        (GERACAO, "Gerado pela IA"),
        (AJUSTE, "Ajuste pedido na conversa"),
        (REVISAO, "Revisão de texto da usuária"),
        (EDICAO, "Editado pela usuária"),
    ]
    paragrafo = models.ForeignKey(Paragrafo, on_delete=models.CASCADE, related_name="versoes")
    numero = models.PositiveIntegerField()
    texto = models.TextField()
    trechos_origem = models.JSONField(default=list, blank=True)
    origem = models.CharField(max_length=20, choices=ORIGENS)
    faltou = models.JSONField(default=list, blank=True)
    sem_apoio = models.JSONField(default=list, blank=True)
    estilo = models.JSONField(
        default=list, blank=True, help_text="Regras de escrita que a conferência do código ainda viu falhar."
    )
    mensagem = models.ForeignKey(Mensagem, null=True, blank=True, on_delete=models.SET_NULL, related_name="versoes")
    autor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
        help_text="Quem editou na tela: a dona do laudo ou o gestor dela. Vazio nos textos da IA.",
    )
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["paragrafo_id", "numero"]
        unique_together = [("paragrafo", "numero")]

    @property
    def palavras(self):
        return len(self.texto.split())

    @property
    def minimo(self):
        return secoes.secao(self.paragrafo.secao).minimo_palavras

    @property
    def curto_demais(self):
        s = secoes.secao(self.paragrafo.secao)
        return bool(s.minimo_palavras) and self.paragrafo.tema not in s.sem_minimo and self.palavras < s.minimo_palavras

    def avaliacao(self):
        return self.avaliacoes.order_by("-criado_em").first()


class Avaliacao(models.Model):
    LIKE, DESLIKE = "like", "deslike"
    MOTIVOS = [
        ("curto", "Ficou curto"),
        ("faltou", "Faltou informação"),
        ("inventou", "Inventou coisa"),
        ("sem_ligacao", "Sem ligação entre as frases"),
        ("rebuscado", "Rebuscado"),
        ("fora_de_ordem", "Fora de ordem"),
        ("mudou_meu_texto", "Mudou o meu texto"),
    ]
    versao = models.ForeignKey(Versao, on_delete=models.CASCADE, related_name="avaliacoes")
    tipo = models.CharField(max_length=10, choices=[(LIKE, "Like"), (DESLIKE, "Deslike")])
    motivos = models.JSONField(default=list, blank=True)
    comentario = models.TextField(blank=True)
    autor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
        help_text="Quem avaliou. Só avaliação de gestor entra no padrão da IA.",
    )
    analisada_em = models.DateTimeField(
        null=True, blank=True, help_text="Quando a IA olhou esta avaliação em busca de uma regra de escrita."
    )
    criado_em = models.DateTimeField(auto_now_add=True)


class ChamadaIA(models.Model):
    """Uma chamada à IA, para investigar um texto ruim e acompanhar custo e tempo. Não guarda texto do paciente."""

    GERAR, CONFERIR, REGRA, LAUDO, SEMELHANCA = "gerar", "conferir", "regra", "laudo", "semelhanca"
    ETAPAS = (
        (GERAR, "Escrever ou reescrever"), (CONFERIR, "Conferir"), (REGRA, "Propor regra"), (LAUDO, "Checar o laudo"),
        (SEMELHANCA, "Comparar com o caso"),
    )
    etapa = models.CharField(max_length=10, choices=ETAPAS)
    laudo = models.ForeignKey(Laudo, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    secao = models.CharField(max_length=5, blank=True)
    modelo = models.CharField(max_length=60)
    raciocinio = models.CharField(max_length=10, blank=True)
    tokens_entrada = models.PositiveIntegerField(default=0)
    tokens_saida = models.PositiveIntegerField(default=0)
    segundos = models.FloatField(default=0)
    versao = models.CharField(max_length=12, blank=True, help_text="Commit do código no ar: identifica a versão dos prompts.")
    erro = models.TextField(blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-id",)
        verbose_name = "chamada à IA"
        verbose_name_plural = "chamadas à IA"


class RegraAprendida(models.Model):
    """Preferência de escrita que a IA tirou de uma correção de gestor (`aprendizado.py`).

    Nasce como proposta e só entra no prompt depois que um gestor aprova. A descartada
    fica guardada para a IA não propor a mesma coisa de novo. `secao` e `tema` dizem de
    onde a correção veio; `alcance` diz até onde a regra vale.
    """

    PROPOSTA, ATIVA, DESCARTADA = "proposta", "ativa", "descartada"
    ESTADOS = ((PROPOSTA, "Para revisar"), (ATIVA, "Em uso"), (DESCARTADA, "Descartada"))
    LAUDO, SECAO, TEMA = "laudo", "secao", "tema"
    ALCANCES = ((LAUDO, "Todo o laudo"), (SECAO, "A seção"), (TEMA, "O tipo de bloco"))

    secao = models.CharField(max_length=5)
    tema = models.CharField(max_length=40)
    alcance = models.CharField(max_length=10, choices=ALCANCES, default=SECAO)
    texto = models.TextField()
    justificativa = models.TextField(blank=True, help_text="O que a IA viu na correção, mostrado ao gestor na revisão.")
    estado = models.CharField(max_length=12, choices=ESTADOS, default=PROPOSTA)
    origem = models.ForeignKey(Avaliacao, null=True, blank=True, on_delete=models.SET_NULL, related_name="regras")
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-id",)
        verbose_name = "regra aprendida"
        verbose_name_plural = "regras aprendidas"

    def __str__(self):
        return self.texto

    @property
    def rotulo_do_tema(self):
        return secoes.secao(self.secao).rotulo_tipo(self.tema).lstrip("- ")

    @property
    def opcoes_de_alcance(self):
        """(valor, rótulo) dos três alcances, com a seção e o tipo de bloco de onde a regra veio."""
        s = secoes.secao(self.secao)
        return [
            (self.LAUDO, "Todo o laudo"),
            (self.SECAO, f"Só a seção {s.chave} {s.rotulo}"),
            (self.TEMA, f"Só os blocos de {self.rotulo_do_tema} da seção {s.chave}"),
        ]


class Exemplo(models.Model):
    """Exemplo que entra no prompt.

    Os pares vêm dos likes e dos textos que ela aprovou nas conversas com o
    Gemini: o trecho das anotações e o parágrafo aprovado. Os exemplos de estilo
    vêm dos laudos base, um registro por seção inteira, sem trecho de origem.
    """

    LAUDO_BASE, LIKE, GEMINI = "laudo_base", "like", "gemini"
    FONTES = [(LAUDO_BASE, "Laudo base"), (LIKE, "Like"), (GEMINI, "Aprovado nas conversas com o Gemini")]
    # Fontes de pares "material → texto aprovado" de quem aprovou.
    FONTES_DE_PARES = [LIKE, GEMINI]
    dono = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="exemplos", null=True, blank=True,
        help_text="Quem aprovou o exemplo, não quem escreveu o laudo. Vazio nos laudos base, que valem para todas.",
    )
    secao = models.CharField(max_length=5, choices=SECAO_CHOICES, default="4.2")
    tema = models.CharField(max_length=40, choices=secoes.TODOS_OS_TIPOS)
    trecho_origem = models.TextField(blank=True)
    texto = models.TextField()
    fonte = models.CharField(max_length=20, choices=FONTES)
    grupo = models.CharField(max_length=100, blank=True, help_text="Laudo base de onde veio o exemplo.")
    perfil = models.JSONField(
        default=dict, blank=True, help_text="Faixa etária e queixas do laudo base, para escolher exemplos parecidos."
    )
    posicao = models.PositiveIntegerField(default=0)
    versao = models.OneToOneField(Versao, null=True, blank=True, on_delete=models.SET_NULL, related_name="exemplo")
    ativo = models.BooleanField(default=True)
    vetor = models.JSONField(
        null=True, blank=True, help_text="Vetor do trecho de origem, calculado na primeira vez que a semelhança é usada."
    )
    vetor_modelo = models.CharField(max_length=60, blank=True, help_text="Modelo que calculou o vetor; outro modelo calcula de novo.")
    criado_em = models.DateTimeField(auto_now_add=True)
