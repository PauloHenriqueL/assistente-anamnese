# Demandas — sistema_anamnese

## Objetivo atual
Harness confiável para o laudo (pedido do Paulo em 2026-12-03). Pronto quando a D-006, a D-007, a D-008, a D-009 e a D-010 estiverem em produção, nessa ordem:
- a IA aprende com as correções dela (D-006);
- a conferência pega trecho de origem e número que não estão nas anotações (D-007) e roda num modelo mais forte que o da escrita (D-008);
- a qualidade é medida antes de mexer em prompt e cada chamada à IA fica registrada (D-009);
- um texto com problema apontado não é copiado para o laudo sem ela ver (D-010).
Fora do objetivo, por decisão dele: a proteção de dados (D-001) e os demais itens da fila.

## Em andamento

### D-008 Conferência com modelo mais forte que o da escrita
- Branch: d008-d010-harness · PR: —
- Pedido: a conferência hoje usa o mesmo modelo barato que escreve (gpt-6-luna). Ela lê muito e escreve pouco, então um modelo mais forte só nela pesa pouco no custo.
- Critérios de aceite:
  - CA1: dado o Render, quando uma seção é gerada, então a conferência roda num modelo mais forte que o da escrita (`OPENAI_MODEL_VERIFICACAO`), e a escrita continua no modelo barato.
  - CA2: dado o modelo novo, quando roda nos casos fictícios, então não dá erro de formato e aponta ao menos os problemas que o modelo antigo apontava.
- Feito: comparação em blocos fictícios com 5 erros óbvios e 7 sutis plantados (informante trocado, fato invertido, número trocado, parente inventado): gpt-6-luna, gpt-6.1-terra e gpt-6.2-sol acertaram todos, duas rodadas cada, em 3 a 5 s.
- **Próximo passo:** decisão do Paulo. Sem ganho medido, a troca encareceria a conferência sem motivo; a D-009 traz a régua para repetir a comparação em casos mais longos.
- Bloqueio: decisão do Paulo sobre trocar ou não o modelo.

### D-009 Registro das chamadas e régua de qualidade
- Branch: d008-d010-harness · PR: —
- Critérios de aceite:
  - CA1: dada qualquer chamada à IA (gerar, conferir, propor regra), quando ela termina ou falha, então fica gravado: etapa, seção, laudo, modelo, raciocínio, tokens de entrada e de saída, tempo, versão do sistema no ar (commit) e erro, sem guardar o texto do paciente.
  - CA2: dado um gestor, quando abre Avaliações, então vê por mês quantas chamadas houve, tokens e tempo médio por etapa.
  - CA3: dado o comando `regua`, quando roda, então gera as seções de 10 a 15 casos fictícios versionados no repositório com a IA de verdade e grava um relatório (avisos de sem apoio, faltou, escrita, tamanho, tokens e tempo por caso) para comparar antes e depois de mexer em prompt ou modelo.
- Feito: `ChamadaIA` (migração 0012) gravada em toda chamada; resumo mensal em Avaliações; comando `regua` com dez casos fictícios em `laudos/seeds/regua.json`; testes dos três critérios.
- **Próximo passo:** ler o relatório da primeira rodada da régua, revisões e PR junto com a D-010.
- Bloqueio: —

### D-010 Checagem final antes de copiar o laudo
- Branch: d008-d010-harness · PR: —
- Critérios de aceite:
  - CA1: dado um laudo com blocos que têm aviso (faltou, sem apoio, escrita), quando ela clica em Copiar laudo ou Copiar seção, então aparece a lista desses blocos, com link para cada um, e ela escolhe copiar mesmo assim ou voltar; sem pendências, copia direto como hoje.
  - CA2: dado um laudo com seções escritas, quando ela pede a checagem, então uma chamada de IA aponta contradições entre seções (por exemplo, diagnóstico da 5.2 sem apoio na 4.2 e na 5.1, ou nome de teste diferente), mostradas na visão geral do laudo.
- Feito: lista de blocos com aviso antes de Copiar laudo e Copiar seção; "Checar o laudo" na visão geral; testes dos dois critérios. Com a IA de verdade, num laudo fictício com contradições plantadas, achou a de medicação nas três rodadas e não achou o nome de teste trocado entre a 5.1 e a 5.2.
- **Próximo passo:** conferir as telas no navegador, revisões e PR.
- Bloqueio: —

## Fila (em ordem)

## Bloqueado (precisa do Paulo)
—

## Bugs
- B-002 Rolagem horizontal no celular nas telas de seção que já têm conversa ou blocos — /laudos/<id>/secao/<chave>/ em 390px — entrar no celular, abrir uma seção com blocos e rolar até o campo de mensagem: o botão Enviar e o painel de blocos ficam cortados (já acontecia na 4.2)
- B-003 /favicon.ico responde 404 — qualquer tela — abrir o console do navegador

## Feito
- D-007 Código confere números e fontes citadas — PR #6 — 2026-12-03
- D-006 Regras aprendidas das edições e dos comentários — PR #5 — 2026-12-03 (proposta de regra testada com a IA de verdade; a 4.3 e a 4.4 da D-004 também)
- D-004 Seções 4.3 e 4.4 do laudo — PR #4 — 2026-11-27 (sem deploy: falta o Manual Deploy no Render; IA de verdade não testada, chave local recusada)
- B-001 Teste usa httpx2, CI com tblib e lint "não piorar" — PR #3 — 2026-11-27
- D-000 Adoção do kit — PR #2 — 2026-11-27 (mergeado com CI vermelho por falta de proteção de branch; corrigido em B-001)

## Decisões
- 2026-12-03 Paulo: resolver, nesta ordem, aprendizado (D-006), conferência de fontes e números (D-007), modelo da conferência (D-008), medição de qualidade e registro das chamadas (D-009) e checagem final ao copiar (D-010). A proteção de dados fica fora por ora. O Claude opera o Render pelo conector (variáveis e deploy).
- 2026-11-27 Seções 4.3 e 4.4 são opcionais como base (sem texto, não avisam nem entram no material); o padrão da 4.4 é o texto que o Paulo passou, e a observação dos laudos antigos não vira exemplo (redação antiga do padrão).
- 2026-11-27 Decisões da entrevista original (escopo, like/deslike, verificação, modo revisão, banco, acesso, segurança, provedores) seguem valendo: ver `historico.md` → "Decisões da entrevista" e "Decisões tomadas por mim".
- 2026-11-27 Testes nunca usam o Neon: `DATABASE_URL=` vazio no checar-rapido e no CI.
