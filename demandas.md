# Demandas — sistema_anamnese

## Objetivo atual
—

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
- **Próximo passo:** subir o app local com IA simulada e conferir a tela de Avaliações (propor, aprovar, corrigir, descartar) em 1440px e 390px. Parado em 2026-11-27 a pedido do Paulo.
- Bloqueio: —

## Fila (em ordem)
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
- 2026-11-27 Seções 4.3 e 4.4 são opcionais como base (sem texto, não avisam nem entram no material); o padrão da 4.4 é o texto que o Paulo passou, e a observação dos laudos antigos não vira exemplo (redação antiga do padrão).
- 2026-11-27 Decisões da entrevista original (escopo, like/deslike, verificação, modo revisão, banco, acesso, segurança, provedores) seguem valendo: ver `historico.md` → "Decisões da entrevista" e "Decisões tomadas por mim".
- 2026-11-27 Testes nunca usam o Neon: `DATABASE_URL=` vazio no checar-rapido e no CI.
