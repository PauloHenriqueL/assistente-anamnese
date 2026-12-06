# Demandas — sistema_anamnese

## Objetivo atual
Harness confiável para o laudo (pedido do Paulo em 2026-12-03). Pronto quando a D-006, a D-007, a D-008, a D-009 e a D-010 estiverem em produção, nessa ordem:
- a IA aprende com as correções dela (D-006);
- a conferência pega trecho de origem e número que não estão nas anotações (D-007) e roda num modelo mais forte que o da escrita (D-008);
- a qualidade é medida antes de mexer em prompt e cada chamada à IA fica registrada (D-009);
- um texto com problema apontado não é copiado para o laudo sem ela ver (D-010).
Fora do objetivo, por decisão dele: a proteção de dados (D-001) e os demais itens da fila.

## Em andamento

- D-014 Aprendizado sem aprovação e visível — branch `d014-aprendizado-visivel`
  - Feito: regra tirada da correção já nasce em uso (sem aprovar; as 9 paradas viram em uso pela migração 0014); na seção, a gestora vê o que foi aprendido na semana e pode corrigir ou parar de usar; "Não gostei" exige motivo ou comentário; cada resposta da IA mostra o que ela usou (regras, reforços, textos aprovados, correções). Suíte 161 OK; tela conferida a 1440px.
  - Próximo passo: Paulo aprovar o deploy (a migração 0014 muda o estado das 9 regras em produção; fazer backup antes) e o merge do PR.
  - Critérios: CA1 correção vira regra em uso e aparece na seção; CA2 Não gostei sem motivo nem comentário é recusado; CA3 resposta mostra o que a IA usou.

## Fila (em ordem)
- D-001 LGPD: formalizar retenção, backup e registro de quem acessa o quê (dados de saúde) (antigo: Próximas etapas)
- D-002 Contratos de módulos e checagem de ciclos (import-linter) quando os módulos forem definidos
- D-003 Busca por semelhança com pgvector — só quando houver centenas de pares aprovados (antigo: Próximas etapas)
- D-005 E2E Playwright no projeto: escolher o framework (o kit prevê Playwright Test em TS) e criar uma IA simulada para rodar sem rede; depois, um E2E por critério de aceite da D-004

## Bloqueado (precisa do Paulo)
—
## Bugs
—

## Feito
- D-013 Abertura da 5.1 sem repetir os resultados ruins — 2026-12-03 (conferido com a IA de verdade em quatro casos fictícios da régua)
- D-012 Visual interno: blocos resumidos na conversa, ações secundárias no ⋯, aviso de bloco curto discreto, texto alinhado à esquerda em 16px, nada abaixo de 12px, títulos em caixa normal, esqueleto com tempo enquanto a IA escreve e, com a janela estreita, a troca de seção num botão — 2026-12-03
- D-011 Aprender mais: texto reescrito por ela vem antes dos likes nos exemplos; ao copiar a seção, um clique aprova os blocos sem avaliação — 2026-12-03
- B-002 Rolagem horizontal no celular e B-003 favicon 404 — 2026-12-03 (também: régua com mensagens para a seção 6)
- D-008 Conferência com modelo mais forte — sem PR — 2026-12-03 (Paulo decidiu manter gpt-6-luna: os modelos mais caros empataram nos erros plantados)
- D-010 Checagem final antes de copiar o laudo — PR #7 — 2026-12-03
- D-009 Registro das chamadas e régua de qualidade — PR #7 — 2026-12-03
- D-007 Código confere números e fontes citadas — PR #6 — 2026-12-03
- D-006 Regras aprendidas das edições e dos comentários — PR #5 — 2026-12-03 (proposta de regra testada com a IA de verdade; a 4.3 e a 4.4 da D-004 também)
- D-004 Seções 4.3 e 4.4 do laudo — PR #4 — 2026-11-27 (sem deploy: falta o Manual Deploy no Render; IA de verdade não testada, chave local recusada)
- B-001 Teste usa httpx2, CI com tblib e lint "não piorar" — PR #3 — 2026-11-27
- D-000 Adoção do kit — PR #2 — 2026-11-27 (mergeado com CI vermelho por falta de proteção de branch; corrigido em B-001)

## Decisões
- 2026-12-06 Paulo: há e haverá uma gestora só; toda correção dela vale como aprendizado na hora, sem aprovação em Avaliações. A regra de ligação entre frases já estava no BASE e nos reforços: não mudou.
- 2026-12-03 Visual (D-012): a usuária recusou o layout de meia tela (sem menus laterais e opções escondidas); ficou só o botão de trocar de seção quando a janela fica estreita (até 1250px).
- 2026-12-03 Conferência continua no gpt-6-luna (D-008): terra e sol empataram com ele nos testes; reavaliar com a régua se a conferência começar a deixar passar erros.
- 2026-12-03 Paulo: resolver, nesta ordem, aprendizado (D-006), conferência de fontes e números (D-007), modelo da conferência (D-008), medição de qualidade e registro das chamadas (D-009) e checagem final ao copiar (D-010). A proteção de dados fica fora por ora. O Claude opera o Render pelo conector (variáveis e deploy).
- 2026-11-27 Seções 4.3 e 4.4 são opcionais como base (sem texto, não avisam nem entram no material); o padrão da 4.4 é o texto que o Paulo passou, e a observação dos laudos antigos não vira exemplo (redação antiga do padrão).
- 2026-11-27 Decisões da entrevista original (escopo, like/deslike, verificação, modo revisão, banco, acesso, segurança, provedores) seguem valendo: ver `historico.md` → "Decisões da entrevista" e "Decisões tomadas por mim".
- 2026-11-27 Testes nunca usam o Neon: `DATABASE_URL=` vazio no checar-rapido e no CI.
