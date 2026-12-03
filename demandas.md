# Demandas — sistema_anamnese

## Objetivo atual
Harness confiável para o laudo (pedido do Paulo em 2026-12-03). Pronto quando a D-006, a D-007, a D-008, a D-009 e a D-010 estiverem em produção, nessa ordem:
- a IA aprende com as correções dela (D-006);
- a conferência pega trecho de origem e número que não estão nas anotações (D-007) e roda num modelo mais forte que o da escrita (D-008);
- a qualidade é medida antes de mexer em prompt e cada chamada à IA fica registrada (D-009);
- um texto com problema apontado não é copiado para o laudo sem ela ver (D-010).
Fora do objetivo, por decisão dele: a proteção de dados (D-001) e os demais itens da fila.

## Em andamento

### D-007 Conferir fontes e números no código
- Branch: d007-fontes-e-numeros · PR: —
- Pedido: hoje só a IA confere a IA. O código passa a conferir, sem gastar IA, que cada trecho de origem citado existe no material do caso e que cada número do texto (idade, dose, escore, data) também.
- Critérios de aceite:
  - CA1: dado um bloco com um número que não está no material, quando a seção é gerada, então o bloco vai para a reescrita com o número apontado e, se sobrar, fica com o aviso de sem apoio; número por extenso que corresponde a um algarismo do material (e o contrário) não é acusado.
  - CA2: dado um bloco que cita um trecho de origem que não existe no material, quando a seção é gerada, então acontece o mesmo; trecho copiado com diferença só de acento, caixa ou pontuação passa.
  - CA3: dado um bloco da 5.2 ou da 6 (códigos e textos padrão) ou uma revisão de texto dela, quando a seção é gerada, então o código não confere números nem trechos.
- Feito: `conferencia.sem_apoio_no_material` ligada em `servico._verificar`; quatro testes dos critérios; checagem verde; cinco seções fictícias geradas com a IA de verdade sem nenhuma acusação indevida. Sem mudança de tela (o aviso usa o "Sem apoio no material do caso" que já existia).
- **Próximo passo:** revisões, PR e merge.
- Bloqueio: —

## Fila (em ordem)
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
- D-006 Regras aprendidas das edições e dos comentários — PR #5 — 2026-12-03 (proposta de regra testada com a IA de verdade; a 4.3 e a 4.4 da D-004 também)
- D-004 Seções 4.3 e 4.4 do laudo — PR #4 — 2026-11-27 (sem deploy: falta o Manual Deploy no Render; IA de verdade não testada, chave local recusada)
- B-001 Teste usa httpx2, CI com tblib e lint "não piorar" — PR #3 — 2026-11-27
- D-000 Adoção do kit — PR #2 — 2026-11-27 (mergeado com CI vermelho por falta de proteção de branch; corrigido em B-001)

## Decisões
- 2026-12-03 Paulo: resolver, nesta ordem, aprendizado (D-006), conferência de fontes e números (D-007), modelo da conferência (D-008), medição de qualidade e registro das chamadas (D-009) e checagem final ao copiar (D-010). A proteção de dados fica fora por ora. O Claude opera o Render pelo conector (variáveis e deploy).
- 2026-11-27 Seções 4.3 e 4.4 são opcionais como base (sem texto, não avisam nem entram no material); o padrão da 4.4 é o texto que o Paulo passou, e a observação dos laudos antigos não vira exemplo (redação antiga do padrão).
- 2026-11-27 Decisões da entrevista original (escopo, like/deslike, verificação, modo revisão, banco, acesso, segurança, provedores) seguem valendo: ver `historico.md` → "Decisões da entrevista" e "Decisões tomadas por mim".
- 2026-11-27 Testes nunca usam o Neon: `DATABASE_URL=` vazio no checar-rapido e no CI.
