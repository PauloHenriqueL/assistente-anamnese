# Demandas — sistema_anamnese

## Objetivo atual
Harness confiável para o laudo (pedido do Paulo em 2026-12-03). Pronto quando a D-006, a D-007, a D-008, a D-009 e a D-010 estiverem em produção, nessa ordem:
- a IA aprende com as correções dela (D-006);
- a conferência pega trecho de origem e número que não estão nas anotações (D-007) e roda num modelo mais forte que o da escrita (D-008);
- a qualidade é medida antes de mexer em prompt e cada chamada à IA fica registrada (D-009);
- um texto com problema apontado não é copiado para o laudo sem ela ver (D-010).
Fora do objetivo, por decisão dele: a proteção de dados (D-001) e os demais itens da fila.

## Em andamento

### D-006 Regras aprendidas das edições e dos comentários
- Branch: d006-regras-aprendidas · PR: —
- Pedido: a cada edição ou "Não gostei" com comentário de gestor, a IA propõe uma regra curta de escrita; ela aparece em Avaliações para aprovar, corrigir ou descartar, e as aprovadas entram no prompt da seção e do tipo de bloco. Motivo: hoje o comentário dela é descartado e a edição quase não ensina (a queixa é que a IA não aprende com ela).
- Critérios de aceite:
  - CA1: dado um gestor que edita um texto da IA ou dá "Não gostei" com comentário, quando a análise roda, então nasce uma regra proposta, que aparece em Avaliações para revisar e no contador do menu; edição de analista, like, "Não gostei" sem comentário, mudança mínima e reenvio não propõem nada.
  - CA2: dado uma regra proposta, quando o gestor aprova (podendo corrigir o texto e o alcance), então ela entra no prompt das gerações seguintes conforme o alcance (todo o laudo, a seção ou o tipo de bloco), para qualquer usuário; proposta ou descartada não entra.
  - CA3: dado uma regra em uso, quando o gestor a corrige ou para de usar, então o prompt muda junto; a regra descartada é mostrada à IA para não ser proposta de novo.
  - CA4: dado um analista, quando tenta ver ou mexer nas regras, então não tem acesso e não vê o contador.
- Decisões: regra só vale depois de aprovada; os reforços automáticos continuam para "Não gostei" sem comentário; as regras são do conjunto dos gestores, como o resto do padrão; avaliações antigas viram regra pelo comando `aprender_regras`.
- Feito: modelo `RegraAprendida` e migração 0011; análise e gatilho em `laudos/aprendizado.py`; comando `aprender_regras`; lista de revisão em Avaliações, contador no menu e avisos nos diálogos; nove testes dos critérios; checagem rápida verde (142 testes); CLAUDE.md, README e REVIEW atualizados.
- Não feito: conferir as telas no navegador, agente-usuário, /simplify, /code-review, revisor, PR e teste com a IA de verdade (a chave local da OpenAI é recusada com 401). Nada foi enviado ao GitHub: a branch só existe nesta worktree.
- Com o deploy desta demanda: ligar as correções no prompt com `EXEMPLOS_CONFIG=C` no Render (pedido do Paulo em 2026-12-03).
- **Próximo passo:** retomada em 2026-12-03, com a chave local da OpenAI trocada: testar a proposta de regra com a IA de verdade, depois subir o app local com IA simulada e conferir a tela de Avaliações (propor, aprovar, corrigir, descartar) em 1440px e 390px.
- Bloqueio: —

## Fila (em ordem)
- D-007 Conferir fontes e números no código: cada trecho de origem que a IA cita precisa existir nas anotações, e cada número do texto (idade, dose, escore, data) também; o que não bater vira pedido de reescrita e, se sobrar, aviso no bloco. Sem gastar IA.
- D-008 Conferência com modelo mais forte que o da escrita: escolher o modelo, trocar `OPENAI_MODEL_VERIFICACAO` no Render e conferir os logs (operação; código só se a troca exigir).
- D-009 Régua de qualidade e registro das chamadas: de 10 a 15 casos fictícios rodados sob demanda antes de mexer em prompt, e cada chamada à IA gravando modelo, tokens, tempo e versão do prompt.
- D-010 Checagem final antes de copiar o laudo: avisar os blocos com pendência e as contradições entre seções, para um texto com problema apontado não sair sem ela ver.
- D-001 LGPD: formalizar retenção, backup e registro de quem acessa o quê (dados de saúde) (antigo: Próximas etapas)
- D-002 Contratos de módulos e checagem de ciclos (import-linter) quando os módulos forem definidos
- D-003 Busca por semelhança com pgvector — só quando houver centenas de pares aprovados (antigo: Próximas etapas)
- D-005 E2E Playwright no projeto: escolher o framework (o kit prevê Playwright Test em TS) e criar uma IA simulada para rodar sem rede; depois, um E2E por critério de aceite da D-004

## Bloqueado (precisa do Paulo)
—

## Bugs
- B-002 Rolagem horizontal no celular nas telas de seção que já têm conversa ou blocos — /laudos/<id>/secao/<chave>/ em 390px — entrar no celular, abrir uma seção com blocos e rolar até o campo de mensagem: o botão Enviar e o painel de blocos ficam cortados (já acontecia na 4.2)
- B-003 /favicon.ico responde 404 — qualquer tela — abrir o console do navegador

## Feito
- D-004 Seções 4.3 e 4.4 do laudo — PR #4 — 2026-11-27 (sem deploy: falta o Manual Deploy no Render; IA de verdade não testada, chave local recusada)
- B-001 Teste usa httpx2, CI com tblib e lint "não piorar" — PR #3 — 2026-11-27
- D-000 Adoção do kit — PR #2 — 2026-11-27 (mergeado com CI vermelho por falta de proteção de branch; corrigido em B-001)

## Decisões
- 2026-12-03 Paulo: resolver, nesta ordem, aprendizado (D-006), conferência de fontes e números (D-007), modelo da conferência (D-008), medição de qualidade e registro das chamadas (D-009) e checagem final ao copiar (D-010). A proteção de dados fica fora por ora. O Claude opera o Render pelo conector (variáveis e deploy).
- 2026-11-27 Seções 4.3 e 4.4 são opcionais como base (sem texto, não avisam nem entram no material); o padrão da 4.4 é o texto que o Paulo passou, e a observação dos laudos antigos não vira exemplo (redação antiga do padrão).
- 2026-11-27 Decisões da entrevista original (escopo, like/deslike, verificação, modo revisão, banco, acesso, segurança, provedores) seguem valendo: ver `historico.md` → "Decisões da entrevista" e "Decisões tomadas por mim".
- 2026-11-27 Testes nunca usam o Neon: `DATABASE_URL=` vazio no checar-rapido e no CI.
