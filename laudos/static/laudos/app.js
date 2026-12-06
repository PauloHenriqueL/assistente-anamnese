(function () {
  const csrf = document.querySelector("[name=csrfmiddlewaretoken]")?.value;

  const SEM_CONEXAO =
    "Não conseguimos falar com o servidor. Verifique a internet e tente de novo; o seu texto continua aqui.";
  // Segundos de espera antes de cada nova tentativa quando a conexão cai ou o servidor está reiniciando.
  const ESPERAS = [2, 4, 8, 15];
  const esperar = (segundos) => new Promise((pronto) => setTimeout(pronto, segundos * 1000));

  // Recado no canto da tela, no lugar do alert(): não trava a página e some sozinho ou no X.
  // `acao` = {rotulo, aoClicar} põe um botão no recado (o Desfazer da exclusão).
  function recado(texto, tipo = "erro", acao = null) {
    let caixa = document.getElementById("recado");
    if (!caixa) {
      caixa = document.createElement("div");
      caixa.id = "recado";
      caixa.className = "recado";
      caixa.setAttribute("role", "alert");
      caixa.innerHTML =
        '<p></p><button type="button" class="botao fantasma acao" hidden></button>' +
        '<button type="button" class="fechar" aria-label="Fechar">×</button>';
      caixa.querySelector(".fechar").addEventListener("click", () => caixa.remove());
      document.body.appendChild(caixa);
    }
    caixa.dataset.tipo = tipo;
    caixa.querySelector("p").textContent = texto;
    const botaoAcao = caixa.querySelector(".acao");
    botaoAcao.hidden = !acao;
    botaoAcao.onclick = null;
    if (acao) {
      botaoAcao.textContent = acao.rotulo;
      botaoAcao.onclick = () => { caixa.remove(); acao.aoClicar(); };
    }
    clearTimeout(caixa.prazo);
    caixa.prazo = setTimeout(() => caixa.remove(), 12000);
  }

  // POST com novas tentativas. Falha de rede ou servidor reiniciando (502, 503, 504) espera e tenta de novo;
  // o servidor ignora o reenvio de algo que já tinha chegado. `aoTentarDeNovo` avisa a tela da espera.
  async function enviar(url, dados, aoTentarDeNovo) {
    for (let tentativa = 0; ; tentativa++) {
      let resposta;
      try {
        resposta = await fetch(url, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
          body: JSON.stringify(dados || {}),
        });
      } catch (e) {
        resposta = null;
      }
      const passageiro = !resposta || [502, 503, 504].includes(resposta.status);
      if (passageiro && tentativa < ESPERAS.length) {
        if (aoTentarDeNovo) aoTentarDeNovo();
        await esperar(ESPERAS[tentativa]);
        continue;
      }
      if (!resposta) throw new Error(SEM_CONEXAO);
      let corpo = {};
      try { corpo = await resposta.json(); } catch (e) { corpo = { ok: false }; }
      if (resposta.redirected || (resposta.status === 403 && !corpo.erro)) {
        // Redirecionou para a tela de entrada, ou o token do formulário venceu.
        throw new Error("A sua sessão expirou. Recarregue a página e entre de novo; o seu texto continua aqui.");
      }
      if (!resposta.ok || !corpo.ok) {
        const erro = new Error(corpo.erro || (passageiro ? SEM_CONEXAO : "Algo deu errado. Tente de novo."));
        erro.status = resposta.status;
        throw erro;
      }
      return corpo;
    }
  }

  // Conversa
  let abrirInsercao = null;  // definido abaixo, onde a tela sabe enviar e acompanhar a IA
  const laudo = document.querySelector(".laudo");
  const caixa = document.getElementById("caixa");
  if (laudo && caixa) {
    const campo = document.getElementById("texto");
    const estado = document.getElementById("estado");
    const botao = caixa.querySelector("button[type=submit]");
    const lista = document.getElementById("mensagens");
    lista.scrollTop = lista.scrollHeight;

    // Rascunho da mensagem guardado neste navegador: uma queda ou um recarregar não apaga o que ela escreveu.
    const chaveRascunho = "rascunho:" + laudo.dataset.urlMensagem;
    const rascunho = {
      guardar() { try { localStorage.setItem(chaveRascunho, campo.value); } catch (e) {} },
      limpar() { try { localStorage.removeItem(chaveRascunho); } catch (e) {} },
    };
    try {
      const salvo = localStorage.getItem(chaveRascunho);
      if (salvo && !campo.value) campo.value = salvo;
    } catch (e) {}
    campo.addEventListener("input", rascunho.guardar);

    // A IA responde em segundo plano: a tela pergunta o andamento até a resposta ficar pronta.
    let intervalo = null;
    function aguardar() {
      botao.disabled = true;
      campo.disabled = true;
      // No lugar da resposta, um bloco em construção com o tempo que já passou.
      if (!document.getElementById("esqueleto")) {
        const esqueleto = document.createElement("div");
        esqueleto.id = "esqueleto";
        esqueleto.className = "mensagem ia esqueleto";
        esqueleto.innerHTML = '<p class="apagado">A IA está escrevendo · <span class="tempo">0:00</span></p><span class="linha"></span><span class="linha"></span><span class="linha curta"></span>';
        lista.append(esqueleto);
        lista.scrollTop = lista.scrollHeight;
        const inicio = Date.now();
        setInterval(() => {
          const s = Math.floor((Date.now() - inicio) / 1000);
          esqueleto.querySelector(".tempo").textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
        }, 1000);
      }
      const textoBase = "Estamos construindo o texto. Pode levar alguns minutos";
      let pontos = 0;
      estado.classList.remove("apagado");
      estado.classList.add("aguardando");
      estado.textContent = textoBase;
      clearInterval(intervalo);
      intervalo = setInterval(() => {
        pontos = (pontos + 1) % 4;
        const base = estado.dataset.reconectando ? "Reconectando ao servidor. O texto segue sendo escrito" : textoBase;
        estado.textContent = base + ".".repeat(pontos);
      }, 600);
      let falhas = 0;
      const consultar = async () => {
        try {
          const resposta = await fetch(laudo.dataset.urlAndamento, { cache: "no-store" });
          if (!resposta.ok) throw new Error(resposta.status);
          const corpo = await resposta.json();
          if (!corpo.pendente) {
            clearInterval(intervalo);
            rascunho.limpar();
            window.location.reload();
            return;
          }
          falhas = 0;
        } catch (e) {
          // Falha de rede ou servidor reiniciando: a geração continua (ou é retomada) do lado do servidor.
          falhas++;
        }
        if (falhas >= 3) estado.dataset.reconectando = "1";
        else delete estado.dataset.reconectando;
        setTimeout(consultar, falhas ? Math.min(4000 * falhas, 20000) : 4000);
      };
      setTimeout(consultar, 4000);
    }

    if (laudo.dataset.pendente) aguardar();

    // Modelo e modo de pensar escolhidos por ela, lembrados neste navegador.
    const modelo = document.getElementById("modelo");
    const pensar = document.getElementById("pensar");
    try {
      const salvo = JSON.parse(localStorage.getItem("escolha-ia") || "{}");
      if (salvo.modelo && [...modelo.options].some((o) => o.value === salvo.modelo)) modelo.value = salvo.modelo;
      if (typeof salvo.pensar === "boolean") pensar.checked = salvo.pensar;
    } catch (e) {}
    const lembrar = () => {
      try { localStorage.setItem("escolha-ia", JSON.stringify({ modelo: modelo.value, pensar: pensar.checked })); } catch (e) {}
    };
    modelo.addEventListener("change", lembrar);
    pensar.addEventListener("change", lembrar);

    caixa.addEventListener("submit", async (evento) => {
      evento.preventDefault();
      if (botao.disabled) return;
      botao.disabled = true;  // antes do envio: um clique duplo não manda duas vezes
      rascunho.guardar();
      const textoOriginal = estado.textContent;
      try {
        await enviar(
          laudo.dataset.urlMensagem,
          { texto: campo.value, modelo: modelo.value, pensar: pensar.checked },
          () => { estado.classList.add("aguardando"); estado.textContent = "Sem conexão. Tentando de novo..."; },
        );
        rascunho.limpar();
        aguardar();
      } catch (erro) {
        if (erro.status === 409) {
          // Já há uma geração em curso (talvez esta mesma, se a primeira tentativa chegou): só acompanhar.
          aguardar();
          return;
        }
        estado.classList.remove("aguardando");
        estado.textContent = textoOriginal;
        botao.disabled = false;
        recado(erro.message);
      }
    });

    campo.addEventListener("keydown", (evento) => {
      if (evento.key === "Enter" && (evento.ctrlKey || evento.metaKey)) caixa.requestSubmit();
    });

    // Inserir tema: ela escolhe tema e posição; a IA escreve só esse bloco, pelo mesmo caminho da conversa.
    const dialogoInserir = document.getElementById("dialogo-inserir");
    abrirInsercao = async (depois) => {
      if (botao.disabled) {
        recado("A IA ainda está escrevendo. Espere ela terminar para inserir um tema.");
        return;
      }
      const form = dialogoInserir.querySelector("form");
      form.reset();
      if (form.depois_de) form.depois_de.value = depois || "";
      if ((await abrir(dialogoInserir)) !== "ok") return;
      const insercao = { tema: form.tema.value, titulo: form.titulo.value.trim(), depois_de: form.depois_de?.value || null };
      if (!insercao.tema && !insercao.titulo) {
        recado("Escolha um tema da lista ou escreva um nome para o tema.");
        return;
      }
      botao.disabled = true;
      try {
        await enviar(laudo.dataset.urlMensagem, {
          texto: form.instrucao.value, modelo: modelo.value, pensar: pensar.checked, insercao,
        });
        aguardar();
      } catch (erro) {
        botao.disabled = false;
        if (erro.status === 409) { aguardar(); return; }
        recado(erro.message);
      }
    };
  }

  // Like, deslike e edição
  const dialogoDeslike = document.getElementById("dialogo-deslike");
  const dialogoEditar = document.getElementById("dialogo-editar");

  // "Não gostei" sem motivo nem comentário não ensina nada à IA: o Salvar só libera com um dos dois.
  if (dialogoDeslike) {
    const form = dialogoDeslike.querySelector("form");
    const salvar = form.querySelector("button[value=ok]");
    const conferir = () => {
      salvar.disabled = !form.querySelector("[name=motivo]:checked") && !form.comentario.value.trim();
    };
    form.addEventListener("input", conferir);
    form.addEventListener("reset", () => setTimeout(conferir));
  }

  function abrir(dialogo) {
    return new Promise((resolver) => {
      dialogo.addEventListener("close", () => resolver(dialogo.returnValue), { once: true });
      dialogo.showModal();
    });
  }

  document.addEventListener("click", async (evento) => {
    const botao = evento.target.closest("button[data-acao]");
    if (!botao) return;
    botao.closest("details.mais")?.removeAttribute("open");
    if (botao.dataset.acao === "inserir") {
      if (abrirInsercao) abrirInsercao(botao.dataset.depois);
      return;
    }
    const cartao = botao.closest("[data-versao]");
    const id = cartao.dataset.versao;
    if (botao.dataset.acao === "copiar") {
      const rotulo = botao.querySelector("span");
      try {
        await navigator.clipboard.writeText(cartao.querySelector(".texto").innerText.trim());
        rotulo.textContent = "Copiado";
        setTimeout(() => (rotulo.textContent = "Copiar"), 2000);
      } catch (erro) {
        recado("Não foi possível copiar. Selecione o texto e copie com Ctrl+C.");
      }
      return;
    }
    try {
      if (botao.dataset.acao === "like") {
        await enviar(`/versoes/${id}/avaliar/`, { tipo: "like" });
      } else if (botao.dataset.acao === "deslike") {
        const form = dialogoDeslike.querySelector("form");
        form.reset();
        if ((await abrir(dialogoDeslike)) !== "ok") return;
        const motivos = [...form.querySelectorAll("[name=motivo]:checked")].map((c) => c.value);
        await enviar(`/versoes/${id}/avaliar/`, { tipo: "deslike", motivos, comentario: form.comentario.value });
      } else if (botao.dataset.acao === "editar") {
        // Para gestor, editar também avalia: o texto dele vira bom exemplo e o da IA ganha os motivos marcados.
        // Texto que já era de uma pessoa não pede motivos. Analista não avalia: a tela dele nem traz os motivos.
        const form = dialogoEditar.querySelector("form");
        form.reset();
        const anteriores = form.querySelector(".motivos-anteriores");
        if (anteriores) anteriores.hidden = cartao.dataset.origem === "edicao_usuaria";
        form.texto.value = cartao.querySelector(".texto").innerText.trim();
        if ((await abrir(dialogoEditar)) !== "ok") return;
        const motivos = [...form.querySelectorAll("[name=motivo]:checked")].map((c) => c.value);
        await enviar(`/versoes/${id}/editar/`, { texto: form.texto.value, motivos, comentario: form.comentario?.value || "" });
      } else if (botao.dataset.acao === "excluir") {
        const paragrafo = cartao.dataset.paragrafo;
        await enviar(`/paragrafos/${paragrafo}/excluir/`);
        cartao.hidden = true;
        recado("Bloco excluído.", "sucesso", {
          rotulo: "Desfazer",
          aoClicar: async () => {
            try {
              await enviar(`/paragrafos/${paragrafo}/restaurar/`);
              window.location.reload();
            } catch (erro) {
              recado(erro.message);
            }
          },
        });
        return;
      }
      window.location.reload();
    } catch (erro) {
      recado(erro.message);
    }
  });

  // Tema claro e escuro, lembrado neste navegador
  const tema = document.getElementById("alternar-tema");
  if (tema) {
    tema.addEventListener("click", () => {
      const novo = document.documentElement.dataset.tema === "escuro" ? "claro" : "escuro";
      document.documentElement.dataset.tema = novo;
      try { localStorage.setItem("tema", novo); } catch (e) {}
    });
  }

  // Copiar a seção ou o laudo. Com bloco ainda com aviso, mostra a lista antes e ela decide.
  const copiar = document.getElementById("copiar");
  const pendencias = document.getElementById("dialogo-pendencias");
  if (copiar) {
    copiar.addEventListener("click", async () => {
      if (pendencias && (await abrir(pendencias)) !== "ok") return;
      const texto = await (await fetch(copiar.dataset.url)).text();
      await navigator.clipboard.writeText(texto);
      const rotulo = copiar.querySelector("span") || copiar;
      rotulo.textContent = "Copiado";
      setTimeout(() => (rotulo.textContent = copiar.dataset.rotulo || "Copiar"), 2000);
      // Copiou sem mexer: um clique aprova os blocos que ainda não avaliou, e eles viram exemplo para a IA.
      if (copiar.dataset.aprovar) {
        const n = Number(copiar.dataset.semAvaliacao);
        recado(`Seção copiada. ${n === 1 ? "O bloco sem avaliação ficou bom" : `Os ${n} blocos sem avaliação ficaram bons`}?`, "sucesso", {
          rotulo: "Sim, marcar Gostei",
          aoClicar: async () => {
            try {
              const corpo = await enviar(copiar.dataset.aprovar);
              delete copiar.dataset.aprovar;
              recado(`${corpo.aprovados} bloco${corpo.aprovados === 1 ? "" : "s"} marcado${corpo.aprovados === 1 ? "" : "s"} como bom exemplo.`, "sucesso");
              setTimeout(() => window.location.reload(), 1500);
            } catch (erro) {
              recado(erro.message);
            }
          },
        });
      }
    });
  }

  // Checar contradições entre as seções do laudo
  const checar = document.getElementById("checar");
  if (checar) {
    const resultado = document.getElementById("resultado-checagem");
    checar.addEventListener("click", async () => {
      checar.disabled = true;
      resultado.textContent = "A IA está lendo o laudo inteiro. Pode levar um minuto.";
      try {
        const corpo = await enviar(document.getElementById("checagem").dataset.url);
        resultado.replaceChildren();
        if (!corpo.contradicoes.length) {
          resultado.textContent = "Nenhuma contradição encontrada entre as seções escritas.";
        } else {
          const lista = document.createElement("ul");
          lista.className = "contradicoes";
          for (const c of corpo.contradicoes) {
            const item = document.createElement("li");
            const onde = document.createElement("strong");
            onde.textContent = c.secoes.join(" e ") + ": ";
            item.append(onde, c.descricao);
            lista.append(item);
          }
          resultado.append(lista);
        }
      } catch (erro) {
        resultado.textContent = "Não foi possível checar agora.";
        recado(erro.message);
      } finally {
        checar.disabled = false;
      }
    });
  }
})();
